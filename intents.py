"""Офлайн-разбор фраз: текст → действие. Работает без интернета."""
import re
from dataclasses import dataclass, field

WAKE = re.compile(r"\b(?:джарвис\w*|джарвиз|жарвис|джервис|джарвес)\b[,.!?]*\s*")
CANCEL = re.compile(r"\b(?:отмен\w*|отбой|стоп|нет|не надо|не отправляй)\b")
YES = re.compile(r"^(?:да|ага|угу|давай|отправляй|подтверждаю|верно|конечно|ок|окей)\b")


@dataclass
class Intent:
    action: str                 # имя функции в actions.py
    args: dict = field(default_factory=dict)
    confirm: bool = False       # дать время сказать «отмена»


# Несколько действий в одной фразе — это задача для Claude: офлайн-разбор понимает только одно
COMPOUND = re.compile(r"\s(?:и|а потом|потом|затем|после этого|а также|и ещё)\s+"
                      r"(?:\w+\s+){0,2}?(?:откр|включ|выключ|постав|сдела|запуст|напиш|найд|напомн|перейд|покаж|"
                      r"убав|прибав|скажи|отправ|прочит|зайд)\w*")

SITES = {r"ютуб\w*|youtube|you tube": "https://www.youtube.com",
         r"вк|вконтакте|vk": "https://vk.com",
         r"гитхаб\w*|github": "https://github.com",
         r"(?:гугл|gmail|джимейл)?\s*почт\w*|gmail": "https://mail.google.com",
         r"чат ?gpt|чат джипити": "https://chatgpt.com",
         r"клод\.ai|claude\.ai": "https://claude.ai"}


# «…, а также яркость на минимум», «яркость и подсветку»: второе действие без своего глагола
COMPOUND_NOUN = re.compile(r"\s(?:и|а также|также|а потом|потом|затем)\s+(?:\w+\s+){0,2}?"
                           r"(?:яркост|громкост|звук|подсветк|вентилятор|режим|производительн)\w*")


def is_compound(text: str) -> bool:
    t = " " + strip_wake(text)
    return bool(COMPOUND.search(t) or COMPOUND_NOUN.search(t))


def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s:%.-]", " ", text)
    return re.sub(r"\s+", " ", text).strip(" .")


def strip_wake(text: str) -> str:
    return WAKE.sub("", normalize(text)).strip()


def _number(text: str) -> int | None:
    m = re.search(r"\d+", text)
    return int(m.group()) if m else None


def _level(text: str) -> int | None:
    """Уровень 0–100: число, «на минимум», «на максимум», «на ноль» (Whisper пишет и «нот», «ногу», «мол»)."""
    if (n := _number(text)) is not None:
        return n
    if re.search(r"\bминим", text):
        return 0
    if re.search(r"\bмаксим|\bна полную\b", text):
        return 100
    return 0 if re.search(r"\bна (?:нол\w*|нул\w*|нот\w*|ног[уи]|мол)$", text) else None


_SECOND = r"\b(?:втор\w+|дополнительн\w+|внешн\w+|2(?:-?\w{1,3})?(?= (?:монитор|экран|диспле)))\b|\b(?:монитор|экран|диспле)\w* 2\b"
_MAIN = (r"\b(?:основн\w+|главн\w+|перв\w+|ноут\w*|1(?:-?\w{1,3})?(?= (?:монитор|экран|диспле)))\b"
         r"|\b(?:монитор|экран|диспле)\w* 1\b")


def _brightness(t: str) -> Intent | None:
    second, main = bool(re.search(_SECOND, t)), bool(re.search(_MAIN, t))
    rest = re.sub(f"{_SECOND}|{_MAIN}", " ", t)     # «2 монитора на 0»: двойка — номер экрана, а не яркость
    if second and main and len(re.findall(r"\d+|минимум|максимум", rest)) > 1:
        return None                                  # каждому экрану своё — это для Claude
    screen = {} if second == main else {"screen": "second" if second else "main"}
    if "яркост" in t and (n := _level(rest)) is not None:
        return Intent("brightness", {"level": n, **screen})
    if "ярче" in t:
        return Intent("brightness", {"delta": 20, **screen})
    if "темнее" in t:
        return Intent("brightness", {"delta": -20, **screen})
    return None


_FAN_LEVELS = {"низк": "Low", "медлен": "Low", "средн": "Medium", "высок": "High",
               "максим": "High", "быстр": "High", "полн": "High"}
_PRESETS = {"тих": "Quiet", "сбаланс": "Balanced", "обычн": "Balanced",
            "производ": "Performance", "турбо": "Performance", "мощн": "Performance"}


def parse(text: str) -> Intent | None:
    t = strip_wake(text)
    if not t:
        return None
    if re.search(r"\bне (?:выключ|перезагруж|открыв|запуск|надо|нужно)", t):
        return None

    # Режим «я ушёл»: уведомления уходят в Telegram
    if re.search(r"\bя (?:ушел|ухожу|вышел|выхожу|уехал|уезжаю|пошел)\b|\bменя не будет\b", t):
        return Intent("away", {"on": True})
    if re.search(r"\bя (?:вернулся|пришел|дома|снова здесь|тут)\b", t):
        return Intent("away", {"on": False})

    # Сессии Claude Code (до программ: «открой сессию …» — не запуск приложения)
    if m := re.search(r"\b(?:сесси\w*|клод\w*|claude)\b\s*(.*)", t):
        rest = m.group(1).strip()
        before = t[:m.start()]
        if re.search(r"\b(?:какие|список|покажи все|все)\b", before + " " + rest) and not rest.split()[1:]:
            return Intent("sessions_list")
        if re.search(r"\b(?:напиши|скажи|передай|отправь|попроси)\w*", before):
            return Intent("session_send", {"words": rest})
        if re.search(r"\b(?:что|чем)\b.*\b(?:ответил\w*|пишет|сказал\w*|делает|закончил\w*)|последн\w* ответ", before):
            return Intent("session_reply", {"words": rest})
        if re.search(r"\b(?:открой|покажи|переключи\w*|перейди)\b", before):
            return Intent("session_focus", {"words": rest})
        if not rest:
            return Intent("sessions_list")

    # Звук (до питания: «выключи звук» — это не выключение ноутбука)
    if re.search(r"\b(?:громкост|звук)", t) or re.search(r"громче|тише|прибав|убав", t):
        if re.search(r"\b(?:выключ|отключ|убери|без)\w*\b.*\bзвук|\bмьют", t):
            return Intent("mute", {"on": True})
        if re.search(r"\b(?:включ|верни)\w*\b.*\bзвук", t) and _number(t) is None:
            return Intent("mute", {"on": False})
        if (n := _level(t)) is not None:
            return Intent("volume", {"level": n})
        if "громче" in t or "прибав" in t:
            return Intent("volume", {"delta": 10})
        if "тише" in t or "убав" in t:
            return Intent("volume", {"delta": -10})

    # Яркость
    if re.search(r"\b(?:яркост|ярче|темнее)", t):
        return _brightness(t)

    # Подсветка
    if "подсветк" in t:
        if (n := _level(t)) is not None:
            return Intent("backlight", {"level": n})
        if re.search(r"\b(?:выключ|отключ|погас|убери)", t):
            return Intent("backlight", {"on": False})
        if re.search(r"\b(?:включ|зажги|верни)", t):
            return Intent("backlight", {"on": True})

    # Режим производительности ноутбука
    if re.search(r"\bрежим", t) and not re.search(r"вентилятор|кулер|подставк|сна|спящ|гиберн", t):
        if re.search(r"\bтурбо|\bturbo|\bмаксимальн\w* производ|\bигров", t):
            return Intent("performance", {"mode": "turbo"})
        if re.search(r"\bтих|\bбесшумн", t):
            return Intent("performance", {"mode": "silent"})
        if re.search(r"\bсбаланс|\bобычн|\bстандартн", t):
            return Intent("performance", {"mode": "balanced"})
    if re.search(r"\b(?:состояние|статус)\b.*\b(?:ноут|систем|synapse|синапс)|\bзаряд\w* мыш", t):
        return Intent("laptop_status")

    # Вентиляторы: «ноутбука» → свои вентиляторы Blade, иначе подставка
    if re.search(r"вентилятор|кулер|охлажден|обдув", t):
        n = _number(t)
        if re.search(r"\b(?:ноут|компьют|blade|блейд|корпус)", t) and not re.search(r"подставк", t):
            if re.search(r"\bмаксим|\bполн|\bна всю", t):
                return Intent("blade_fans", {"mode": "max"})
            if n is not None and n >= 300:
                return Intent("blade_fans", {"rpm": n})
            return Intent("blade_fans", {"mode": "auto"})
        if re.search(r"\b(?:выключ|отключ)", t):
            return Intent("pad_fans", {"mode": "Off"})
        if n is not None and n >= 300:
            return Intent("pad_fans", {"mode": "Fixed", "rpm": n})
        for stem, preset in _PRESETS.items():
            if stem in t:
                return Intent("pad_fans", {"mode": "Smart", "preset": preset})
        if re.search(r"\b(?:авто|умн|смарт)", t):
            return Intent("pad_fans", {"mode": "Smart", "preset": "Balanced"})
        for stem, level in _FAN_LEVELS.items():
            if stem in t:
                return Intent("pad_fans", {"mode": "Fixed", "level": level})

    # Питание
    if re.search(r"перезагру|перезапусти (?:ноут|комп|систем)", t):
        return Intent("restart", confirm=True)
    if re.search(r"гиберн", t):
        return Intent("hibernate", confirm=True)
    if re.search(r"\bспящ|\bрежим\w* сна\b|\bусни\b|\bзасыпай\b|\bусыпи\b|\bв сон\b", t):
        return Intent("sleep", confirm=True)
    if re.search(r"\bзаблокируй|\bблокировк", t):
        return Intent("lock")
    if re.search(
        r"\bвыключ(?:ись|айся)\b"
        r"|\b(?:выключ|отключ|заверш)\w*\b.*\b(?:ноут|комп|систем|работ)"
        r"|\b(?:ноут|комп|систем)\w*\b.*\b(?:выключ|отключ)", t):
        return Intent("shutdown", confirm=True)

    # Вкладки Chrome по названию: «переключись на вкладку CRM», «открой вкладку ERP»
    if m := re.search(r"\b(?:вкладк\w*)\s+(.+)", t):
        if re.search(r"\b(?:откр|переключ|перейд|покаж|зайд|верни)\w*", t[:m.start()] + " " + t):
            return Intent("browser_tab", {"words": m.group(1)})

    # Сайты (до программ: «открой ютуб в хроме» — это сайт)
    if re.search(r"\b(?:откр|запуст|включ|зайди|перейди)\w*", t):
        for pattern, url in SITES.items():
            if re.search(rf"\b(?:{pattern})\b", t):
                return Intent("open_url", {"url": url})

    # Программы
    if re.search(r"\b(?:откр|запуст|включ)\w*", t):
        if re.search(r"\b(?:хром\w*|chrome|браузер\w*|гугл)", t):
            return Intent("open_app", {"app": "chrome"})
        if re.search(r"\b(?:телеграм\w*|телег\w*|telegram|тг)\b", t):
            return Intent("open_app", {"app": "telegram"})

    # Напоминания
    if re.search(r"\bнапомина\w*\b", t) and re.search(r"\b(?:какие|список|покажи|есть)\b", t):
        return Intent("list_reminders")
    if re.search(r"\b(?:отмени|удали|сотри)\w*\b.*\bнапомина", t):
        return Intent("clear_reminders")
    if re.search(r"\bнапомн", t):
        from reminders import parse_reminder
        if (r := parse_reminder(t)) is not None:
            return Intent("add_reminder", {"delay": r[0], "text": r[1]})
        return Intent("unknown", {"text": t, "hint": "Не понял, когда напомнить"})

    return None
