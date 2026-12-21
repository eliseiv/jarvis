import sys
import unittest
from unittest.mock import patch

import actions


class FakeDisplays:
    """Экран 2 принимает команду только с заданной попытки."""

    def __init__(self, works_from):
        self.values, self.tries, self.works_from = [80, 31], 0, works_from

    def get_brightness(self, display=None):
        return list(self.values) if display is None else [self.values[display]]

    def set_brightness(self, value, display):
        if display == 1:
            self.tries += 1
            if self.tries < self.works_from:
                return
        self.values[display] = value


class Brightness(unittest.TestCase):
    def run_with(self, works_from):
        fake = FakeDisplays(works_from)
        with patch.dict(sys.modules, {"screen_brightness_control": fake}), patch("actions.time.sleep"):
            return actions.brightness(level=0), fake

    def test_retries_until_display_confirms(self):
        text, fake = self.run_with(2)
        self.assertEqual((text, fake.values), ("Яркость 0% (экранов: 2)", [0, 0]))

    def test_reports_real_value(self):
        text, _ = self.run_with(99)
        self.assertIn("экран 2 — 31%", text)
        self.assertIn("не все", text)


if __name__ == "__main__":
    unittest.main()
