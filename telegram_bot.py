"""Telegram-бот Джарвиса: задачи от владельца, ответы, подтверждения кнопками, уведомления.
Работает через Bot API (long polling), без сторонних библиотек."""
import json
import logging
import random
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

log = logging.getLogger("jarvis")
API = "https://api.telegram.org/bot{token}/{method}"


class TelegramBot:
    def __init__(self, token: str, state_path: Path, on_task: Callable[[str], None],
                 show: Callable[[str, str], None]):
        self.token, self.state_path, self.on_task, self.show = token, state_path, on_task, show
        self.state = json.loads(state_path.read_text("utf-8")) if state_path.exists() else {}
        self.pair_code = None if self.owner else f"{random.randint(0, 999999):06d}"
        self.pending: dict[str, tuple[threading.Event, list]] = {}
        self.offset = 0

    # Состояние: владелец и режим «я ушёл»
    @property
    def owner(self) -> int | None:
        return self.state.get("owner_chat_id")

    @property
    def away(self) -> bool:
        return bool(self.state.get("away"))

    def set_away(self, away: bool) -> None:
        self.state["away"] = away
        self._save()

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False), "utf-8")
        tmp.replace(self.state_path)

    # HTTP
    def call(self, method: str, http_timeout: float = 30, **params):
        req = urllib.request.Request(API.format(token=self.token, method=method),
                                     data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=http_timeout) as resp:
            data = json.loads(resp.read())
        if not data.get("ok"):
            raise RuntimeError(data.get("description", "Telegram error"))
        return data["result"]

    def send(self, text: str, buttons: list | None = None) -> int | None:
        """Сообщение владельцу. Ошибки сети не роняют Джарвиса."""
        if not self.owner:
            return None
        params = {"chat_id": self.owner, "text": text[:4000]}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [buttons]}
        try:
            return self.call("sendMessage", **params)["message_id"]
        except Exception as e:
            log.warning("Telegram: не отправилось (%r)", e)
            return None

    def typing(self) -> None:
        try:
            if self.owner:
                self.call("sendChatAction", chat_id=self.owner, action="typing")
        except Exception:
            pass

    def ask_confirm(self, question: str, timeout: float = 120) -> bool:
        key = uuid.uuid4().hex[:10]
        done, result = threading.Event(), []
        self.pending[key] = (done, result)
        message_id = self.send(question, [{"text": "Да", "callback_data": f"yes:{key}"},
                                          {"text": "Нет", "callback_data": f"no:{key}"}])
        if message_id is None:
            self.pending.pop(key, None)
            return False
        done.wait(timeout)
        self.pending.pop(key, None)
        ok = bool(result and result[0])
        verdict = "✅ Да" if ok else ("❌ Нет" if result else "⌛ Нет ответа — не выполняю")
        try:
            self.call("editMessageText", chat_id=self.owner, message_id=message_id, text=f"{question}\n{verdict}")
        except Exception:
            pass
        return ok

    # Приём
    def run_forever(self) -> None:
        if self.pair_code:
            log.info("Telegram: отправьте боту код %s, чтобы привязать его к себе", self.pair_code)
            # чуть позже, чтобы «Джарвис готов» не перекрыл код
            threading.Timer(8, lambda: self.pair_code and self.show(
                "pending", f"Telegram: отправьте боту код {self.pair_code}")).start()
        delay = 1
        while True:
            try:
                updates = self.call("getUpdates", http_timeout=60, timeout=50, offset=self.offset,
                                    allowed_updates=["message", "callback_query"])
                delay = 1
            except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as e:
                log.warning("Telegram недоступен (%r), повтор через %s с", e, delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            for update in updates:
                self.offset = update["update_id"] + 1
                try:
                    self._handle(update)
                except Exception:
                    log.exception("Telegram: ошибка обработки")

    def _handle(self, update: dict) -> None:
        if cb := update.get("callback_query"):
            if cb["from"]["id"] != self.owner:
                return
            answer, _, key = cb.get("data", "").partition(":")
            if key in self.pending:
                done, result = self.pending[key]
                result.append(answer == "yes")
                done.set()
            try:
                self.call("answerCallbackQuery", callback_query_id=cb["id"])
            except Exception:
                pass
            return
        msg = update.get("message") or {}
        chat, text = msg.get("chat", {}), (msg.get("text") or "").strip()
        if chat.get("type") != "private" or not text:
            return
        if not self.owner:
            if self.pair_code and text == self.pair_code:
                self.state["owner_chat_id"] = chat["id"]
                self._save()
                self.pair_code = None
                log.info("Telegram: бот привязан к владельцу")
                self.show("done", "Telegram-бот привязан")
                self.send("Готово, теперь я слушаюсь только вас. Пишите задачи сюда.\n"
                          "/away — я ушёл (уведомления сюда), /back — я вернулся.")
            else:
                self.show("pending", f"Telegram: отправьте боту код {self.pair_code}")
            return
        if chat["id"] != self.owner:
            return  # чужим не отвечаем вообще
        if text in ("/start", "/help"):
            self.send("Я Джарвис. Пишите, что сделать на ноутбуке.\n/away — я ушёл, /back — я вернулся, "
                      f"/status — состояние. Сейчас режим: {'ушёл' if self.away else 'дома'}.")
        elif text == "/away":
            self.set_away(True)
            self.send("Понял, вы ушли. Напоминания и важное буду присылать сюда.")
        elif text == "/back":
            self.set_away(False)
            self.send("С возвращением. Уведомления снова на экране.")
        else:
            self.on_task("сколько ноутбук в каком состоянии, коротко" if text == "/status" else text)
