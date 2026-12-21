"""Напоминания: разбор времени из фразы и хранение на диске."""
import datetime as dt
import json
import re
import threading
import time
import uuid
from pathlib import Path

_WORDS = {"одну": 1, "одна": 1, "один": 1, "две": 2, "два": 2, "три": 3, "четыре": 4, "пять": 5,
          "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "пятнадцать": 15,
          "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50}
_UNITS = [(r"сек\w*", 1), (r"мин\w*", 60), (r"час\w*", 3600), (r"(?:день|дня|дней|сутки|суток)", 86400)]
_NUM = r"(\d+(?:[.,]\d+)?|" + "|".join(_WORDS) + r")"


def _amount(s: str) -> float:
    return float(s.replace(",", ".")) if s[0].isdigit() else _WORDS[s]


def parse_reminder(text: str, now: dt.datetime | None = None) -> tuple[float, str] | None:
    """«напомни через 10 минут выпить воды» → (600, «выпить воды»)."""
    now = now or dt.datetime.now()
    t = text
    delay = None
    span = None
    if m := re.search(r"через полчаса", t):
        delay, span = 1800, m.span()
    elif m := re.search(r"через полтора часа", t):
        delay, span = 5400, m.span()
    elif m := re.search(r"через (?:" + _NUM + r" )?(" + "|".join(u for u, _ in _UNITS) + r")", t):
        amount = _amount(m.group(1)) if m.group(1) else 1
        unit = next(sec for pat, sec in _UNITS if re.fullmatch(pat, m.group(2)))
        delay, span = amount * unit, m.span()
    elif m := re.search(r"(завтра )?в (\d{1,2})(?:[:. ](\d{2}))?(?: час\w*)?", t):
        hour, minute = int(m.group(2)), int(m.group(3) or 0)
        if hour < 24 and minute < 60:
            when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if m.group(1):
                when += dt.timedelta(days=1)
            elif when <= now:
                when += dt.timedelta(days=1)
            delay, span = (when - now).total_seconds(), m.span()
    if delay is None or delay <= 0:
        return None
    rest = (t[:span[0]] + " " + t[span[1]:])
    rest = re.sub(r"\b(?:напомни\w*|мне|пожалуйста|о том|про|что|чтобы)\b", " ", rest)
    rest = re.sub(r"\s+", " ", rest).strip(" ,.")
    return delay, rest or "напоминание"


class Reminders:
    def __init__(self, path: Path, notify, clock=time.time):
        self.path, self.notify, self.clock = path, notify, clock
        self.lock = threading.Lock()
        self.items: list[dict] = json.loads(path.read_text("utf-8")) if path.exists() else []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.path)

    def add(self, delay: float, text: str) -> dict:
        item = {"id": uuid.uuid4().hex[:8], "due": self.clock() + delay, "text": text}
        with self.lock:
            self.items.append(item)
            self._save()
        return item

    def pending(self) -> list[dict]:
        with self.lock:
            return sorted(self.items, key=lambda i: i["due"])

    def delete(self, item_id: str) -> bool:
        with self.lock:
            before = len(self.items)
            self.items = [i for i in self.items if i["id"] != item_id]
            self._save()
            return len(self.items) < before

    def clear(self) -> int:
        with self.lock:
            n, self.items = len(self.items), []
            self._save()
        return n

    def tick(self) -> None:
        """Срабатывают и просроченные (например, если ноутбук спал)."""
        now = self.clock()
        with self.lock:
            due = [i for i in self.items if i["due"] <= now]
            if not due:
                return
            self.items = [i for i in self.items if i["due"] > now]
            self._save()
        for item in due:
            self.notify(item)

    def run_forever(self) -> None:
        while True:
            self.tick()
            time.sleep(1)


def describe_delay(seconds: float) -> str:
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} с"
    if seconds < 3600:
        return f"{round(seconds / 60)} мин"
    when = dt.datetime.now() + dt.timedelta(seconds=seconds)
    return when.strftime("%H:%M") if seconds < 86400 else when.strftime("%d.%m %H:%M")
