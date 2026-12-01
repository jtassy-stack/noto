"""End-to-end policy scenario against a running prototype homeserver.

    dev/run.sh            # in another terminal
    python3 tests/test_scenario.py

Standard library only. Uses the plain Matrix client-server API, exactly what
the iOS and Android SDKs send, and checks every refusal the family module is
supposed to enforce. Content encryption itself is checked by ../e2ee-check
(matrix-rust-sdk, the same core as the mobile SDKs).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
import uuid

HS = os.environ.get("HS", "http://127.0.0.1:8008")
BOOTSTRAP = os.environ.get("BOOTSTRAP_SECRET", "dev-bootstrap-secret-change-me")

passed = 0


def call(method: str, path: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else (b"{}" if method in ("POST", "PUT") else None)
    req = urllib.request.Request(HS + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return e.code, {"raw": raw.decode(errors="replace")}


def check(label: str, cond: bool, detail=None):
    global passed
    if not cond:
        print(f"FAIL  {label}  {detail if detail is not None else ''}")
        sys.exit(1)
    passed += 1
    print(f"ok    {label}")


def login(login_token: str) -> str:
    code, body = call("POST", "/_matrix/client/v3/login", body={"type": "m.login.token", "token": login_token})
    assert code == 200, body
    return body["access_token"]


class Account:
    def __init__(self, user_id: str, token: str, name: str):
        self.id, self.token, self.name = user_id, token, name


def new_family(parent_name: str) -> Account:
    code, body = call(
        "POST", "/_noto/v1/families", token=BOOTSTRAP, body={"parent_name": parent_name}
    )
    assert code == 200, body
    return Account(body["user_id"], login(body["login_token"]), parent_name)


def new_child(parent: Account, name: str) -> Account:
    code, body = call("POST", "/_noto/v1/children", parent.token, {"name": name})
    assert code == 200, body
    return Account(body["user_id"], login(body["login_token"]), name)


def create_room(who: Account, invite: list[Account] | None = None, **extra):
    body = {"invite": [a.id for a in (invite or [])], "is_direct": bool(invite and len(invite) == 1)}
    body.update(extra)
    return call("POST", "/_matrix/client/v3/createRoom", who.token, body)


def invite(who: Account, room: str, target: Account):
    return call("POST", f"/_matrix/client/v3/rooms/{room}/invite", who.token, {"user_id": target.id})


def join(who: Account, room: str):
    return call("POST", f"/_matrix/client/v3/rooms/{room}/join", who.token, {})


def send(who: Account, room: str, event_type: str, content: dict):
    return call(
        "PUT", f"/_matrix/client/v3/rooms/{room}/send/{event_type}/{uuid.uuid4().hex}", who.token, content
    )


def reason(body: dict) -> str | None:
    return body.get("noto_reason")


def main():
    # --- Accounts: only through the family API -------------------------------
    code, _ = call("POST", "/_matrix/client/v3/register", body={"username": "intrus", "password": "x" * 12})
    check("open registration is closed", code in (401, 403), code)
    code, body = call("POST", "/_noto/v1/families", token="wrong", body={})
    check("family bootstrap needs the secret", code == 403, body)

    martin = new_family("Parent Martin")
    dubois = new_family("Parent Dubois")
    durand = new_family("Parent Durand")
    lea = new_child(martin, "Léa")
    hugo = new_child(martin, "Hugo")  # Léa's brother
    tom = new_child(dubois, "Tom")
    zoe = new_child(durand, "Zoé")
    check("parents create child accounts, children log in with a one-time token", True)

    code, body = call(
        "POST", "/_matrix/client/v3/login",
        body={"type": "m.login.password", "identifier": {"type": "m.id.user", "user": lea.id}, "password": "x"},
    )
    check("password login is disabled", code in (400, 403), (code, body))

    code, body = call("POST", "/_noto/v1/children", lea.token, {"name": "x"})
    check("a child cannot create accounts", code == 403, body)

    # --- Family members talk freely ------------------------------------------
    code, body = create_room(lea, [hugo])
    check("Léa ↔ Hugo (siblings) without approval", code == 200, body)
    code, body = create_room(martin, [lea])
    check("Parent Martin ↔ Léa (own child)", code == 200, body)

    # --- Strangers are refused -----------------------------------------------
    code, body = create_room(lea, [tom])
    check("Léa → Tom refused before any approval", code == 403 and reason(body) == "contact_not_approved", body)
    code, body = create_room(dubois, [lea])
    check("another family's parent cannot reach Léa", code == 403, body)

    # --- Double accord: Tom gives Léa his friend code ------------------------
    code, body = call("POST", "/_noto/v1/friend-codes", tom.token, {})
    check("Tom gets a friend code", code == 200 and len(body["code"]) == 8, body)
    tom_code = body["code"]
    code, body = call("POST", "/_noto/v1/links", lea.token, {"code": tom_code})
    check("Léa enters Tom's code: request pending, nobody approved yet",
          code == 200 and not body["link"]["active"] and not body["link"]["approved_a"] and not body["link"]["approved_b"], body)
    link_lt = body["link"]["id"]
    code, body = call("POST", "/_noto/v1/links", hugo.token, {"code": tom_code})
    check("a friend code works only once", code == 404, body)

    code, body = call("POST", f"/_noto/v1/links/{link_lt}/approve", lea.token)
    check("a child cannot approve its own contact", code == 403, body)
    code, body = call("POST", f"/_noto/v1/links/{link_lt}/approve", durand.token)
    check("a parent outside both families cannot approve", code == 403, body)

    code, body = call("POST", f"/_noto/v1/links/{link_lt}/approve", martin.token)
    check("Parent Martin approves", code == 200 and not body["link"]["active"], body)
    code, body = create_room(lea, [tom])
    check("still refused with one approval out of two", code == 403, body)

    code, body = call("GET", "/_noto/v1/links", dubois.token)
    pending = [l for l in body["links"] if l["id"] == link_lt][0]
    check("Parent Dubois sees the request: Tom ↔ Léa, approved by the other family",
          pending["child_name"] == "Tom" and pending["contact_name"] == "Léa"
          and pending["approved_by_them"] and not pending["approved_by_us"], pending)

    code, body = call("POST", f"/_noto/v1/links/{link_lt}/approve", dubois.token)
    check("Parent Dubois approves: link active", code == 200 and body["link"]["active"], body)

    code, body = create_room(lea, [tom])
    check("Léa → Tom now allowed", code == 200, body)
    room_lt = body["room_id"]
    code, body = join(tom, room_lt)
    check("Tom joins", code == 200, body)

    # --- Content: encrypted only ---------------------------------------------
    code, body = send(lea, room_lt, "m.room.message", {"msgtype": "m.text", "body": "salut"})
    check("plaintext message refused by the server", code == 403 and reason(body) == "encrypted_messages_only", body)
    code, body = send(lea, room_lt, "m.room.encrypted", {
        "algorithm": "m.megolm.v1.aes-sha2", "ciphertext": "AwgAEn…", "device_id": "X", "sender_key": "Y", "session_id": "Z"})
    check("encrypted event accepted", code == 200, body)
    code, body = call("GET", f"/_matrix/client/v3/rooms/{room_lt}/state/m.room.encryption/", lea.token)
    check("room is encrypted (Megolm) by default", code == 200 and body.get("algorithm") == "m.megolm.v1.aes-sha2", body)

    # --- Parent visibility: who and when, never what --------------------------
    code, body = call("GET", f"/_noto/v1/children/{lea.id}/rooms", martin.token)
    room = [r for r in body["rooms"] if r["room_id"] == room_lt][0]
    names = sorted(m["display_name"] for m in room["members"])
    check("Parent Martin sees Léa's conversation with Tom (names, last activity)",
          names == ["Léa", "Tom"] and room["last_activity_ts"], room)
    check("…and the overview carries no message content", "content" not in json.dumps(body) and "body" not in json.dumps(body))
    code, body = call("GET", f"/_noto/v1/children/{lea.id}/rooms", dubois.token)
    check("Parent Dubois cannot list Léa's rooms", code == 404, body)
    code, body = call("GET", f"/_matrix/client/v3/rooms/{room_lt}/messages?dir=b", martin.token)
    check("Parent Martin cannot read the room (not a member)", code == 403, body)

    # --- Groups: every pair must be approved ----------------------------------
    code, body = call("POST", "/_noto/v1/friend-codes", durand.token, {"child": zoe.id})
    zoe_code = body["code"]
    code, body = call("POST", "/_noto/v1/links", martin.token, {"child": lea.id, "code": zoe_code})
    check("Parent Martin enters Zoé's code: counts as Martin's approval",
          code == 200 and (body["link"]["approved_a"] or body["link"]["approved_b"]) and not body["link"]["active"], body)
    link_lz = body["link"]["id"]
    call("POST", f"/_noto/v1/links/{link_lz}/approve", durand.token)
    code, body = invite(lea, room_lt, zoe)
    check("Léa cannot add Zoé to the room with Tom (Tom and Zoé not approved)",
          code == 403 and reason(body) == "room_member_not_approved", body)
    code, body = create_room(lea, [zoe])
    check("Léa ↔ Zoé one-to-one is fine", code == 200, body)

    # --- No public surface ----------------------------------------------------
    code, body = create_room(lea, preset="public_chat", visibility="public")
    check("public room refused", code == 403, body)
    code, body = create_room(lea, room_alias_name="club-secret")
    check("room alias refused", code == 403, body)
    code, body = create_room(lea)
    private_room = body["room_id"]
    code, body = join(tom, private_room)
    check("joining a room without an invite refused", code == 403, body)
    code, body = call("PUT", f"/_matrix/client/v3/rooms/{private_room}/state/m.room.join_rules/", lea.token, {"join_rule": "public"})
    check("making a room public later refused", code == 403, body)
    code, body = call("POST", "/_matrix/client/v3/user_directory/search", lea.token, {"search_term": "Tom"})
    check("user directory finds nobody", code == 200 and body.get("results") == [], body)

    # --- Revocation -----------------------------------------------------------
    code, body = call("POST", f"/_noto/v1/links/{link_lt}/revoke", dubois.token)
    check("Parent Dubois revokes Tom ↔ Léa", code == 200 and not body["link"]["active"], body)
    code, body = call("GET", f"/_matrix/client/v3/rooms/{room_lt}/joined_members", lea.token)
    check("Tom has left the shared room", tom.id not in body.get("joined", {}), body)
    code, body = invite(lea, room_lt, tom)
    check("Léa cannot re-invite Tom", code == 403, body)

    print(f"\n{passed} checks passed")


if __name__ == "__main__":
    main()
