"""Сессии Claude Code, запущенные в терминале: список, поиск по имени, ввод текста, последний ответ."""
import ctypes
import difflib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from actions import ActionError

CLAUDE_DIR = Path.home() / ".claude"
HELPER = Path(__file__).resolve().parent / "console_input.py"
STATUS_RU = {"busy": "работает", "idle": "ждёт", "shell": "в терминале", "waiting": "ждёт ответа"}

_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p",
                      "r", "s", "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))


@dataclass
class Session:
    pid: int
    session_id: str
    name: str
    cwd: str
    status: str

    @property
    def status_ru(self) -> str:
        return STATUS_RU.get(self.status, self.status)


def _alive(pid: int) -> bool:
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


def list_sessions() -> list[Session]:
    result = []
    for path in (CLAUDE_DIR / "sessions").glob("*.json"):  # *.key с токенами не читаем
        try:
            d = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if d.get("kind") != "interactive" or not _alive(d["pid"]):
            continue
        result.append(Session(d["pid"], d["sessionId"], d.get("name") or Path(d["cwd"]).name,
                              d["cwd"], d.get("status", "")))
    return sorted(result, key=lambda s: s.name.lower())


def _squash(text: str) -> str:
    text = "".join(_TRANSLIT.get(ch, ch) for ch in text.lower())
    return re.sub(r"[^a-z0-9]", "", text)


_NUMBERS = {"ноль": 0, "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
            "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10}


def _digits(text: str) -> str:
    return " ".join(str(_NUMBERS.get(w, w)) for w in text.lower().split())


def _skeleton(squashed: str) -> str:
    return re.sub(r"[aeiouy]", "", squashed)


def _score(spoken: str, session: Session) -> float:
    spoken = _digits(spoken)
    s = _squash(spoken)
    if not s:
        return 0.0
    if re.findall(r"\d+", spoken) != re.findall(r"\d+", session.name) and re.search(r"\d", spoken):
        return 0.0  # «APP DEV-4» и «APP DEV-5» различаются только цифрой
    best = 0.0
    for target in (session.name, Path(session.cwd).name):
        t = _squash(target)
        if not t:
            continue
        ratio = difflib.SequenceMatcher(None, s, t).ratio()
        if len(s) >= 4:  # сказали начало длинного имени: «настройка сервера» → «Настройка сервера и деплой…»
            prefix = difflib.SequenceMatcher(None, s, t[:len(s)]).ratio()
            if prefix >= 0.8:
                ratio = max(ratio, 0.7 + 0.3 * min(1.0, len(s) / len(t)) * prefix)
        if len(_skeleton(s)) >= 2 and _skeleton(s) == _skeleton(t):
            ratio = max(ratio, 0.75)  # «мейн» → main, «синапс» → synapse
        best = max(best, ratio)
    return best


def resolve(words: str, sessions: list[Session]) -> tuple[Session, str]:
    """«синапс проверь сборку» → (Synapse, «проверь сборку»). Имя — самый удачный префикс."""
    tokens = words.split()
    best = (0.0, 0, None)
    for k in range(1, min(6, len(tokens)) + 1):
        spoken = " ".join(tokens[:k])
        for s in sessions:
            score = _score(spoken, s)
            if score > best[0] + 0.02 or (abs(score - best[0]) <= 0.02 and k > best[1] and score >= 0.6):
                best = (score, k, s)
    if best[2] is None or best[0] < 0.6:
        raise ActionError("Не нашёл такую сессию")
    rest = " ".join(tokens[best[1]:])
    rest = re.sub(r"^(?:чтобы|пусть|текст|сообщение)\s+", "", rest.strip(" :,.-"))
    return best[2], rest


def find(words: str) -> Session:
    return resolve(words, list_sessions())[0]


def send(session: Session, text: str) -> str:
    if not _alive(session.pid):
        raise ActionError(f"Сессия «{session.name}» уже закрыта")
    r = subprocess.run([sys.executable, str(HELPER), str(session.pid), text],
                       capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
    if r.returncode != 0:
        raise ActionError(f"Не смог написать в «{session.name}»")
    return f"Отправил в «{session.name}»"


def transcript_path(session: Session) -> Path:
    return CLAUDE_DIR / "projects" / re.sub(r"[^A-Za-z0-9]", "-", session.cwd) / f"{session.session_id}.jsonl"


def last_reply(session: Session) -> str:
    """Последний текстовый ответ сессии. Формат журнала внутренний и может меняться."""
    path = transcript_path(session)
    if not path.exists():
        return ""
    for line in reversed(path.read_text("utf-8", errors="replace").splitlines()):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "assistant":
            continue
        content = entry.get("message", {}).get("content", [])
        text = content if isinstance(content, str) else " ".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
        if text.strip():
            return " ".join(text.split())
    return ""


def focus(session: Session) -> str:
    """Переключает Windows Terminal на вкладку сессии (заголовок вкладки = имя сессии)."""
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        for window in auto.GetRootControl().GetChildren():
            if window.ClassName != "CASCADIA_HOSTING_WINDOW_CLASS":
                continue
            tab = window.TabItemControl(searchDepth=8, Compare=lambda c, d: _tab_name(c.Name) == session.name)
            if tab.Exists(0.5):
                tab.GetSelectionItemPattern().Select()
                window.SetActive()
                window.SetTopmost(False)
                return f"Открыл «{session.name}»"
    raise ActionError(f"Не нашёл вкладку «{session.name}»")


def _tab_name(title: str) -> str:
    return re.sub(r"^\W+\s*", "", title or "").strip()  # «◑ Synapse» → «Synapse»


def describe(sessions: list[Session]) -> str:
    return "; ".join(f"{s.name} — {s.status_ru}" for s in sessions) or "Сессий Claude Code нет"
