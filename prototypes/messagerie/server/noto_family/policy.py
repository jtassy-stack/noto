"""Pure policy rules: who may talk to whom, which rooms and events are allowed.

No Synapse import here, so the rules are unit tested on their own and can be
ported as-is to another server if we ever leave Synapse.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable


@dataclass
class Graph:
    """The slice of the family graph needed for one decision."""

    # user_id -> (family_id, role) where role is "parent" or "child"
    members: dict[str, tuple[str, str]] = field(default_factory=dict)
    # active (approved by both families, not revoked) child <-> child links
    links: set[frozenset[str]] = field(default_factory=set)


def allowed(u: str, v: str, g: Graph) -> bool:
    """May `u` and `v` be in the same conversation?

    * same account: yes
    * unknown account (not created through the family API): never
    * same family (parents, children, siblings): yes
    * two children of different families: only with an active link, i.e.
      approved by a parent on each side
    * anything else (a parent and another family's child, two parents of
      different families): no, in this first version
    """
    if u == v:
        return True
    mu, mv = g.members.get(u), g.members.get(v)
    if mu is None or mv is None:
        return False
    if mu[0] == mv[0]:
        return True
    if mu[1] == "child" and mv[1] == "child":
        return frozenset((u, v)) in g.links
    return False


def may_be_in_room(user: str, others: Iterable[str], g: Graph) -> bool:
    """A user may join or be invited only if allowed with EVERY other member."""
    return all(allowed(user, o, g) for o in others)


def link_is_active(approved_a: bool, approved_b: bool, revoked: bool) -> bool:
    return approved_a and approved_b and not revoked


def room_config_is_private(cfg: dict) -> bool:
    """Only invite-only, unpublished, alias-less rooms."""
    if cfg.get("visibility", "private") != "private":
        return False
    if cfg.get("preset") == "public_chat":
        return False
    if cfg.get("room_alias_name"):
        return False
    for ev in cfg.get("initial_state", []) or []:
        if not event_is_allowed(ev.get("type", ""), ev.get("content", {}) or {}, ev.get("state_key", "")):
            return False
    return True


# Event types that carry user content and must therefore arrive encrypted
# (as m.room.encrypted). The server refuses them in clear text.
CONTENT_EVENT_TYPES = {
    "m.room.message",
    "m.sticker",
    "m.reaction",
    "m.poll.start",
    "m.poll.response",
    "org.matrix.msc3381.poll.start",
    "org.matrix.msc3381.poll.response",
    "m.call.invite",
}


def event_is_allowed(event_type: str, content: dict, state_key: str | None) -> bool:
    if event_type in CONTENT_EVENT_TYPES:
        return False
    if event_type == "m.room.join_rules" and content.get("join_rule") not in ("invite", None):
        return False
    if event_type == "m.room.history_visibility" and content.get("history_visibility") == "world_readable":
        return False
    if event_type == "m.room.guest_access" and content.get("guest_access") == "can_join":
        return False
    if event_type == "m.room.encryption" and content.get("algorithm") != "m.megolm.v1.aes-sha2":
        return False
    return True
