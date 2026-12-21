"""Связь с Chrome через расширение Jarvis Bridge (browser_extension/).
Джарвис держит WebSocket-сервер только на 127.0.0.1; расширение подключается с секретным токеном."""
import asyncio
import json
import logging
import re
import secrets
import threading
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from websockets.asyncio.server import serve

from actions import ActionError
from telegram_user import match_score

log = logging.getLogger("jarvis")
ROOT = Path(__file__).resolve().parent
PORT = 47615
STATE = ROOT / "data" / "browser.json"
EXT_CONFIG = ROOT / "browser_extension" / "config.js"
# Клики по таким элементам меняют данные — только после «да»
RISKY = re.compile(r"удал|отправ|оплат|купи|заказ(?:ать|ыв)|оформ|сохран|подтверд|опубликов|публик|подпис|перевест|"
                   r"списат|уволит|отмен(?:ить|а заказ)|delete|remove|send|submit|pay|buy|checkout|order|save|confirm|"
                   r"publish|post\b|sign|transfer|apply", re.I)


def _token() -> str:
    state = json.loads(STATE.read_text("utf-8")) if STATE.exists() else {}
    if not state.get("token"):
        state["token"] = secrets.token_urlsafe(24)
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state), "utf-8")
    config = f'const JARVIS = {{ port: {PORT}, token: "{state["token"]}" }};\n'
    if not EXT_CONFIG.exists() or EXT_CONFIG.read_text("utf-8") != config:
        EXT_CONFIG.write_text(config, "utf-8")
    return state["token"]


class Browser:
    def __init__(self):
        self.token = _token()
        self.loop = asyncio.new_event_loop()
        self.conn = None
        self.waiting: dict[str, asyncio.Future] = {}
        threading.Thread(target=self._serve, daemon=True).start()

    @property
    def connected(self) -> bool:
        return self.conn is not None

    def _serve(self) -> None:
        asyncio.set_event_loop(self.loop)

        async def main():
            async with serve(self._handler, "127.0.0.1", PORT, max_size=20 * 2**20):
                await asyncio.Future()
        try:
            self.loop.run_until_complete(main())
        except OSError as e:
            log.error("Браузер: порт %s занят (%r)", PORT, e)

    async def _handler(self, conn) -> None:
        query = parse_qs(urlparse(conn.request.path).query)
        origin = conn.request.headers.get("Origin", "")
        if query.get("token", [""])[0] != self.token or not origin.startswith("chrome-extension://"):
            log.warning("Браузер: отклонено подключение (origin %r, токен %s)", origin,
                        "верный" if query.get("token", [""])[0] == self.token else "неверный")
            await conn.close(4001, "forbidden")
            return
        log.info("Браузер: расширение Chrome подключено")
        self.conn = conn
        try:
            async for raw in conn:
                msg = json.loads(raw)
                fut = self.waiting.pop(msg.get("id"), None)
                if fut and not fut.done():
                    fut.set_result(msg)
        finally:
            if self.conn is conn:
                self.conn = None
                log.info("Браузер: расширение отключилось")

    async def _call(self, cmd: str, args: dict):
        if not self.conn:
            raise ActionError("Chrome не подключён: включите расширение Jarvis Bridge")
        mid = uuid.uuid4().hex
        fut = self.loop.create_future()
        self.waiting[mid] = fut
        await self.conn.send(json.dumps({"id": mid, "cmd": cmd, "args": args}))
        return await fut

    def call(self, cmd: str, timeout: float = 30, **args):
        try:
            msg = asyncio.run_coroutine_threadsafe(self._call(cmd, args), self.loop).result(timeout)
        except TimeoutError as e:
            raise ActionError("Chrome не ответил") from e
        if msg.get("error"):
            raise ActionError(msg["error"])
        return msg.get("result")

    # --- Удобные действия ---
    def tabs(self) -> list[dict]:
        return [t for t in self.call("tabs") if not (t.get("url") or "").startswith("chrome-extension://")]

    def find_tab(self, words: str) -> dict:
        tabs = self.tabs()
        def score(t):
            host = urlparse(t.get("url") or "").hostname or ""
            return max(match_score(words, t.get("title") or ""), match_score(words, host.removeprefix("www.")))
        scored = sorted(((score(t), t) for t in tabs), key=lambda x: -x[0])
        if not scored or scored[0][0] < 0.6:
            raise ActionError(f"Не нашёл вкладку «{words}»")
        return scored[0][1]

    def switch(self, words: str) -> str:
        tab = self.find_tab(words)
        self.call("activate", tabId=tab["id"])
        return f"Вкладка «{tab['title']}»"

    def snapshot(self, tab_id: int | None = None) -> str:
        s = self.call("snapshot", tabId=tab_id) if tab_id else self.call("snapshot")
        parts = [f"Вкладка {s['tabId']}: «{s['title']}» {s['url']}"]
        if s.get("headings"):
            parts.append("Заголовки: " + " | ".join(s["headings"]))
        parts.append("Текст (начало): " + s.get("text", ""))
        parts.append("Элементы (номер нужен для browser_click/browser_type/browser_select):")
        parts.extend(s.get("elements", []))
        return "\n".join(parts)

    def describe(self, element: int, tab_id: int | None = None) -> dict:
        return self.call("describe", id=element, **({"tabId": tab_id} if tab_id else {}))

    @staticmethod
    def is_risky(info: dict) -> bool:
        if info.get("type") == "submit" or (info.get("tag") == "button" and info.get("inForm") and info.get("type") != "button"):
            return True
        return bool(RISKY.search(info.get("label", "")))
