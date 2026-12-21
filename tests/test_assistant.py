import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from assistant import Assistant
from reminders import Reminders


class Flow(unittest.TestCase):
    def setUp(self):
        self.now, self.shown, self.fired = 100.0, [], []
        tmp = Path(tempfile.mkdtemp()) / "r.json"
        self.rem = Reminders(tmp, self.fired.append, clock=lambda: self.now)
        self.a = Assistant(lambda s, t: self.shown.append((s, t)), self.rem, clock=lambda: self.now)

    def test_chrome_immediately(self):
        with patch("actions.open_app", return_value="Открываю Chrome") as m:
            self.a.command("открой хром")
        m.assert_called_once_with(app="chrome")
        self.assertEqual(self.shown[-1], ("done", "Открываю Chrome"))

    def test_shutdown_waits_then_runs_once(self):
        with patch("actions.shutdown", return_value="Выключаю") as m:
            self.a.command("выключи ноутбук")
            self.assertEqual(self.shown[-1][0], "pending")
            self.now += 5; self.a.tick(); m.assert_not_called()
            self.now += 1; self.a.tick(); self.a.tick()
        m.assert_called_once_with()

    def test_cancel(self):
        with patch("actions.restart") as m:
            self.a.command("перезагрузи компьютер")
            self.a.cancel_words("отмена")
            self.now += 60; self.a.tick()
        m.assert_not_called()

    def test_wake_then_timeout_hides(self):
        self.a.wake()
        self.assertTrue(self.a.listening)
        self.now += 9; self.a.tick()
        self.assertEqual(self.shown[-1], ("hide", ""))

    def test_action_error_is_shown(self):
        with patch("actions.SYNAPSE_EXE", Path("Z:/nope.exe")):
            self.a.command("выключи подсветку")
        self.assertEqual(self.shown[-1][0], "error")

    def test_reminder_fires_and_persists(self):
        self.a.command("напомни через 10 минут выпить воды")
        self.assertEqual(Reminders(self.rem.path, None).pending()[0]["text"], "выпить воды")
        self.now += 599; self.rem.tick(); self.assertEqual(self.fired, [])
        self.now += 2; self.rem.tick(); self.rem.tick()
        self.assertEqual([i["text"] for i in self.fired], ["выпить воды"])
        self.assertEqual(self.rem.pending(), [])


if __name__ == "__main__":
    unittest.main()


class Sessions(unittest.TestCase):
    def setUp(self):
        import claude_sessions as cs
        self.cs = cs
        self.now, self.shown = 100.0, []
        self.sessions = [cs.Session(1, "a", "Synapse", r"C:\work\synapse", "idle"),
                         cs.Session(2, "b", "APP DEV-4", r"C:\work\dev-4", "busy"),
                         cs.Session(3, "c", "APP DEV-5", r"C:\work\dev-5", "idle")]
        rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        self.a = Assistant(lambda s, t: self.shown.append((s, t)), rem, clock=lambda: self.now)

    def test_send_needs_yes(self):
        with patch("claude_sessions.list_sessions", return_value=self.sessions), \
             patch("claude_sessions.send", return_value="Отправил") as send:
            self.a.command("напиши в сессию синапс проверь сборку")
            self.assertEqual(self.shown[-1][0], "pending")
            send.assert_not_called()
            self.a.cancel_words("да", allow_yes=False)   # «да» от Vosk не считается
            send.assert_not_called()
            self.a.command("да")
        send.assert_called_once_with(self.sessions[0], "проверь сборку")

    def test_send_declined_or_timeout(self):
        with patch("claude_sessions.list_sessions", return_value=self.sessions), \
             patch("claude_sessions.send") as send:
            self.a.command("скажи сессии app дев 5 продолжай")
            self.a.command("нет")
            self.a.command("передай сессии app дев 4 запусти тесты")
            self.now += 21; self.a.tick()
            self.a.command("да")
        send.assert_not_called()

    def test_parse_session_intents(self):
        from intents import parse
        self.assertEqual(parse("какие сессии").action, "sessions_list")
        self.assertEqual(parse("что ответила сессия синапс").args, {"words": "синапс"})
        self.assertEqual(parse("что ответила сессия синапс").action, "session_reply")
        self.assertEqual(parse("открой сессию app дев 4").action, "session_focus")
        self.assertEqual(parse("открой хром").action, "open_app")


class CompoundRouting(unittest.TestCase):
    def test_compound_goes_to_brain_with_offline_fallback(self):
        from types import SimpleNamespace as NS
        rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        a = Assistant(lambda s, t: None, rem)
        calls = []
        a.brain = NS(ask_async=lambda text, offline=None: calls.append((text, offline)))
        with patch("actions.open_url", return_value="ok") as op, patch("actions.open_app", return_value="ok"):
            a.command("открой хром и включи ютуб")
            op.assert_not_called()
            self.assertEqual(calls[0][0], "открой хром и включи ютуб")
            calls[0][1]()          # нет интернета → офлайн-часть: ютуб в Chrome
            op.assert_called_once_with(url="https://www.youtube.com")
            a.command("открой хром")   # простая фраза — сразу офлайн
            self.assertEqual(len(calls), 1)
