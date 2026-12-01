#!/usr/bin/env bash
# Runs the E2EE check against the local prototype homeserver (../server/dev/run.sh
# must be running), then reads the homeserver's database to prove it only stored
# ciphertext: the message text must not appear anywhere in the room's events.
set -euo pipefail
cd "$(dirname "$0")"
OUT=$(cargo run --quiet -- "${HS:-http://127.0.0.1:8008}")
echo "$OUT" | grep -v '^ROOM_ID=\|^SECRET='
ROOM_ID=$(echo "$OUT" | sed -n 's/^ROOM_ID=//p')
SECRET=$(echo "$OUT" | sed -n 's/^SECRET=//p')
python3 - "$ROOM_ID" "$SECRET" ../server/data/homeserver.db <<'PY'
import sqlite3, sys
room, secret, db = sys.argv[1:]
rows = sqlite3.connect(db).execute(
    "SELECT e.type, j.json FROM events e JOIN event_json j USING (event_id) WHERE e.room_id = ?", (room,)
).fetchall()
types = sorted({t for t, _ in rows})
assert "m.room.encrypted" in types, types
assert "m.room.message" not in types, types
leaks = [t for t, j in rows if secret in j or "CDI" in j]
assert not leaks, leaks
print(f"ok    server database: {len(rows)} events in the room, types {types}")
print("ok    the message text appears nowhere on the server (only Megolm ciphertext)")
PY
