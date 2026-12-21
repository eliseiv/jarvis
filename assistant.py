"""Логика диалога: вызов → команда → (подтверждение) → действие. Без звука и окон."""
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

import actions
import claude_sessions
from intents import CANCEL, YES, Intent, is_compound, parse
from reminders import Reminders, describe_delay

log = logging.getLogger("jarvis")

@dataclass
class Ask:
    question: str
    on_yes: Callable[[], None]
    on_no: Callable[[bool], None]   # аргумент: True — истекло время, False — сказали «нет»
    deadline: float


READ_ONLY = {"laptop_status"}  # выполняются и в тестовом режиме: ничего не меняют
PENDING_TEXT = {"shutdown": "Выключение", "restart": "Перезагрузка",
                "hibernate": "Гибернация", "sleep": "Сон"}


class Assistant:
    """Сообщает о состоянии через show(state, text).
    state: listen, think, pending, done, error, reminder, hide."""

    LISTEN_SECONDS = 8   # сколько ждать команду после «Джарвис»
    REPLY_SECONDS = 15   # сколько ждать ответа на вопрос Джарвиса (плюс время прочитать)
    ASK_SECONDS = 20     # сколько ждать «да» на вопрос
    CANCEL_SECONDS = 6   # сколько ждать «отмена» перед выключением и т. п.

    def __init__(self, show: Callable[[str, str], None], reminders: Reminders,
                 dry_run=False, clock=time.monotonic):
        self.show, self.reminders, self.dry_run, self.clock = show, reminders, dry_run, clock
        self.listen_until = 0.0
        self.pending: Intent | None = None
        self.ask: Ask | None = None        # вопрос, на который ждём «да»
        self.brain = None                  # подключается в jarvis.py, если есть ключ API
        self.bot = None                    # Telegram-бот, если есть токен
        self.browser = None                # связь с Chrome (расширение)
        self.execute_at = 0.0
        self._shown_seconds = None

    @property
    def listening(self) -> bool:
        return self.clock() <= self.listen_until

    def wake(self) -> None:
        if self.pending:
            return
        was_listening = self.listening
        self.listen_until = self.clock() + self.LISTEN_SECONDS
        if not was_listening:
            self.show("listen", "Джарвис слушает")

    def keep_listening(self) -> None:
        """Человек говорит: не закрываем окно посреди фразы."""
        if self.ask:
            self.ask.deadline = max(self.ask.deadline, self.clock() + 3)
            self.listen_until = self.ask.deadline
        else:
            self.listen_until = max(self.listen_until, self.clock() + self.LISTEN_SECONDS)

    def stop_listening(self) -> None:
        self.listen_until = 0.0
        self.show("hide", "")

    def brain_show(self, state: str, text: str) -> None:
        """Ответы мозга. Если он задал вопрос, слушаем ответ без слова «Джарвис»."""
        if state != "answer":
            self.show(state, text)
        elif not text.strip(" .…"):
            self.show("hide", "")            # фраза была не нам
        elif "?" in re.sub(r"«[^»]*»|\"[^\"]*\"", "", text):   # вопрос внутри цитаты не в счёт
            self.listen_until = self.clock() + self.REPLY_SECONDS + len(text) * 0.05
            self.show("question", text)
        else:
            self.show("answer", text)

    def resume(self, until: float) -> None:
        """Записался шум: дослушиваем остаток прежнего окна, не продлевая его."""
        if self.clock() < until:
            self.listen_until = until        # на экране остаётся то, что было (например, вопрос)
        else:
            self.listen_until = 0.0
            self.show("hide", "")

    def thinking(self) -> None:
        # Окно «слушаю без слова Джарвис» закрываем: иначе шум во время распознавания
        # записывается как новая команда. Если ждём «да/нет», окно остаётся.
        if not self.ask:
            self.listen_until = 0.0
        self.show("think", "Распознаю…")

    def stt_prompt(self) -> str:
        """Подсказка для Whisper под текущую ситуацию."""
        if self.ask:
            return "Да. Нет. Да, выполняй. Да, отправляй. Нет, не надо."
        from stt import PROMPT
        try:
            names = ", ".join(s.name for s in claude_sessions.list_sessions())
        except Exception:
            names = ""
        return PROMPT + (f" Сессии Claude Code: {names}." if names else "")

    def answer(self, text: str, allow_yes: bool = True) -> bool:
        """Ответ «да»/«нет» на вопрос. True, если фраза была ответом."""
        if not self.ask:
            return False
        if allow_yes and YES.search(text.strip().lower()):
            ask, self.ask = self.ask, None
            self.listen_until = 0.0
            ask.on_yes()
            return True
        if CANCEL.search(text.lower()):
            ask, self.ask = self.ask, None
            self.listen_until = 0.0
            ask.on_no(False)
            return True
        return False

    def _start_ask(self, question: str, on_yes, on_no) -> None:
        self.ask = Ask(question, on_yes, on_no, self.clock() + self.ASK_SECONDS)
        self.listen_until = self.ask.deadline
        self.show("pending", f"{question} Скажите «да, выполняй» или «нет»")

    def request_confirmation(self, question: str) -> bool:
        """Для мозга: блокирует его поток, пока пользователь не ответит (или не истечёт время)."""
        done, result = threading.Event(), []

        def yes():
            result.append(True)
            done.set()

        def no(timeout: bool):
            result.append(False)
            self.show("done", "Не дождался ответа, ничего не делаю" if timeout else "Хорошо, не делаю")
            done.set()

        self._start_ask(question, yes, no)
        done.wait(self.ASK_SECONDS + 5)
        return bool(result and result[0])

    def cancel_words(self, text: str, allow_yes: bool = True) -> bool:
        if self.answer(text, allow_yes):
            return True
        if self.pending and CANCEL.search(text):
            self.pending = None
            self.show("done", "Отменено")
            return True
        return False

    def command(self, text: str, follow_up: bool = False) -> None:
        """follow_up: ответ на вопрос Джарвиса, имя не названо."""
        self.listen_until = 0.0
        log.info("Команда: %s", text)
        if self.cancel_words(text):
            return
        intent = parse(text)
        if self.ask and intent is None:
            self.show("pending", "Скажите «да» или «нет»")
            return
        if follow_up and self.brain is not None:
            # Нужен контекст разговора, а случайную чужую фразу Claude пропустит
            self.brain.ask_async(f"[без имени] {text}")
        elif self.brain is not None and (intent is None or (is_compound(text) and intent.action != "add_reminder")):
            # без интернета выполним хотя бы то, что понял офлайн-разбор
            offline = (lambda: self._offline(intent)) if intent else None
            self.brain.ask_async(text, offline=offline)
        elif intent is None:
            self.show("error", f"Пока не умею: «{text.strip()[:60]}»")
        elif intent.action == "session_send":
            self._prepare_send(intent.args["words"])
        elif intent.action == "unknown":
            self.show("error", intent.args.get("hint", "Не понял"))
        elif intent.confirm:
            self.pending, self._shown_seconds = intent, None
            self.execute_at = self.clock() + self.CANCEL_SECONDS
            self.tick()
        else:
            self.execute(intent)

    def _browser_tab(self, intent: Intent) -> None:
        """Вкладка Chrome по названию; если такой нет — возможно, это раздел внутри сайта: спросим Claude."""
        if self.browser is None or not self.browser.connected:
            raise actions.ActionError("Chrome не подключён: включите расширение Jarvis Bridge")
        try:
            self.show("done", self.browser.switch(intent.args["words"]))
        except actions.ActionError:
            if self.brain is None:
                raise
            self.brain.ask_async(f"открой вкладку {intent.args['words']}")

    def _offline(self, intent: Intent) -> None:
        if intent.confirm:
            self.pending, self._shown_seconds = intent, None
            self.execute_at = self.clock() + self.CANCEL_SECONDS
        else:
            self.execute(intent)

    def tick(self) -> None:
        now = self.clock()
        if self.pending:
            left = self.execute_at - now
            if left <= 0:
                intent, self.pending = self.pending, None
                self.execute(intent)
            elif (seconds := int(left + 0.999)) != self._shown_seconds:
                self._shown_seconds = seconds
                name = PENDING_TEXT.get(self.pending.action, self.pending.action)
                self.show("pending", f"{name} через {seconds} с · скажите «отмена»")
        elif self.ask and now > self.ask.deadline:
            ask, self.ask = self.ask, None
            self.listen_until = 0.0
            ask.on_no(True)
        elif self.listen_until and now > self.listen_until:
            self.listen_until = 0.0
            self.show("hide", "")

    def _prepare_send(self, words: str) -> None:
        try:
            session, text = claude_sessions.resolve(words, claude_sessions.list_sessions())
        except actions.ActionError as e:
            self.show("error", str(e))
            return
        if not text:
            if self.brain is not None:       # уточнит и дождётся ответа
                self.brain.ask_async(f"напиши в сессию «{session.name}» (текст я ещё не сказал)")
            else:
                self.show("error", f"Что написать в «{session.name}»?")
            return
        if self.dry_run:
            run = lambda: f"Тест: в «{session.name}» ушло бы «{text}»"
        else:
            run = lambda: claude_sessions.send(session, text)
        self._start_ask(f"Отправить в «{session.name}»: «{text}»?", lambda: self._safely(run),
                        lambda timeout: self.show("done", "Не дождался ответа, ничего не делаю" if timeout
                                                  else "Не отправляю"))

    def _safely(self, run) -> None:
        try:
            self.show("done", run())
        except actions.ActionError as e:
            self.show("error", str(e))
        except Exception:
            log.exception("Ошибка действия")
            self.show("error", "Не получилось, подробности в jarvis.log")

    def execute(self, intent: Intent) -> None:
        try:
            if intent.action == "add_reminder":
                item = self.reminders.add(intent.args["delay"], intent.args["text"])
                self.show("done", f"Напомню через {describe_delay(intent.args['delay'])}: {item['text']}")
            elif intent.action == "list_reminders":
                items = self.reminders.pending()
                text = "; ".join(f"{describe_delay(i['due'] - time.time())} — {i['text']}" for i in items[:3])
                self.show("done", text or "Напоминаний нет")
            elif intent.action == "browser_tab":
                self._browser_tab(intent)
            elif intent.action == "away":
                if not self.bot or not self.bot.owner:
                    self.show("error", "Telegram-бот ещё не привязан")
                else:
                    self.bot.set_away(intent.args["on"])
                    if intent.args["on"]:
                        self.bot.send("Вы ушли — напоминания и важное буду присылать сюда. /back — когда вернётесь.")
                        self.show("done", "Хорошо, пишу в Telegram")
                    else:
                        self.bot.send("С возвращением, уведомления снова на экране.")
                        self.show("done", "С возвращением")
            elif intent.action == "sessions_list":
                self.show("done", claude_sessions.describe(claude_sessions.list_sessions()))
            elif intent.action == "session_reply":
                session = claude_sessions.find(intent.args["words"])
                reply = claude_sessions.last_reply(session)
                self.show("done", f"{session.name}: {reply}" if reply else f"{session.name}: ответов пока нет")
            elif intent.action == "session_focus":
                session = claude_sessions.find(intent.args["words"])
                self.show("done", f"Тест: открыл бы «{session.name}»" if self.dry_run else claude_sessions.focus(session))
            elif intent.action == "clear_reminders":
                self.show("done", f"Удалено напоминаний: {self.reminders.clear()}")
            elif self.dry_run and intent.action not in READ_ONLY:
                self.show("done", f"Тест: {intent.action} {intent.args or ''}".strip())
            else:
                self.show("done", getattr(actions, intent.action)(**intent.args))
        except actions.ActionError as e:
            self.show("error", str(e))
        except Exception:
            log.exception("Ошибка действия %s", intent)
            self.show("error", "Не получилось, подробности в jarvis.log")
