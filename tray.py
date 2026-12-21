"""Значок в трее: правая кнопка мыши → «Выход»."""
import pystray
from PIL import Image, ImageDraw


def _icon() -> Image.Image:
    big = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle((8, 60, 248, 196), 68, fill="#30d158")   # тот же тумблер, что на индикаторе
    d.ellipse((124, 72, 236, 184), fill="white")
    return big.resize((64, 64), Image.LANCZOS)


def start(title: str, on_exit) -> pystray.Icon:
    icon = pystray.Icon("jarvis", _icon(), title,
                        pystray.Menu(pystray.MenuItem("Выход", lambda icon, item: on_exit())))
    icon.run_detached()
    return icon
