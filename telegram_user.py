"""Ваш аккаунт Telegram (Telethon): непрочитанные, чтение чатов, отправка от вашего имени.
Сессия хранится локально в data/telegram_user.session — это полный доступ к аккаунту, файл никому не отдавать."""
import asyncio
import datetime as dt
import difflib
import logging
import re
import threading
from pathlib import Path

from actions import ActionError

log = logging.getLogger("jarvis")
SESSION = Path(__file__).resolve().parent / "data" / "telegram_user"

_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p",
                      "r", "s", "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", "".join(_TRANSLIT.get(c, c) for c in text.lower()))


def match_score(spoken: str, title: str) -> float:
    s, t = _squash(spoken), _squash(title)
    if not s or not t:
        return 0.0
    best = difflib.SequenceMatcher(None, s, t).ratio()
    for word in re.split(r"\s+", title):  # «Максим» в «Максим Петров»
        w = _squash(word)
        if w:
            best = max(best, difflib.SequenceMatcher(None, s, w).ratio() - 0.05)
    if len(s) >= 3 and t.startswith(s):
        best = max(best, 0.8)
    return best


class TelegramUser:
    def __init__(self, api_id: int, api_hash: str):
        from telethon import TelegramClient
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client = TelegramClient(str(SESSION), api_id, api_hash, loop=self.loop)
        self.authorized = False

    def connect(self) -> None:
        """Может бросить исключение, если нет сети; тогда вызвать ещё раз."""
        self.authorized = self._run(self._connect(), 60)
        if not self.authorized:
            log.warning("Telegram-аккаунт не авторизован: запустите telegram_login.bat")

    def disconnect(self) -> None:
        async def close():
            await self.client.disconnect()
        self._run(close(), 5)

    async def _connect(self) -> bool:
        await self.client.connect()
        return await self.client.is_user_authorized()

    def _run(self, coro, timeout: float = 30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def _check(self) -> None:
        if not self.authorized:
            raise ActionError("Вход в Telegram не выполнен: запустите telegram_login.bat")
        if not self.client.is_connected():   # после сна ноутбука Telethon мог сдаться
            try:
                self._run(self._connect(), 30)
            except Exception as e:
                raise ActionError("Нет связи с Telegram") from e

    async def _dialogs(self):
        return await self.client.get_dialogs(limit=300)

    @staticmethod
    def _muted(dialog) -> bool:
        until = getattr(dialog.dialog.notify_settings, "mute_until", None)
        return bool(until and until > dt.datetime.now(dt.timezone.utc))

    @staticmethod
    def _kind(dialog) -> str:
        return "канал" if dialog.is_channel and not dialog.is_group else "группа" if dialog.is_group else "личный"

    def unread(self) -> str:
        self._check()
        dialogs = [d for d in self._run(self._dialogs()) if d.unread_count]
        if not dialogs:
            return "Непрочитанных нет"
        important = [d for d in dialogs if not self._muted(d) and self._kind(d) != "канал"]
        lines = [f"Всего непрочитанных чатов: {len(dialogs)}; важных (личные и группы без звука=нет): "
                 f"{len(important)}, сообщений в них: {sum(d.unread_count for d in important)}."]
        for d in sorted(dialogs, key=lambda d: (self._muted(d), self._kind(d) == "канал", -d.unread_count))[:15]:
            lines.append(f"- {d.name} ({self._kind(d)}{', без звука' if self._muted(d) else ''}): {d.unread_count}")
        return "\n".join(lines)

    def _resolve(self, name: str):
        if re.fullmatch(r"\s*(?:избранное|saved messages|себе|мне)\s*", name.lower()):
            return "me", "Избранное"
        dialogs = self._run(self._dialogs())
        scored = sorted(((match_score(name, d.name or ""), d) for d in dialogs), key=lambda x: -x[0])
        if not scored or scored[0][0] < 0.6:
            raise ActionError(f"Не нашёл чат «{name}»")
        if len(scored) > 1 and scored[1][0] > scored[0][0] - 0.03:  # в том числе два чата с одним именем
            raise ActionError(f"Неоднозначно: «{scored[0][1].name}» или «{scored[1][1].name}»?")
        return scored[0][1].entity, scored[0][1].name

    def read(self, chat: str, limit: int = 10) -> str:
        """Последние сообщения чата (непрочитанные не отмечаются прочитанными)."""
        self._check()
        entity, title = self._resolve(chat)

        async def fetch():
            out = []
            async for m in self.client.iter_messages(entity, limit=max(1, min(limit, 30))):
                who = "Вы" if m.out else (getattr(await m.get_sender(), "first_name", None) or title)
                body = m.message or ("[медиа]" if m.media else "")
                out.append(f"{m.date.astimezone():%d.%m %H:%M} {who}: {body}")
            return out
        lines = self._run(fetch())
        return f"Чат «{title}», последние сообщения (старые сверху):\n" + "\n".join(reversed(lines))

    def resolve(self, chat: str):
        """(чат, точное название). Ищем один раз: что показали в вопросе, туда и отправим."""
        self._check()
        return self._resolve(chat)

    def send_to(self, entity, title: str, text: str) -> str:
        self._check()
        self._run(self.client.send_message(entity, text))
        return f"Отправлено в «{title}»"
