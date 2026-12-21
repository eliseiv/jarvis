"""Автозагрузка при входе в Windows. python autostart.py on | off | status"""
import sys
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KEY, NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "Jarvis"
COMMAND = f'"{ROOT / ".venv" / "Scripts" / "pythonw.exe"}" "{ROOT / "jarvis.py"}"'


def current() -> str | None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
        try:
            return winreg.QueryValueEx(key, NAME)[0]
        except FileNotFoundError:
            return None


def switch(on: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, COMMAND)
        elif current():
            winreg.DeleteValue(key, NAME)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "status"
    if mode in ("on", "off"):
        switch(mode == "on")
    print("Автозагрузка:", current() or "выключена")
