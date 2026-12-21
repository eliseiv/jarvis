"""Действия на ноутбуке. Каждое возвращает короткий текст для индикатора."""
import ctypes
import os
import logging
import subprocess
import time
import winreg
from pathlib import Path


import config  # noqa: F401  (читает .env)

NO_WINDOW = subprocess.CREATE_NO_WINDOW
log = logging.getLogger("jarvis")


class ActionError(Exception):
    """Понятная пользователю причина, почему не получилось."""


def _run(*args: str) -> None:
    subprocess.run(args, check=True, creationflags=NO_WINDOW)


# Питание
def shutdown() -> str:
    _run("shutdown", "/s", "/t", "0")  # без /f: несохранённые данные Windows не убьёт
    return "Выключаю"


def restart() -> str:
    _run("shutdown", "/r", "/t", "0")
    return "Перезагружаю"


def hibernate() -> str:
    _run("shutdown", "/h")
    return "Гибернация"


def lock() -> str:
    ctypes.windll.user32.LockWorkStation()
    return "Заблокировано"


def sleep() -> str:
    # На этом ноутбуке Modern Standby (S0): системного вызова «сон» нет,
    # а SetSuspendState при включённой гибернации уводит в гибернацию.
    # Блокировка + выключение экрана — то же, что короткое нажатие кнопки питания.
    ctypes.windll.user32.LockWorkStation()
    ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)  # SC_MONITORPOWER: off
    return "Сплю"


# Звук
def _endpoint():
    import comtypes
    from pycaw.pycaw import AudioUtilities
    comtypes.CoInitialize()
    return AudioUtilities.GetSpeakers().EndpointVolume


def volume(level: int | None = None, delta: int | None = None) -> str:
    ep = _endpoint()
    current = round(ep.GetMasterVolumeLevelScalar() * 100)
    target = max(0, min(100, level if level is not None else current + (delta or 0)))
    ep.SetMute(0, None)
    ep.SetMasterVolumeLevelScalar(target / 100, None)
    return f"Громкость {target}%"


def current_volume() -> str:
    ep = _endpoint()
    return "выключен" if ep.GetMute() else f"{round(ep.GetMasterVolumeLevelScalar() * 100)}%"


def mute(on: bool) -> str:
    _endpoint().SetMute(1 if on else 0, None)
    return "Звук выключен" if on else "Звук включён"


# Яркость
class Scale:
    """Перевод процентов на экране монитора в команду для него и обратно."""

    def __init__(self, base: float = 0, step: float = 1):
        self.base, self.step = base, step

    def command(self, percent: int) -> int:
        return max(0, min(100, round((percent - self.base) / self.step)))

    def percent(self, command: int) -> int:
        return min(100, round(self.base + command * self.step))


# Мониторы, которые понимают команды неправильно. Ключ — изготовитель и модель из EDID.
# S14: команду 0–100 растягивает на 32–255, хотя его собственная шкала 0–100. Ниже 32 — только кнопками.
SCALES = {"06072212": Scale(32, 2.23)}


def _displays(sbc) -> list[tuple[int, str, Scale]]:
    """(номер экрана, название, шкала). Экран ноутбука управляется через WMI, внешние — через DDC."""
    infos = sbc.list_monitors_info()
    methods = [m["method"].__name__ for m in infos]
    main = methods.index("WMI") if "WMI" in methods else 0
    result, extra = [], 0
    for i, info in enumerate(infos):
        extra += i != main
        name = "основной экран" if i == main else "второй монитор" if extra == 1 else f"монитор {extra + 1}"
        result.append((i, name, SCALES.get(str(info.get("edid") or "")[16:24].lower(), Scale())))
    return result


def _set_display(sbc, index: int, command: int) -> int:
    """Отправляет команду и возвращает ту, которую подтвердил экран: внешние мониторы теряют команды."""
    actual = sbc.get_brightness(display=index)[0]
    if actual == command:
        # Не повторяем: у S14 команда «0» ярче, чем ноль, выставленный его кнопками
        return actual
    for _ in range(3):
        sbc.set_brightness(command, display=index)
        time.sleep(0.15)
        actual = sbc.get_brightness(display=index)[0]
        if abs(actual - command) <= 1:
            break
    return actual


def brightness(level: int | None = None, delta: int | None = None, screen: str = "all") -> str:
    """screen: all, main (экран ноутбука) или second (внешние мониторы)."""
    import screen_brightness_control as sbc
    try:
        displays, current = _displays(sbc), sbc.get_brightness()
    except Exception as e:  # библиотека бросает свои исключения
        raise ActionError("Не удалось узнать яркость") from e
    chosen = [d for d in displays if screen == "all" or (d[1] == "основной экран") == (screen == "main")]
    if not chosen:
        raise ActionError("Второй монитор не подключён")
    results, wrong, failed = [], False, 0
    for i, name, scale in chosen:
        try:
            target = max(0, min(100, level if level is not None else scale.percent(current[i]) + (delta or 0)))
            # Уже стоит нужный процент (например, 100, выставленные кнопками) — не сбиваем
            command = current[i] if scale.percent(current[i]) == target else scale.command(target)
            actual = _set_display(sbc, i, command)
            if target < scale.base and actual == 0:
                results.append(f"{name} на минимуме (ниже {scale.base}% — только его кнопками)")
            else:
                results.append(f"{name} {scale.percent(actual)}%")
            wrong |= abs(actual - command) > 1
        except Exception as e:
            log.warning("Яркость, %s: %r", name, e)
            results.append(f"{name} не отвечает")
            wrong, failed = True, failed + 1
    if failed == len(chosen):
        raise ActionError("Не удалось изменить яркость")
    return "Яркость: " + ", ".join(results) + ("; не все экраны послушались" if wrong else "")


def current_brightness() -> str:
    import screen_brightness_control as sbc
    values = sbc.get_brightness()
    return ", ".join(f"{name} {f'{scale.base}% или ниже' if scale.base and not values[i] else f'{scale.percent(values[i])}%'}"
                     for i, name, scale in _displays(sbc))


# Программы
def _app_path(exe: str, fallbacks: list[str]) -> str:
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as key:
                path = winreg.QueryValue(key, None)
            if os.path.isfile(path):
                return path
        except OSError:
            pass
    for path in fallbacks:
        path = os.path.expandvars(path)
        if os.path.isfile(path):
            return path
    raise ActionError(f"Не нашёл {exe}")


APPS = {
    "chrome": ("Chrome", lambda: _app_path("chrome.exe", [
        r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"])),
    "telegram": ("Telegram", lambda: _app_path("Telegram.exe", [
        r"%APPDATA%\Telegram Desktop\Telegram.exe",
        r"%LOCALAPPDATA%\Programs\Telegram Desktop\Telegram.exe"])),
}


def open_app(app: str) -> str:
    title, locate = APPS[app]
    subprocess.Popen([locate()], close_fds=True)
    return f"Открываю {title}"


def open_url(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    subprocess.Popen([APPS["chrome"][1](), url], close_fds=True)
    return f"Открываю {url.split('//', 1)[1].removeprefix('www.').rstrip('/')}"


# Synapse Lite: команды уходят в запущенный трей (synapse-lite.exe --cmd …)
SYNAPSE_EXE = Path(os.environ.get("SYNAPSE_EXE") or "synapse-lite.exe")   # путь задаётся в .env
_LEVEL_RU = {"low": "низкие", "medium": "средние", "high": "высокие"}
_PRESET_RU = {"quiet": "тихий", "balanced": "сбалансированный", "performance": "производительный"}
_PERF_RU = {"silent": "тихий", "balanced": "сбалансированный", "turbo": "турбо", "custom": "свой"}


def synapse(*args: str) -> str:
    if not SYNAPSE_EXE.exists():
        raise ActionError("Не нашёл Synapse Lite: проверьте SYNAPSE_EXE в .env")
    try:
        r = subprocess.run([str(SYNAPSE_EXE), "--cmd", *map(str, args)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=10)
    except subprocess.TimeoutExpired as e:
        raise ActionError("Synapse не ответил") from e
    message = (r.stdout or r.stderr).strip()
    if r.returncode != 0:
        if "not running" in message:
            raise ActionError("Synapse Lite не запущен")
        raise ActionError(f"Synapse: {message.removeprefix('error ').strip()}")
    return message


def pad_fans(mode: str, level: str | None = None, rpm: int | None = None, preset: str | None = None) -> str:
    if mode == "Off":
        synapse("pad-off")
        return "Подставка: управление кнопкой"
    if mode == "Smart":
        preset = (preset or "Balanced").lower()
        synapse("pad-preset", preset)
        return f"Подставка: {_PRESET_RU[preset]} режим"
    if rpm is not None:
        synapse("pad-fan", rpm)
        return f"Подставка: {rpm} об/мин"
    level = (level or "Medium").lower()
    synapse("pad-fixed", level)
    return f"Подставка: {_LEVEL_RU[level]} обороты"


def blade_fans(mode: str = "auto", rpm: int | None = None) -> str:
    if rpm is not None:
        synapse("blade-fan", rpm)
        return f"Вентиляторы ноутбука: {rpm} об/мин"
    synapse("blade-fan", mode)
    return "Вентиляторы ноутбука: максимум" if mode == "max" else "Вентиляторы ноутбука: авто"


def performance(mode: str) -> str:
    synapse("perf", mode)
    return f"Режим ноутбука: {_PERF_RU[mode]}"


def backlight(on: bool | None = None, level: int | None = None) -> str:
    if level is not None:
        level = max(0, min(100, level))
        synapse("lights", level)
        return f"Подсветка {level}%"
    synapse("lights", "on" if on else "off")
    return "Подсветка включена" if on else "Подсветка выключена"


def laptop_status() -> str:
    fields = dict(f.split("=", 1) for f in synapse("status").removeprefix("ok").split() if "=" in f)
    parts = [f"подсветка {'вкл' if fields.get('lights') == 'on' else 'выкл'}",
             f"режим {_PERF_RU.get(fields.get('perf', ''), fields.get('perf', '?'))}",
             f"подставка {fields.get('pad', '?')}"]
    if fields.get("mouse_battery", "?") != "?":
        parts.append(f"мышь {fields['mouse_battery'].replace('+charging', ' (заряжается)')}%")
    return ", ".join(parts).capitalize()
