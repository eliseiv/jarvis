import sys
import unittest
from unittest.mock import patch

import actions


class FakeDisplays:
    """Экран 2 принимает команду только с заданной попытки."""

    def __init__(self, works_from, edid=""):
        self.edid = edid
        self.values, self.tries, self.works_from = [80, 31], 0, works_from

    def list_monitors_info(self):
        return [{"method": type("WMI", (), {})}, {"method": type("VCP", (), {}), "edid": self.edid}]

    def get_brightness(self, display=None):
        return list(self.values) if display is None else [self.values[display]]

    def set_brightness(self, value, display):
        if display == 1:
            self.tries += 1
            if self.tries < self.works_from:
                return
        self.values[display] = value


class Brightness(unittest.TestCase):
    def run_with(self, works_from, **args):
        fake = FakeDisplays(works_from)
        with patch.dict(sys.modules, {"screen_brightness_control": fake}), patch("actions.time.sleep"):
            return actions.brightness(level=0, **args), fake

    def test_retries_until_display_confirms(self):
        text, fake = self.run_with(2)
        self.assertEqual((text, fake.values), ("Яркость: основной экран 0%, второй монитор 0%", [0, 0]))

    def test_only_requested_screen_changes(self):
        self.assertEqual(self.run_with(1, screen="second")[1].values, [80, 0])
        self.assertEqual(self.run_with(1, screen="main")[1].values, [0, 31])

    def test_does_not_touch_screen_already_at_target(self):
        fake = FakeDisplays(1)
        fake.values = [80, 0]
        with patch.dict(sys.modules, {"screen_brightness_control": fake}), patch("actions.time.sleep"):
            actions.brightness(level=0)
        self.assertEqual((fake.values, fake.tries), ([0, 0], 0))

    def test_reports_real_value(self):
        text, _ = self.run_with(99)
        self.assertIn("второй монитор 31%", text)
        self.assertIn("не все", text)


class S14Scale(unittest.TestCase):
    """Команда 0 / 1 / 8 / 10 / 60 / 100 даёт на мониторе 32 / 34 / 50 / 54 / 165 / 255."""

    def run_with(self, start, **args):
        fake = FakeDisplays(1, "00FFFFFFFFFFFF0006072212" + "00" * 100)
        fake.values = [80, start]
        with patch.dict(sys.modules, {"screen_brightness_control": fake}), patch("actions.time.sleep"):
            return actions.brightness(screen="second", **args), fake.values[1], fake.tries

    def test_percent_on_monitor_matches_request(self):
        for percent, command in ((100, 30), (54, 10), (50, 8), (34, 1), (32, 0)):
            self.assertEqual(self.run_with(20, level=percent)[1], command, percent)
        self.assertIn("50%", self.run_with(20, level=50)[0])

    def test_relative_change_uses_monitor_scale(self):
        self.assertEqual(self.run_with(8, delta=20)[1], 17)       # 50% + 20 → 70%

    def test_hundred_set_by_buttons_is_kept(self):
        self.assertEqual(self.run_with(31, level=100)[1:], (31, 0))

    def test_zero_set_by_buttons_is_kept(self):
        text, value, tries = self.run_with(0, level=0)
        self.assertEqual((value, tries), (0, 0))
        self.assertIn("только его кнопками", text)


if __name__ == "__main__":
    unittest.main()
