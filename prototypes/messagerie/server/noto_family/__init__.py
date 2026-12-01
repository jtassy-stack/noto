"""nōto family policy module for Synapse (prototype).

One Python module, loaded by Synapse, that turns a stock homeserver into a
closed messaging server for families:

* Accounts are created only through the family API below: a parent creates
  the family, then the children's accounts. There is no open registration.
* A child can only talk to its own family and to children whose contact
  link was approved by BOTH families (« double accord »).
* Every invite and join is checked against every member of the room, so a
  group can never contain two children who were not approved for each
  other.
* The server refuses plaintext messages: clients must encrypt (Olm/Megolm),
  so the server, and the parents, never see the content. Parents see the
  contact graph and room metadata (who, when), never the messages.

The policy rules themselves are pure functions in `policy.py` (unit tested
without a homeserver); this file wires them into Synapse's module API.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any

from twisted.web.server import Request

from synapse.api.errors import Codes, SynapseError
from synapse.http.server import DirectServeJsonResource
from synapse.module_api import ModuleApi
from synapse.module_api.errors import ConfigError

from . import policy
from .store import FamilyStore

logger = logging.getLogger(__name__)

FRIEND_CODE_TTL_MS = 10 * 60 * 1000
# Alphabet without look-alikes (0/O, 1/I/L) so a child can read it aloud.
FRIEND_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class NotoFamilyModule:
    def __init__(self, config: dict[str, Any], api: ModuleApi):
        self.api = api
        self.config = config
        self.store = FamilyStore(api)

        api.register_spam_checker_callbacks(
            user_may_invite=self.user_may_invite,
            user_may_join_room=self.user_may_join_room,
            user_may_create_room=self.user_may_create_room,
            user_may_create_room_alias=self.deny_always_3,
            user_may_publish_room=self.deny_always_3,
            user_may_send_3pid_invite=self.deny_always_5,
            check_event_for_spam=self.check_event_for_spam,
        )
        api.register_web_resource("/_noto/v1", FamilyResource(self))

    @staticmethod
    def parse_config(config: dict[str, Any]) -> dict[str, Any]:
        secret = config.get("bootstrap_secret")
        if not secret or len(secret) < 16:
            raise ConfigError("noto_family: bootstrap_secret (>= 16 chars) is required")
        return config

    # ------------------------------------------------------------------
    # Policy callbacks (Synapse spam-checker API)
    # ------------------------------------------------------------------

    async def _allowed_with_room(self, user_id: str, room_id: str, exclude: set[str]) -> bool:
        members = await self._room_members(room_id)
        others = [m for m in members if m != user_id and m not in exclude]
        graph = await self.store.graph_for([user_id, *others])
        return policy.may_be_in_room(user_id, others, graph)

    async def _room_members(self, room_id: str) -> list[str]:
        state = await self.api.get_room_state(room_id, [("m.room.member", None)])
        return [
            key[1]
            for key, ev in state.items()
            if ev.content.get("membership") in ("join", "invite")
        ]

    async def user_may_invite(self, inviter: str, invitee: str, room_id: str):
        graph = await self.store.graph_for([inviter, invitee])
        if not policy.allowed(inviter, invitee, graph):
            return Codes.FORBIDDEN, {"noto_reason": "contact_not_approved"}
        if not await self._allowed_with_room(invitee, room_id, exclude=set()):
            return Codes.FORBIDDEN, {"noto_reason": "room_member_not_approved"}
        return "NOT_SPAM"

    async def user_may_join_room(self, user_id: str, room_id: str, is_invited: bool):
        if not is_invited:
            return Codes.FORBIDDEN, {"noto_reason": "invite_only"}
        # Links may have been revoked between the invite and the join.
        if not await self._allowed_with_room(user_id, room_id, exclude=set()):
            return Codes.FORBIDDEN, {"noto_reason": "room_member_not_approved"}
        return "NOT_SPAM"

    async def user_may_create_room(self, user_id: str, room_config: dict):
        member = await self.store.member(user_id)
        if member is None:
            return Codes.FORBIDDEN, {"noto_reason": "not_a_family_member"}
        if not policy.room_config_is_private(room_config):
            return Codes.FORBIDDEN, {"noto_reason": "private_rooms_only"}
        return "NOT_SPAM"

    async def deny_always_3(self, a, b, c=None):  # alias / publish
        return Codes.FORBIDDEN, {"noto_reason": "not_available"}

    async def deny_always_5(self, a, b, c, d):  # 3pid invite
        return Codes.FORBIDDEN, {"noto_reason": "not_available"}

    async def check_event_for_spam(self, event):
        if not policy.event_is_allowed(event.type, event.content, getattr(event, "state_key", None)):
            return Codes.FORBIDDEN, {"noto_reason": "encrypted_messages_only"}
        return "NOT_SPAM"

    # ------------------------------------------------------------------
    # Actions used by the HTTP API
    # ------------------------------------------------------------------

    async def new_account(self, role: str, family_id: str, name: str) -> str:
        prefix = "p" if role == "parent" else "c"
        localpart = f"{prefix}-{secrets.token_hex(6)}"
        user_id = await self.api.register_user(localpart, displayname=name)
        await self.store.add_member(user_id, family_id, role, name)
        return user_id

    async def login_token(self, user_id: str) -> str:
        # Short-lived m.login.token: the parent's phone shows it as a QR code,
        # the child's phone scans it. No password ever exists for a child.
        return await self.api.create_login_token(user_id, duration_in_ms=5 * 60 * 1000)

    async def leave_shared_rooms(self, child_id: str, other_id: str) -> int:
        rooms = await self.store.shared_rooms(child_id, other_id)
        for room_id in rooms:
            try:
                await self.api.update_room_membership(child_id, child_id, room_id, "leave")
            except SynapseError as e:  # already left, etc.
                logger.info("leave %s %s: %s", child_id, room_id, e)
        return len(rooms)


def _err(code: int, errcode: str, msg: str) -> SynapseError:
    return SynapseError(code, msg, errcode)


class FamilyResource(DirectServeJsonResource):
    """`/_noto/v1/...` — the family API used by the parent and child apps."""

    isLeaf = True

    def __init__(self, module: NotoFamilyModule):
        super().__init__()
        self.m = module

    async def _async_render(self, request: Request):
        method = request.method.decode()
        parts = [p for p in request.path.decode().split("/") if p][2:]  # drop _noto, v1
        body = {}
        if method == "POST":
            raw = request.content.read() if request.content else b""
            body = json.loads(raw or b"{}")

        # Bootstrap: create a family + its first parent. In the product this is
        # replaced by the parent sign-up (identity check, consent, payment).
        if parts == ["families"] and method == "POST":
            auth = request.getHeader("Authorization") or ""
            if auth != f"Bearer {self.m.config['bootstrap_secret']}":
                raise _err(403, Codes.FORBIDDEN, "bootstrap secret required")
            name = str(body.get("parent_name", "Parent"))[:64]
            family_id = "f-" + secrets.token_hex(6)
            await self.m.store.add_family(family_id)
            parent = await self.m.new_account("parent", family_id, name)
            return 200, {
                "family_id": family_id,
                "user_id": parent,
                "login_token": await self.m.login_token(parent),
            }

        requester = await self.m.api.get_user_by_req(request)
        me = requester.user.to_string()
        member = await self.m.store.member(me)
        if member is None:
            raise _err(403, Codes.FORBIDDEN, "not a family member")

        # --- children (parent only) ---------------------------------------
        if parts == ["children"] and method == "POST":
            self._require_parent(member)
            name = str(body.get("name", "Enfant"))[:64]
            child = await self.m.new_account("child", member["family_id"], name)
            return 200, {"user_id": child, "login_token": await self.m.login_token(child)}

        if len(parts) == 3 and parts[0] == "children" and parts[2] == "login-token" and method == "POST":
            child = await self._own_child(member, parts[1])
            return 200, {"login_token": await self.m.login_token(child)}

        if len(parts) == 3 and parts[0] == "children" and parts[2] == "rooms" and method == "GET":
            child = await self._own_child(member, parts[1])
            return 200, {"rooms": await self.m.store.room_overview(child)}

        if parts == ["family"] and method == "GET":
            return 200, {
                "family_id": member["family_id"],
                "members": await self.m.store.family_members(member["family_id"]),
            }

        # --- friend codes (the child, or its parent) -----------------------
        if parts == ["friend-codes"] and method == "POST":
            child = await self._child_for(member, me, body.get("child"))
            code = "".join(secrets.choice(FRIEND_CODE_ALPHABET) for _ in range(8))
            expires = int(time.time() * 1000) + FRIEND_CODE_TTL_MS
            await self.m.store.add_friend_code(code, child, expires)
            return 200, {"code": code, "expires_ts": expires}

        # --- contact links --------------------------------------------------
        if parts == ["links"] and method == "POST":
            child = await self._child_for(member, me, body.get("child"))
            other = await self.m.store.redeem_friend_code(str(body.get("code", "")).upper())
            if other is None:
                raise _err(404, Codes.NOT_FOUND, "unknown or expired code")
            other_member = await self.m.store.member(other)
            child_member = await self.m.store.member(child)
            if other == child or other_member["family_id"] == child_member["family_id"]:
                raise _err(400, Codes.INVALID_PARAM, "same family: already allowed")
            # A parent creating the request counts as that family's approval;
            # a child creating it needs both parents.
            approver = me if member["role"] == "parent" else None
            link_id = await self.m.store.request_link(child, other, me, approver)
            return 200, {"link": await self.m.store.link(link_id)}

        if parts == ["links"] and method == "GET":
            self._require_parent(member)
            return 200, {"links": await self.m.store.links_for_family(member["family_id"])}

        if len(parts) == 3 and parts[0] == "links" and method == "POST" and parts[2] in ("approve", "revoke"):
            self._require_parent(member)
            link = await self.m.store.link(parts[1])
            if link is None:
                raise _err(404, Codes.NOT_FOUND, "no such link")
            side = await self._side_of(member, link)
            if parts[2] == "approve":
                await self.m.store.approve_link(link["id"], side, me)
            else:
                await self.m.store.revoke_link(link["id"], me)
                # Either family can end the contact. The revoking family's
                # child leaves every room it shares with the other child, so
                # no new message (or Megolm key) reaches the revoked contact.
                own, other = (link["child_a"], link["child_b"]) if side == "a" else (link["child_b"], link["child_a"])
                await self.m.leave_shared_rooms(own, other)
            return 200, {"link": await self.m.store.link(link["id"])}

        raise _err(404, Codes.UNRECOGNIZED, "unknown endpoint")

    # helpers -------------------------------------------------------------

    @staticmethod
    def _require_parent(member: dict):
        if member["role"] != "parent":
            raise _err(403, Codes.FORBIDDEN, "parents only")

    async def _own_child(self, member: dict, child_id: str) -> str:
        self._require_parent(member)
        child = await self.m.store.member(child_id)
        if child is None or child["role"] != "child" or child["family_id"] != member["family_id"]:
            raise _err(404, Codes.NOT_FOUND, "not your child")
        return child_id

    async def _child_for(self, member: dict, me: str, child_id: str | None) -> str:
        if member["role"] == "child":
            return me
        if not child_id:
            raise _err(400, Codes.MISSING_PARAM, "child is required")
        return await self._own_child(member, child_id)

    async def _side_of(self, member: dict, link: dict) -> str:
        for side in ("a", "b"):
            child = await self.m.store.member(link[f"child_{side}"])
            if child and child["family_id"] == member["family_id"]:
                return side
        raise _err(403, Codes.FORBIDDEN, "not a parent of either child")
