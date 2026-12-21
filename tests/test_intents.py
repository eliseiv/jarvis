import datetime as dt
import unittest

from intents import parse
from reminders import parse_reminder


def act(text):
    i = parse(text)
    return (i.action, i.args) if i else None


class Intents(unittest.TestCase):
    def test_power(self):
        for text, action in {
            "Джарвис, выключи ноутбук.": "shutdown", "Выключение ноутбука": "shutdown",
            "Заверши работу": "shutdown", "Перезагрузи ноутбук": "restart", "Перезагрузка": "restart",
            "Вход в режим гибернации": "hibernate", "Гибернация": "hibernate",
            "Переведи в спящий режим": "sleep", "Усни": "sleep", "Заблокируй компьютер": "lock",
        }.items():
            self.assertEqual(act(text)[0], action, text)
            self.assertEqual(parse(text).confirm, action != "lock", text)

    def test_negation(self):
        self.assertIsNone(parse("не выключай ноутбук"))

    def test_volume(self):
        self.assertEqual(act("Громкость 30"), ("volume", {"level": 30}))
        self.assertEqual(act("Поставь громкость на 45%"), ("volume", {"level": 45}))
        self.assertEqual(act("Сделай погромче"), ("volume", {"delta": 10}))
        self.assertEqual(act("Сделай тише"), ("volume", {"delta": -10}))
        self.assertEqual(act("Выключи звук"), ("mute", {"on": True}))
        self.assertEqual(act("Включи звук"), ("mute", {"on": False}))

    def test_words_for_levels(self):
        for t in ("поставь яркость экранов на ноль", "яркость экранов на нотку", "яркость на минимум на оба монитора"):
            self.assertEqual(act(t), ("brightness", {"level": 0}), t)
        self.assertEqual(act("громкость на максимум"), ("volume", {"level": 100}))
        self.assertEqual(act("подсветку на минимум"), ("backlight", {"level": 0}))

    def test_brightness_of_one_screen(self):
        for t in ("Поставь яркость второго монитора на 0%", "яркость 2 монитора на 0", "яркость на мониторе 2 на ноль",
                  "яркость 2-го монитора на минимум", "яркость дополнительного экрана на 0"):
            self.assertEqual(act(t), ("brightness", {"level": 0, "screen": "second"}), t)
        self.assertEqual(act("яркость основного монитора на 70"), ("brightness", {"level": 70, "screen": "main"}))
        self.assertEqual(act("сделай второй монитор темнее"), ("brightness", {"delta": -20, "screen": "second"}))
        self.assertEqual(act("яркость на обоих мониторах на 40"), ("brightness", {"level": 40}))
        self.assertIsNone(act("яркость основного на 100 а второго на 0"))   # разные значения — для Claude

    def test_brightness(self):
        self.assertEqual(act("Яркость 70"), ("brightness", {"level": 70}))
        self.assertEqual(act("Яркость экрана на 20 процентов"), ("brightness", {"level": 20}))
        self.assertEqual(act("Сделай ярче"), ("brightness", {"delta": 20}))
        self.assertEqual(act("Сделай темнее"), ("brightness", {"delta": -20}))

    def test_backlight_and_fans(self):
        self.assertEqual(act("Выключи подсветку"), ("backlight", {"on": False}))
        self.assertEqual(act("Включи подсветку"), ("backlight", {"on": True}))
        self.assertEqual(act("Вентиляторы на максимум"), ("pad_fans", {"mode": "Fixed", "level": "High"}))
        self.assertEqual(act("Вентиляторы 2200 оборотов"), ("pad_fans", {"mode": "Fixed", "rpm": 2200}))
        self.assertEqual(act("Тихий режим вентиляторов"), ("pad_fans", {"mode": "Smart", "preset": "Quiet"}))
        self.assertEqual(act("Выключи вентиляторы"), ("pad_fans", {"mode": "Off"}))
        self.assertEqual(act("Подсветка на 40%"), ("backlight", {"level": 40}))
        self.assertEqual(act("Вентиляторы ноутбука на максимум"), ("blade_fans", {"mode": "max"}))
        self.assertEqual(act("Вентиляторы ноутбука 4000 оборотов"), ("blade_fans", {"rpm": 4000}))
        self.assertEqual(act("Верни вентиляторы ноутбука в авто"), ("blade_fans", {"mode": "auto"}))
        self.assertEqual(act("Вентиляторы подставки на максимум"), ("pad_fans", {"mode": "Fixed", "level": "High"}))
        self.assertEqual(act("Включи режим турбо"), ("performance", {"mode": "turbo"}))
        self.assertEqual(act("Включи режим turbo"), ("performance", {"mode": "turbo"}))
        self.assertEqual(act("Тихий режим"), ("performance", {"mode": "silent"}))
        self.assertEqual(act("Сбалансированный режим"), ("performance", {"mode": "balanced"}))
        self.assertEqual(act("Тихий режим вентиляторов"), ("pad_fans", {"mode": "Smart", "preset": "Quiet"}))
        self.assertEqual(act("Статус ноутбука")[0], "laptop_status")
        self.assertEqual(act("Переведи в спящий режим")[0], "sleep")

    def test_apps(self):
        self.assertEqual(act("Открой хром"), ("open_app", {"app": "chrome"}))
        self.assertEqual(act("Открой Chrome"), ("open_app", {"app": "chrome"}))
        self.assertEqual(act("Открой браузер"), ("open_app", {"app": "chrome"}))
        self.assertEqual(act("Запусти Телеграм"), ("open_app", {"app": "telegram"}))
        self.assertEqual(act("Открой Telegram"), ("open_app", {"app": "telegram"}))

    def test_reminders(self):
        self.assertEqual(act("Напомни через 10 минут выпить воды"),
                         ("add_reminder", {"delay": 600, "text": "выпить воды"}))
        self.assertEqual(act("Напомни мне позвонить маме через полчаса"),
                         ("add_reminder", {"delay": 1800, "text": "позвонить маме"}))
        self.assertEqual(act("Напомни через час про встречу")[1]["delay"], 3600)
        self.assertEqual(act("Напомни через пять минут проверить почту")[1]["delay"], 300)
        self.assertEqual(act("Какие у меня напоминания")[0], "list_reminders")
        self.assertEqual(act("Отмени все напоминания")[0], "clear_reminders")
        self.assertEqual(act("Напомни про что-нибудь")[0], "unknown")

    def test_reminder_at_time(self):
        now = dt.datetime(2026, 12, 18, 17, 0)
        self.assertEqual(parse_reminder("напомни в 18:30 забрать посылку", now), (5400, "забрать посылку"))
        self.assertEqual(parse_reminder("напомни в 9 утра", now)[0], 16 * 3600)

    def test_unknown(self):
        self.assertIsNone(parse("Какая сегодня погода"))
        self.assertIsNone(parse("Джарвис"))


if __name__ == "__main__":
    unittest.main()


class Hallucinations(unittest.TestCase):
    def test_filter(self):
        from stt import is_hallucination
        self.assertTrue(is_hallucination("Субтитры создавал DimaTorzok"))
        self.assertTrue(is_hallucination("Продолжение следует..."))
        self.assertFalse(is_hallucination("Открой Chrome"))
        self.assertFalse(is_hallucination("напомни через 10 минут"))


class Compound(unittest.TestCase):
    def test_compound(self):
        from intents import is_compound
        self.assertTrue(is_compound("Джарвис, открой хром и включи ютуб"))
        self.assertTrue(is_compound("сделай потише, а потом открой телеграм"))
        self.assertTrue(is_compound("поставь подставку на тихий режим а также яркость экранов на минимум"))
        self.assertTrue(is_compound("яркость и подсветку на максимум"))
        self.assertFalse(is_compound("открой хром"))
        self.assertFalse(is_compound("напомни через 10 минут выпить воды и поесть"))

    def test_sites(self):
        self.assertEqual(act("включи ютуб"), ("open_url", {"url": "https://www.youtube.com"}))
        self.assertEqual(act("Открой YouTube"), ("open_url", {"url": "https://www.youtube.com"}))
        self.assertEqual(act("открой вк"), ("open_url", {"url": "https://vk.com"}))
        self.assertEqual(act("открой почту"), ("open_url", {"url": "https://mail.google.com"}))
        self.assertEqual(act("открой хром")[0], "open_app")
