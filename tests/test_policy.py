"""Deterministic authorization decisions without target-system access."""

import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from manual_ops_core import EXIT_OK, EXIT_POLICY
from manual_ops_core.policy import evaluate_action

try:
    from tests.test_contracts import make_scope
except ImportError:
    from test_contracts import make_scope


class PolicyTests(unittest.TestCase):
    def assert_blocked(self, decision):
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.exit_code, EXIT_POLICY)
        self.assertTrue(decision.reason)
        self.assertTrue(decision.gap_suggestion)
        self.assertEqual(decision.blocker_suggestion["type"], "authorization")
        self.assertEqual(decision.blocker_suggestion["attempts"], [])
        self.assertTrue(decision.blocker_suggestion["resume_when"])

    def test_read_only_blocks_each_write_category_even_when_flag_is_false(self):
        scope = make_scope(forbidden_actions=[])
        for category in ("create", "update", "delete", "import_export", "approval"):
            with self.subTest(category=category):
                decision = evaluate_action(scope, action_category=category, requires_write=False)
                self.assert_blocked(decision)
                self.assertIn("read_only", decision.reason)

    def test_read_only_blocks_write_flag_for_allowed_category(self):
        self.assert_blocked(evaluate_action(make_scope(), action_category="detail", requires_write=True))

    def test_read_only_blocks_autosave(self):
        decision = evaluate_action(
            make_scope(), action_category="detail", requires_write=False, may_trigger_autosave=True
        )
        self.assert_blocked(decision)
        self.assertIn("autosave", decision.reason)

    def test_unknown_action_is_first_block(self):
        decision = evaluate_action(
            make_scope(), action_category="delete", requires_write=True, action_known=False
        )
        self.assert_blocked(decision)
        self.assertIn("unknown", decision.reason.lower())

    def test_forbidden_action_wins_over_allowed_action(self):
        scope = make_scope(allowed_actions=["query"], forbidden_actions=["query"])
        decision = evaluate_action(scope, action_category="query", requires_write=False)
        self.assert_blocked(decision)
        self.assertIn("forbidden", decision.reason)

    def test_allowed_read_action_and_frozen_decision(self):
        decision = evaluate_action(make_scope(), action_category="query", requires_write=False)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.exit_code, EXIT_OK)
        self.assertIsNone(decision.gap_suggestion)
        self.assertIsNone(decision.blocker_suggestion)
        self.assertEqual(set(decision.to_dict()), {
            "allowed", "exit_code", "reason", "gap_suggestion", "blocker_suggestion"
        })
        with self.assertRaises(FrozenInstanceError):
            decision.allowed = False

    def test_controlled_write_only_allows_explicit_authorization(self):
        scope = make_scope(
            access_mode="controlled_write", allowed_actions=["query", "create"],
            forbidden_actions=["delete"]
        )
        self.assertTrue(evaluate_action(scope, action_category="create", requires_write=True).allowed)
        for category in ("update", "delete"):
            with self.subTest(category=category):
                self.assert_blocked(evaluate_action(scope, action_category=category, requires_write=True))

    def test_unlisted_read_action_is_blocked_and_serialization_is_detached(self):
        decision = evaluate_action(make_scope(), action_category="other", requires_write=False)
        self.assert_blocked(decision)
        rendered = decision.to_dict()
        rendered["blocker_suggestion"]["attempts"].append("demo")
        self.assertEqual(decision.blocker_suggestion["attempts"], [])


if __name__ == "__main__":
    unittest.main()
