from __future__ import annotations

import unittest
from pathlib import Path

from recordhub.internal.periodic_analysis.skills import MeetingFocusItem

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


class MeetingFocusTests(unittest.TestCase):
    def test_focus_accepts_spaced_idea(self):
        item = MeetingFocusItem(name="张三", focus=["好 idea", "兴趣"],
                                reason="提出了具体想法")
        self.assertEqual(item.focus, ["好idea", "兴趣"])

    def test_focus_prompt_uses_canonical_literal(self):
        text = (PROMPTS / "S07.txt").read_text(encoding="utf-8")
        self.assertIn("好idea", text)
        self.assertNotIn("好 idea", text)


if __name__ == "__main__":
    unittest.main()
