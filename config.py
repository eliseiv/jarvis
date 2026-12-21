"""Настройки из файла .env (ключи не храним в коде)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text("utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value and not os.environ.get(key.strip()):
            os.environ[key.strip()] = value


load_env()
MODEL = os.environ.get("JARVIS_MODEL", "claude-sonnet-5-5")
EFFORT = os.environ.get("JARVIS_EFFORT", "low")  # голосовым ответам важнее скорость
