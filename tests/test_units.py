import json
import unittest
from collections import Counter

from evaluate_generation import TRIAGE_CASES
from evaluate_resolution import load_cases
from support_tools import attempted_steps, has_open_login_issue
from ticket_data import group_key, normalize_text, LABELS


class TestTextProcessing(unittest.TestCase):
    def test_normalization(self):
        for raw in [" A\\nB ", "A\r\nB", "A\rB"]:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_text(raw), "A\nB")
        self.assertEqual(normalize_text(None), "")
        self.assertEqual(group_key("TICKET #45"), group_key("ticket 12"))

    def test_login_scope(self):
        for text in ["Login works now. Wrong charge.", "Not a login issue.",
                     "Die Anmeldung funktioniert wieder.", "Kein Login-Problem.", "Catalog in Germany"]:
            with self.subTest(text=text):
                self.assertFalse(has_open_login_issue(text))
        for text in ["Can't log in", "Login works now on Mac, but I cannot sign in on iOS.",
                     "Anmeldung nicht möglich", "I cannot sign-in"]:
            with self.subTest(text=text):
                self.assertTrue(has_open_login_issue(text))

    def test_previous_attempts(self):
        self.assertEqual(attempted_steps("Cache geleert, Passwort zurückgesetzt"), ["clear cache", "reset password"])
        self.assertEqual(attempted_steps("I cannot sign in"), [])


class TestFixtures(unittest.TestCase):
    def test_triage_examples(self):
        rows = json.loads(TRIAGE_CASES.read_text(encoding="utf-8"))
        self.assertEqual(len({t["ticket_id"] for t in rows}), len(rows))
        counts = Counter(t["group"] for t in rows)
        for group in ["normal", "very_short", "long_or_complex", "support_scope_boundary"]:
            self.assertGreaterEqual(counts[group], 5)
        for row in rows:
            for field, labels in LABELS.items():
                self.assertIn(row["reference"][field], labels)

    def test_case_groups(self):
        self.assertEqual(len(load_cases()), 7)
        self.assertGreaterEqual(len(load_cases(group="edge")), 9)
        with self.assertRaises(ValueError):
            load_cases(group="missing")
