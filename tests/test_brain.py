import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import brain
from assistant import Assistant
from reminders import Reminders


def msg(stop, *blocks):
    return NS(stop_reason=stop, content=list(blocks),
              usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0))


def text(t):
    return NS(type="text", text=t)


def call(name, args, id_="t1"):
    return NS(type="tool_use", name=name, input=args, id=id_)


class FakeClient:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return self.replies.pop(0)


class BrainLoop(unittest.TestCase):
    def setUp(self):
        self.shown = []
        self.rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        self.answers = []
        self.b = brain.Brain(lambda s, t: self.shown.append((s, t)), lambda q: self.answers.pop(0),
                             self.rem)

    def run_with(self, replies, prompt):
        self.b.client = FakeClient(replies)
        return self.b.ask(prompt)

    def test_tool_then_answer(self):
        with patch("actions.volume", return_value="Громкость 30%") as vol:
            out = self.run_with([msg("tool_use", call("set_volume", {"level": 30})),
                                 msg("end_turn", text("Поставил 30%."))], "сделай потише, процентов 30")
        vol.assert_called_once_with(level=30, delta=None)
        self.assertEqual(out, "Поставил 30%.")
        self.assertEqual(self.shown[-1], ("answer", "Поставил 30%."))
        req = self.b.client.requests[1]
        results = req["messages"][-1]["content"]
        self.assertEqual(results[0]["content"], "Громкость 30%")
        self.assertEqual(req["model"], "claude-sonnet-5-5")
        self.assertEqual(req["fallbacks"], "default")

    def test_confirmation_declined(self):
        self.answers = [False]
        with patch("claude_sessions.send") as send, patch("claude_sessions.find"):
            self.run_with([msg("tool_use", call("send_to_claude_session", {"name": "Synapse", "text": "x"})),
                           msg("end_turn", text("Не отправил."))], "напиши синапсу x")
        send.assert_not_called()
        result = self.b.client.requests[1]["messages"][-1]["content"][0]["content"]
        self.assertIn("не подтвердил", result)

    def test_power_needs_confirmation_lock_does_not(self):
        self.answers = [True]
        with patch("actions.shutdown", return_value="Выключаю") as off, patch("actions.lock", return_value="ok") as lk:
            self.run_with([msg("tool_use", call("laptop_power", {"action": "lock"}), call("laptop_power", {"action": "shutdown"}, "t2")),
                           msg("end_turn", text("Готово."))], "заблокируй и выключи")
        lk.assert_called_once(); off.assert_called_once()
        self.assertEqual(self.answers, [])  # спросили ровно один раз — про выключение

    def test_tool_error_is_reported_to_claude(self):
        with patch("actions.backlight", side_effect=brain.actions.ActionError("Synapse Lite не запущен")):
            self.run_with([msg("tool_use", call("set_backlight", {"on": False})),
                           msg("end_turn", text("Synapse не запущен."))], "выключи подсветку")
        res = self.b.client.requests[1]["messages"][-1]["content"][0]
        self.assertTrue(res["is_error"])

    def test_reminder_tool(self):
        self.run_with([msg("tool_use", call("add_reminder", {"text": "чайник", "in_minutes": 5})),
                       msg("end_turn", text("Напомню."))], "напомни про чайник минут через пять")
        self.assertEqual(self.rem.pending()[0]["text"], "чайник")

    def test_no_internet(self):
        import anthropic, httpx2
        def boom(**kw):
            raise anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com"))
        self.b.client = NS(beta=NS(messages=NS(create=boom)))
        self.b.ask("какая погода")
        self.assertEqual(self.shown[-1][0], "error")
        self.assertIn("интернет", self.shown[-1][1])


class Recipients(unittest.TestCase):
    def setUp(self):
        self.asked, self.sent, self.ok = [], [], True
        rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        self.b = brain.Brain(lambda s, t: None, lambda q: (self.asked.append(q), self.ok)[1], rem)
        self.b.telegram = NS(resolve=lambda c: ("ENTITY", "Максим Петров"),
                             send_to=lambda e, t, x: (self.sent.append((e, t, x)), "ок")[1])

    def test_telegram_shows_and_uses_resolved_chat(self):
        self.b.run_tool("telegram_send", {"chat": "максим", "text": "привет"})
        self.assertIn("«Максим Петров»", self.asked[0])
        self.assertEqual(self.sent, [("ENTITY", "Максим Петров", "привет")])

    def test_declined_or_dry_run_sends_nothing(self):
        self.ok = False
        self.b.run_tool("telegram_send", {"chat": "максим", "text": "привет"})
        self.ok, self.b.dry_run = True, True
        self.b.run_tool("telegram_send", {"chat": "максим", "text": "привет"})
        self.assertEqual(self.sent, [])

    def test_session_shows_resolved_name(self):
        with patch("claude_sessions.find", return_value=NS(name="APP DEV-4")), \
             patch("claude_sessions.send", return_value="ок") as send:
            self.b.run_tool("send_to_claude_session", {"name": "дев 4", "text": "x"})
        self.assertIn("«APP DEV-4»", self.asked[0])
        send.assert_called_once()

    def test_same_named_chats_are_ambiguous(self):
        from telegram_user import TelegramUser
        u = TelegramUser.__new__(TelegramUser)
        u._dialogs, u._run = (lambda: None), (lambda c: [NS(name="Максим", entity=1), NS(name="Максим", entity=2)])
        with self.assertRaises(brain.actions.ActionError):
            u._resolve("максим")

    def test_dry_run_does_not_change_page(self):
        calls = []
        self.b.dry_run = True
        self.b.browser = NS(call=lambda cmd, **k: calls.append(cmd))
        self.b.run_tool("browser_type", {"element": 1, "text": "x"})
        self.b.run_tool("browser_select", {"element": 1, "option": "x"})
        self.assertEqual(calls, [])


class ConfirmViaVoice(unittest.TestCase):
    def test_request_confirmation_yes(self):
        rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        a = Assistant(lambda s, t: None, rem)
        out = []
        t = threading.Thread(target=lambda: out.append(a.request_confirmation("Выключить?")))
        t.start()
        for _ in range(100):
            if a.ask:
                break
            threading.Event().wait(0.01)
        a.command("да, выполняй")
        t.join(2)
        self.assertEqual(out, [True])

    def test_unknown_phrase_goes_to_brain(self):
        rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        a = Assistant(lambda s, t: None, rem)
        a.brain = NS(ask_async=lambda text, offline=None: self.sent.append(text))
        self.sent = []
        a.command("какая завтра погода")
        self.assertEqual(self.sent, ["какая завтра погода"])


if __name__ == "__main__":
    unittest.main()
