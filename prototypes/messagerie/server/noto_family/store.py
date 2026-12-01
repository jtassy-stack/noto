"""Family graph storage, in the homeserver's own database (SQLite or Postgres).

Synapse converts the `?` placeholders for Postgres, so the same SQL runs on
both. Tables are prefixed `noto_` and never touch Synapse's own tables, except
read-only queries on `local_current_membership` / `room_memberships` /
`events` for the parent's room overview (metadata only, never content).
"""

from __future__ import annotations

import secrets
import time
from typing import Any

from synapse.module_api import ModuleApi

from .policy import Graph, link_is_active

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS noto_families (
        family_id TEXT PRIMARY KEY,
        created_ts BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS noto_members (
        user_id TEXT PRIMARY KEY,
        family_id TEXT NOT NULL,
        role TEXT NOT NULL,
        display_name TEXT NOT NULL,
        created_ts BIGINT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS noto_members_family ON noto_members(family_id)",
    """CREATE TABLE IF NOT EXISTS noto_friend_codes (
        code TEXT PRIMARY KEY,
        child_id TEXT NOT NULL,
        expires_ts BIGINT NOT NULL
    )""",
    # child_a < child_b so a pair has exactly one row.
    """CREATE TABLE IF NOT EXISTS noto_links (
        id TEXT PRIMARY KEY,
        child_a TEXT NOT NULL,
        child_b TEXT NOT NULL,
        requested_by TEXT NOT NULL,
        created_ts BIGINT NOT NULL,
        approved_a_by TEXT,
        approved_a_ts BIGINT,
        approved_b_by TEXT,
        approved_b_ts BIGINT,
        revoked_by TEXT,
        revoked_ts BIGINT
    )""",
    "CREATE INDEX IF NOT EXISTS noto_links_a ON noto_links(child_a)",
    "CREATE INDEX IF NOT EXISTS noto_links_b ON noto_links(child_b)",
]


def _now() -> int:
    return int(time.time() * 1000)


class FamilyStore:
    def __init__(self, api: ModuleApi):
        self.api = api
        self._ready = False

    async def _run(self, desc: str, fn, *args):
        if not self._ready:
            def setup(txn):
                for stmt in SCHEMA:
                    txn.execute(stmt)
            await self.api.run_db_interaction("noto_schema", setup)
            self._ready = True
        return await self.api.run_db_interaction(desc, fn, *args)

    # families & members ----------------------------------------------------

    async def add_family(self, family_id: str) -> None:
        def f(txn):
            txn.execute("INSERT INTO noto_families VALUES (?, ?)", (family_id, _now()))
        await self._run("noto_add_family", f)

    async def add_member(self, user_id: str, family_id: str, role: str, name: str) -> None:
        def f(txn):
            txn.execute(
                "INSERT INTO noto_members VALUES (?, ?, ?, ?, ?)",
                (user_id, family_id, role, name, _now()),
            )
        await self._run("noto_add_member", f)

    async def member(self, user_id: str) -> dict | None:
        def f(txn):
            txn.execute(
                "SELECT family_id, role, display_name FROM noto_members WHERE user_id = ?",
                (user_id,),
            )
            return txn.fetchone()
        row = await self._run("noto_member", f)
        if row is None:
            return None
        return {"user_id": user_id, "family_id": row[0], "role": row[1], "display_name": row[2]}

    async def family_members(self, family_id: str) -> list[dict]:
        def f(txn):
            txn.execute(
                "SELECT user_id, role, display_name FROM noto_members WHERE family_id = ? ORDER BY created_ts",
                (family_id,),
            )
            return txn.fetchall()
        rows = await self._run("noto_family_members", f)
        return [{"user_id": r[0], "role": r[1], "display_name": r[2]} for r in rows]

    async def graph_for(self, user_ids: list[str]) -> Graph:
        """Members + active links among `user_ids` (one decision's worth)."""
        ids = sorted(set(user_ids))

        def f(txn):
            qs = ",".join("?" * len(ids))
            txn.execute(f"SELECT user_id, family_id, role FROM noto_members WHERE user_id IN ({qs})", ids)
            members = {r[0]: (r[1], r[2]) for r in txn.fetchall()}
            txn.execute(
                f"""SELECT child_a, child_b FROM noto_links
                    WHERE child_a IN ({qs}) AND child_b IN ({qs})
                      AND approved_a_ts IS NOT NULL AND approved_b_ts IS NOT NULL
                      AND revoked_ts IS NULL""",
                ids + ids,
            )
            links = {frozenset(r) for r in txn.fetchall()}
            return Graph(members=members, links=links)

        return await self._run("noto_graph_for", f)

    # friend codes ----------------------------------------------------------

    async def add_friend_code(self, code: str, child_id: str, expires_ts: int) -> None:
        def f(txn):
            txn.execute("DELETE FROM noto_friend_codes WHERE expires_ts < ?", (_now(),))
            txn.execute("INSERT INTO noto_friend_codes VALUES (?, ?, ?)", (code, child_id, expires_ts))
        await self._run("noto_add_friend_code", f)

    async def redeem_friend_code(self, code: str) -> str | None:
        """One use only: the code is deleted when redeemed."""
        def f(txn):
            txn.execute(
                "SELECT child_id FROM noto_friend_codes WHERE code = ? AND expires_ts >= ?",
                (code, _now()),
            )
            row = txn.fetchone()
            txn.execute("DELETE FROM noto_friend_codes WHERE code = ?", (code,))
            return row[0] if row else None
        return await self._run("noto_redeem_friend_code", f)

    # links -----------------------------------------------------------------

    async def request_link(self, child: str, other: str, requested_by: str, approver: str | None) -> str:
        a, b = sorted((child, other))
        approver_side = None
        if approver is not None:
            approver_side = "a" if child == a else "b"

        def f(txn):
            # Re-requesting an existing pair reopens it (approvals start over).
            txn.execute("SELECT id FROM noto_links WHERE child_a = ? AND child_b = ?", (a, b))
            row = txn.fetchone()
            link_id = row[0] if row else "l-" + secrets.token_hex(6)
            if row:
                txn.execute(
                    """UPDATE noto_links SET requested_by = ?, created_ts = ?,
                       approved_a_by = NULL, approved_a_ts = NULL,
                       approved_b_by = NULL, approved_b_ts = NULL,
                       revoked_by = NULL, revoked_ts = NULL WHERE id = ?""",
                    (requested_by, _now(), link_id),
                )
            else:
                txn.execute(
                    "INSERT INTO noto_links (id, child_a, child_b, requested_by, created_ts) VALUES (?, ?, ?, ?, ?)",
                    (link_id, a, b, requested_by, _now()),
                )
            if approver_side:
                txn.execute(
                    f"UPDATE noto_links SET approved_{approver_side}_by = ?, approved_{approver_side}_ts = ? WHERE id = ?",
                    (approver, _now(), link_id),
                )
            return link_id

        return await self._run("noto_request_link", f)

    async def approve_link(self, link_id: str, side: str, parent: str) -> None:
        assert side in ("a", "b")

        def f(txn):
            txn.execute(
                f"UPDATE noto_links SET approved_{side}_by = ?, approved_{side}_ts = ? WHERE id = ? AND revoked_ts IS NULL",
                (parent, _now(), link_id),
            )
        await self._run("noto_approve_link", f)

    async def revoke_link(self, link_id: str, parent: str) -> None:
        def f(txn):
            txn.execute(
                "UPDATE noto_links SET revoked_by = ?, revoked_ts = ? WHERE id = ?",
                (parent, _now(), link_id),
            )
        await self._run("noto_revoke_link", f)

    _LINK_COLS = (
        "id, child_a, child_b, requested_by, created_ts, approved_a_ts, approved_b_ts, revoked_ts"
    )

    @staticmethod
    def _link_row(r) -> dict:
        return {
            "id": r[0],
            "child_a": r[1],
            "child_b": r[2],
            "requested_by": r[3],
            "created_ts": r[4],
            "approved_a": r[5] is not None,
            "approved_b": r[6] is not None,
            "revoked": r[7] is not None,
            "active": link_is_active(r[5] is not None, r[6] is not None, r[7] is not None),
        }

    async def link(self, link_id: str) -> dict | None:
        def f(txn):
            txn.execute(f"SELECT {self._LINK_COLS} FROM noto_links WHERE id = ?", (link_id,))
            return txn.fetchone()
        row = await self._run("noto_link", f)
        return self._link_row(row) if row else None

    async def links_for_family(self, family_id: str) -> list[dict]:
        """What a parent sees: each link of their children, with the other
        child's name and family. Never any message."""
        def f(txn):
            txn.execute(
                f"""SELECT {self._LINK_COLS} FROM noto_links
                    WHERE child_a IN (SELECT user_id FROM noto_members WHERE family_id = ?)
                       OR child_b IN (SELECT user_id FROM noto_members WHERE family_id = ?)
                    ORDER BY created_ts DESC""",
                (family_id, family_id),
            )
            rows = txn.fetchall()
            txn.execute("SELECT user_id, family_id, display_name FROM noto_members")
            names = {r[0]: (r[1], r[2]) for r in txn.fetchall()}
            return rows, names

        rows, names = await self._run("noto_links_for_family", f)
        out = []
        for r in rows:
            link = self._link_row(r)
            own_side = "a" if names.get(link["child_a"], ("",))[0] == family_id else "b"
            other_side = "b" if own_side == "a" else "a"
            own, other = link[f"child_{own_side}"], link[f"child_{other_side}"]
            link.update(
                child=own,
                child_name=names.get(own, ("", "?"))[1],
                contact=other,
                contact_name=names.get(other, ("", "?"))[1],
                approved_by_us=link[f"approved_{own_side}"],
                approved_by_them=link[f"approved_{other_side}"],
            )
            out.append(link)
        return out

    # rooms (metadata only) -------------------------------------------------

    async def shared_rooms(self, u: str, v: str) -> list[str]:
        def f(txn):
            txn.execute(
                """SELECT a.room_id FROM local_current_membership a
                   JOIN local_current_membership b ON a.room_id = b.room_id
                   WHERE a.user_id = ? AND b.user_id = ?
                     AND a.membership IN ('join', 'invite') AND b.membership IN ('join', 'invite')""",
                (u, v),
            )
            return [r[0] for r in txn.fetchall()]
        return await self._run("noto_shared_rooms", f)

    async def room_overview(self, child: str) -> list[dict[str, Any]]:
        """For the parent: the child's rooms, who is in them, last activity.

        Reads membership and the timestamp of the last event; event content
        is encrypted anyway and is never read here.
        """
        def f(txn):
            txn.execute(
                "SELECT room_id FROM local_current_membership WHERE user_id = ? AND membership = 'join'",
                (child,),
            )
            rooms = [r[0] for r in txn.fetchall()]
            out = []
            for room_id in rooms:
                txn.execute(
                    """SELECT state_key, membership FROM current_state_events
                       WHERE room_id = ? AND type = 'm.room.member' AND membership IN ('join', 'invite')""",
                    (room_id,),
                )
                members = [r[0] for r in txn.fetchall()]
                txn.execute("SELECT MAX(origin_server_ts) FROM events WHERE room_id = ?", (room_id,))
                last = txn.fetchone()[0]
                out.append({"room_id": room_id, "members": members, "last_activity_ts": last})
            txn.execute("SELECT user_id, display_name FROM noto_members")
            names = dict(txn.fetchall())
            return out, names

        rooms, names = await self._run("noto_room_overview", f)
        for room in rooms:
            room["members"] = [{"user_id": m, "display_name": names.get(m, "?")} for m in room["members"]]
        return rooms
