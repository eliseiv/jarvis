import tempfile
import threading
import unittest
from pathlib import Path

from intents import parse
from telegram_bot import TelegramBot


class FakeBot(TelegramBot):
    def __init__(self, path):
        self.calls, self.tasks, self.shown = [], [], []
        super().__init__("T", path, self.tasks.append, lambda s, t: self.shown.append((s, t)))

    def call(self, method, http_timeout=30, **params):
        self.calls.append((method, params))
        return {"message_id": 7} if method == "sendMessage" else True


def msg(chat_id, text, typ="private"):
    return {"update_id": 1, "message": {"chat": {"id": chat_id, "type": typ}, "text": text}}


class Bot(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "tg.json"
        self.bot = FakeBot(self.path)

    def test_pairing_then_only_owner(self):
        self.bot._handle(msg(111, "сделай что-нибудь"))
        self.assertIsNone(self.bot.owner)
        self.bot._handle(msg(111, self.bot.pair_code))
        self.assertEqual(self.bot.owner, 111)
        self.assertEqual(FakeBot(self.path).owner, 111)   # сохранилось на диск
        self.bot._handle(msg(222, "выключи ноутбук"))     # чужой
        self.bot._handle(msg(111, "какая погода"))
        self.assertEqual(self.bot.tasks, ["какая погода"])

    def test_away_commands(self):
        self.bot.state["owner_chat_id"] = 111
        self.bot._handle(msg(111, "/away"))
        self.assertTrue(self.bot.away)
        self.bot._handle(msg(111, "/back"))
        self.assertFalse(self.bot.away)

    def test_confirm_buttons(self):
        self.bot.state["owner_chat_id"] = 111
        out = []
        t = threading.Thread(target=lambda: out.append(self.bot.ask_confirm("Выключить?", timeout=5)))
        t.start()
        for _ in range(100):
            if self.bot.pending:
                break
            threading.Event().wait(0.01)
        key = next(iter(self.bot.pending))
        self.bot._handle({"update_id": 2, "callback_query": {"id": "c", "from": {"id": 222}, "data": f"yes:{key}"}})
        self.assertTrue(t.is_alive())  # чужое нажатие не считается
        self.bot._handle({"update_id": 3, "callback_query": {"id": "c", "from": {"id": 111}, "data": f"yes:{key}"}})
        t.join(2)
        self.assertEqual(out, [True])

    def test_voice_away_intents(self):
        self.assertEqual(parse("Джарвис, я ушёл").args, {"on": True})
        self.assertEqual(parse("я вернулся").args, {"on": False})


if __name__ == "__main__":
    unittest.main()


class ChatMatching(unittest.TestCase):
    def test_names(self):
        from telegram_user import match_score
        self.assertGreater(match_score("максим", "Максим Петров"), 0.8)
        self.assertGreater(match_score("maxim", "Максим"), 0.6)
        self.assertLess(match_score("мама", "Максим Петров"), 0.6)


class BrowserRules(unittest.TestCase):
    def test_risky_detection(self):
        from browser import Browser
        risky = Browser.is_risky
        self.assertTrue(risky({"label": "Сохранить", "tag": "button"}))
        self.assertTrue(risky({"label": "Удалить заказ", "tag": "a"}))
        self.assertTrue(risky({"label": "OK", "tag": "button", "inForm": True, "type": "submit"}))
        self.assertFalse(risky({"label": "Клиенты", "tag": "div"}))
        self.assertFalse(risky({"label": "Заказы", "tag": "a"}))
        self.assertFalse(risky({"label": "Фильтр", "tag": "button", "inForm": True, "type": "button"}))

    def test_tab_intent(self):
        self.assertEqual(parse("Джарвис, переключись на вкладку CRM").args, {"words": "crm"})
        self.assertEqual(parse("открой вкладку ERP").action, "browser_tab")
        self.assertEqual(parse("открой ютуб").action, "open_url")
