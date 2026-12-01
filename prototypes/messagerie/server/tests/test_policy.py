"""Unit tests for the pure policy rules (no homeserver, standard library only).

    python3 tests/test_policy.py
"""

import importlib.util
import pathlib
import sys
import unittest

_spec = importlib.util.spec_from_file_location(
    "policy", pathlib.Path(__file__).resolve().parent.parent / "noto_family" / "policy.py"
)
policy = importlib.util.module_from_spec(_spec)
sys.modules["policy"] = policy
_spec.loader.exec_module(policy)

G = policy.Graph(
    members={
        "@pm": ("martin", "parent"), "@lea": ("martin", "child"), "@hugo": ("martin", "child"),
        "@pd": ("dubois", "parent"), "@tom": ("dubois", "child"),
        "@zoe": ("durand", "child"),
    },
    links={frozenset(("@lea", "@tom")), frozenset(("@lea", "@zoe"))},
)


class Allowed(unittest.TestCase):
    def test_family(self):
        self.assertTrue(policy.allowed("@lea", "@hugo", G))
        self.assertTrue(policy.allowed("@pm", "@lea", G))

    def test_linked_children(self):
        self.assertTrue(policy.allowed("@lea", "@tom", G))
        self.assertTrue(policy.allowed("@tom", "@lea", G))

    def test_unlinked_children(self):
        self.assertFalse(policy.allowed("@tom", "@zoe", G))
        self.assertFalse(policy.allowed("@hugo", "@tom", G))  # a sibling's friend is not a friend

    def test_other_family_parent(self):
        self.assertFalse(policy.allowed("@pd", "@lea", G))
        self.assertFalse(policy.allowed("@pm", "@pd", G))

    def test_unknown_account(self):
        self.assertFalse(policy.allowed("@admin", "@lea", G))

    def test_room_needs_every_pair(self):
        self.assertTrue(policy.may_be_in_room("@lea", ["@tom", "@zoe"], G))
        self.assertFalse(policy.may_be_in_room("@zoe", ["@lea", "@tom"], G))

    def test_link_needs_both(self):
        self.assertFalse(policy.link_is_active(True, False, False))
        self.assertFalse(policy.link_is_active(True, True, True))
        self.assertTrue(policy.link_is_active(True, True, False))


class Rooms(unittest.TestCase):
    def test_private_only(self):
        self.assertTrue(policy.room_config_is_private({"preset": "trusted_private_chat", "is_direct": True}))
        self.assertFalse(policy.room_config_is_private({"visibility": "public"}))
        self.assertFalse(policy.room_config_is_private({"preset": "public_chat"}))
        self.assertFalse(policy.room_config_is_private({"room_alias_name": "x"}))
        self.assertFalse(policy.room_config_is_private(
            {"initial_state": [{"type": "m.room.join_rules", "state_key": "", "content": {"join_rule": "public"}}]}))

    def test_events(self):
        self.assertFalse(policy.event_is_allowed("m.room.message", {"body": "hi"}, None))
        self.assertTrue(policy.event_is_allowed("m.room.encrypted", {}, None))
        self.assertFalse(policy.event_is_allowed("m.room.history_visibility", {"history_visibility": "world_readable"}, ""))
        self.assertFalse(policy.event_is_allowed("m.room.encryption", {"algorithm": "none"}, ""))
        self.assertTrue(policy.event_is_allowed("m.room.encryption", {"algorithm": "m.megolm.v1.aes-sha2"}, ""))


if __name__ == "__main__":
    unittest.main()
