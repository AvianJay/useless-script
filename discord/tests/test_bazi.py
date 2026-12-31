import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

import discord


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ai_layout
import Bazi


class BaziViewTests(unittest.TestCase):
    def _view(self, *args, **kwargs):
        view = Bazi._build_bazi_view(Bazi.paipan(*args, **kwargs))
        collapsible, = (item for item in view.walk_children() if isinstance(item, discord.ui.Collapsible))
        return view, collapsible

    def test_long_details_are_collapsed_and_the_conclusions_are_not(self):
        for hour, pillars in ((12, "四柱"), (None, "三柱")):
            with self.subTest(hour=hour):
                view, collapsible = self._view(1990, 5, 15, hour, "女")
                self.assertEqual([item.label for item in collapsible.items], ["柱位詳解", "十神註解", "大運排列"])
                self.assertFalse(any(item.expanded for item in collapsible.items))
                hidden = "\n".join(text.content for text in collapsible.walk_children())
                shown = "\n".join(
                    item.content for item in view.walk_children()
                    if isinstance(item, discord.ui.TextDisplay) and item.content not in hidden
                )
                for text in (pillars, "五行統計", "日主分析", "用神喜忌", "僅供參考"):
                    self.assertIn(text, shown)
                self.assertEqual(hidden.count("神煞："), 4 if hour is not None else 3)
                self.assertEqual(hidden.count("歲｜"), 8)

    def test_every_chart_fits_in_one_message(self):
        day = date(1900, 1, 31)
        while day <= date(2099, 12, 31):
            view, _ = self._view(day.year, day.month, day.day, day.toordinal() % 24, "男")
            self.assertLessEqual(view.total_children_count, 40)
            self.assertLessEqual(view.content_length(), 4000)
            self.assertLessEqual(ai_layout.message_size(view.to_components()), ai_layout.BYTE_BUDGET)
            day += timedelta(days=97)


if __name__ == "__main__":
    unittest.main()
