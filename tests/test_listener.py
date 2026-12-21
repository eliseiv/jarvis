import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from assistant import Assistant
from listener import Capture, Listener, command_text, is_addressed, only_mentioned
from reminders import Reminders


class Name(unittest.TestCase):
    def test_addressed(self):
        for t in ("Джарвис, открой хром", "Жарвис.", "Джервис, привет", "Ну вот. Jarvis?", "Javis"):
            self.assertTrue(is_addressed(t), t)
        for t in ("Привет, привет.", "Сервис работает", "Дарвин был прав", "Я доделал Джарвиса", "Скажи Джарвису", "Доделал жервиса", "Чарльз Дарвин", ""):
            self.assertFalse(is_addressed(t), t)

    def test_command_text(self):
        self.assertEqual(command_text("Ну ладно. Джарвис, открой Chrome."), "открой chrome")
        self.assertEqual(command_text("Джарвис."), "")
        self.assertEqual(command_text("Горбис.", named=True), "")
        self.assertEqual(command_text("Рарвис, открой хром", named=True), "открой хром")
        self.assertEqual(command_text("Открой хром", named=True), "открой хром")

    def test_mentioned(self):
        self.assertTrue(only_mentioned("Я доделал Джарвиса, он классный"))
        self.assertFalse(only_mentioned("Джарвис, расскажи про Джарвиса"))
        self.assertFalse(only_mentioned("Открой хром"))


class Phrases(unittest.TestCase):
    def setUp(self):
        self.now, self.shown, self.commands, self.heard = 100.0, [], [], ""
        rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        self.a = Assistant(lambda s, t: self.shown.append(s), rem, clock=lambda: self.now)
        self.a.command = lambda text, follow_up=False: self.commands.append((text, follow_up))
        self.l = Listener.__new__(Listener)
        self.l.assistant, self.l.name_score = self.a, None
        self.l.transcribe = lambda audio, prompt: self.heard

    def phrase(self, text, needs_name, until=0.0, cap=None, speech=0):
        self.heard = text
        cap = cap or Capture([], needs_name, until)
        self.l._process("phrase", cap, np.zeros(1, np.float32), "", speech)
        return cap

    def test_without_name_nothing_happens(self):
        cap = self.phrase("Выключи ноутбук.", True)
        self.assertEqual((self.shown, self.commands, cap.closed), ([], [], True))

    def test_mention_is_dropped_on_full_phrase(self):
        cap = Capture([], True)
        cap.verified = True
        self.phrase("Я доделал Джарвиса.", True, cap=cap)
        self.assertEqual((self.commands, self.shown[-1]), ([], "hide"))

    def test_name_then_pause_then_command_in_one_capture(self):
        cap = self.phrase("Джарвис.", True)
        self.assertFalse(cap.closed)               # запись продолжается
        self.phrase("Джарвис. Открой хром.", True, cap=cap)
        self.assertEqual((self.commands, cap.closed), ([("открой хром", False)], True))

    def test_waits_if_user_keeps_talking(self):
        cap = Capture([], True)
        cap.speech_frames = 40                     # пока распознавали 20 кадров, речь продолжилась
        self.phrase("Джарвис, поставь", True, cap=cap, speech=20)
        self.assertEqual((self.commands, cap.closed), ([], False))

    def test_reply_needs_no_name(self):
        self.phrase("На втором мониторе.", False)
        self.assertEqual(self.commands, [("на втором мониторе", True)])

    def test_noise_does_not_extend_window(self):
        self.phrase("", False, until=103.0)
        self.assertEqual(self.a.listen_until, 103.0)
        self.now = 104.0
        self.phrase("", False, until=103.0)
        self.assertEqual((self.a.listen_until, self.shown[-1]), (0.0, "hide"))

    def test_stranger_speech_during_question_is_not_a_command(self):
        answers = []
        self.a._start_ask("Выключить?", lambda: answers.append(True), lambda t: answers.append(False))
        self.phrase("Открой хром.", False)
        self.assertEqual((self.commands, answers), ([], []))
        self.phrase("Да, выполняй.", False)
        self.assertEqual(answers, [True])


class Dialogue(unittest.TestCase):
    def setUp(self):
        self.now, self.shown, self.sent = 100.0, [], []
        rem = Reminders(Path(tempfile.mkdtemp()) / "r.json", None)
        self.a = Assistant(lambda s, t: self.shown.append(s), rem, clock=lambda: self.now)
        self.a.brain = SimpleNamespace(ask_async=lambda text, offline=None: self.sent.append(text))

    def test_question_keeps_listening_answer_does_not(self):
        self.a.brain_show("answer", "Готово, яркость 0%.")
        self.assertFalse(self.a.listening)
        self.a.brain_show("answer", "Нашёл двоих. Кому написать?")
        self.assertTrue(self.a.listening)
        self.assertEqual(self.shown[-1], "question")
        self.now += 60
        self.a.tick()
        self.assertEqual((self.a.listening, self.shown[-1]), (False, "hide"))

    def test_question_anywhere_but_not_in_quotes(self):
        self.a.brain_show("answer", "Отправил Максиму: «Как дела?»")
        self.assertFalse(self.a.listening)
        self.a.brain_show("answer", "Когда напомнить? Скажите время.")
        self.assertTrue(self.a.listening)

    def test_follow_up_goes_to_brain_with_mark(self):
        self.a.command("выключи ноутбук", follow_up=True)
        self.assertEqual((self.sent, self.a.pending), (["[без имени] выключи ноутбук"], None))

    def test_not_for_us(self):
        self.a.brain_show("answer", "…")
        self.assertEqual(self.shown, ["hide"])


if __name__ == "__main__":
    unittest.main()
