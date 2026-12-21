"""Индикатор вверху экрана: тумблер «Джарвис слушает» с плавной анимацией.

Рисуется в Pillow с запасом разрешения (сглаженные края) и выводится через
UpdateLayeredWindow — настоящая попиксельная прозрачность и мягкая тень.
Окно не забирает фокус и пропускает клики насквозь."""
import ctypes
import math
import queue
import time
import tkinter as tk
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

COLORS = {"listen": "#30d158", "think": "#64d2ff", "pending": "#ff9f0a", "done": "#0a84ff",
          "error": "#ff453a", "reminder": "#bf5af2", "answer": "#0a84ff", "question": "#30d158"}
HIDE_AFTER_MS = {"done": 4000, "error": 5000, "reminder": 20000, "answer": 6000}
ANIMATED = {"listen", "question", "think", "pending", "reminder"}   # эти состояния «дышат», пока видны
MAX_CHARS = 400
MAX_TEXT_WIDTH = 620
FONT_FILE = r"C:\Windows\Fonts\seguisb.ttf"
SS = 3  # во сколько раз больше рисуем фигуры перед уменьшением (сглаживание)

BG = (28, 28, 30, 240)
OFF = (72, 72, 74)

# --- Win32 ---------------------------------------------------------------------------
user32, gdi32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)
HANDLE = ctypes.c_void_p


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


user32.GetDC.restype = HANDLE
user32.GetDC.argtypes = [HANDLE]
user32.ReleaseDC.argtypes = [HANDLE, HANDLE]
user32.GetAncestor.restype = HANDLE
user32.GetAncestor.argtypes = [HANDLE, ctypes.c_uint]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [HANDLE, ctypes.c_int]
user32.SetWindowLongPtrW.argtypes = [HANDLE, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowPos.argtypes = [HANDLE, HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.ShowWindow.argtypes = [HANDLE, ctypes.c_int]
user32.UpdateLayeredWindow.argtypes = [HANDLE, HANDLE, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
                                       HANDLE, ctypes.POINTER(wintypes.POINT), wintypes.DWORD,
                                       ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
gdi32.CreateCompatibleDC.restype = HANDLE
gdi32.CreateCompatibleDC.argtypes = [HANDLE]
gdi32.CreateDIBSection.restype = HANDLE
gdi32.CreateDIBSection.argtypes = [HANDLE, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                                   HANDLE, wintypes.DWORD]
gdi32.SelectObject.restype = HANDLE
gdi32.SelectObject.argtypes = [HANDLE, HANDLE]
gdi32.DeleteObject.argtypes = [HANDLE]
gdi32.DeleteDC.argtypes = [HANDLE]

GWL_EXSTYLE = -20
WS_EX = 0x00080000 | 0x00000080 | 0x08000000 | 0x00000020 | 0x00000008  # LAYERED|TOOLWINDOW|NOACTIVATE|TRANSPARENT|TOPMOST


def _rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


def _mix(a, b, t: float):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def _approach(value: float, target: float, dt: float, tau: float) -> float:
    """Плавно тянет значение к цели (экспоненциально, не зависит от частоты кадров)."""
    return target + (value - target) * math.exp(-dt / tau)


def _premultiply(img: Image.Image) -> np.ndarray:
    """RGBA → BGRA с цветом, умноженным на альфу (так требует UpdateLayeredWindow)."""
    a = np.asarray(img, dtype=np.uint16)
    out = np.empty(a.shape, np.uint8)
    alpha = a[..., 3:4]
    out[..., :3] = (a[..., 2::-1] * alpha // 255)
    out[..., 3] = a[..., 3]
    return out


class Indicator:
    def __init__(self):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # чёткая картинка на экранах с масштабом
        except OSError:
            pass
        self.events: queue.Queue[tuple[str, str]] = queue.Queue()
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.geometry("1x1+-100+-100")
        self.root.update_idletasks()
        self.hwnd = user32.GetAncestor(self.root.winfo_id(), 2) or self.root.winfo_id()
        self.k = user32.GetDpiForSystem() / 96 if hasattr(user32, "GetDpiForSystem") else 1.0
        self.font = ImageFont.truetype(FONT_FILE, round(15 * self.k))
        self.screen_w = user32.GetSystemMetrics(0)
        self.root.withdraw()

        self.state, self.text, self.lines = "hide", "", [""]
        self.visible = False
        self.vis, self.vis_target = 0.0, 0.0          # прозрачность всего окна
        self.knob, self.knob_target = 0.0, 0.0        # положение переключателя
        self.width = self.width_target = 0.0          # ширина карточки (плавно меняется)
        self.height = self.height_target = 0.0
        self.color = self.color_from = _rgb(COLORS["listen"])
        self.color_t = 1.0                            # переход цвета 0 → 1
        self.text_alpha = 1.0
        self.hiding = False
        self.started = time.monotonic()
        self.last = time.monotonic()
        self.hide_job = self.frame_job = None
        self.root.after(50, self._poll)

    # --- API -------------------------------------------------------------------------
    def post(self, state: str, text: str) -> None:
        """Можно вызывать из любого потока."""
        self.events.put((state, text))

    def run(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        """Завершает run(). Можно вызывать из любого потока."""
        self.events.put(("quit", ""))

    # --- События ---------------------------------------------------------------------
    def _poll(self) -> None:
        try:
            while True:
                self._apply(*self.events.get_nowait())
        except queue.Empty:
            pass
        self.root.after(30, self._poll)

    def _apply(self, state: str, text: str) -> None:
        if state == "quit":
            self.root.quit()
            return
        if self.hide_job:
            self.root.after_cancel(self.hide_job)
            self.hide_job = None
        if state == "hide":
            if self.visible:
                self.hiding = True
                self.knob_target = 0.0
            self._kick()
            return
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS - 1] + "…"
        self.hiding = False
        if not self.visible:
            self._show_window()
            self.knob = 0.0
            self.vis = 0.0
            self.width = self.height = 0.0   # первый кадр сразу нужного размера
        new_color = _rgb(COLORS.get(state, "#8e8e93"))
        if new_color != self.color:
            self.color_from, self.color, self.color_t = self._track_color(), new_color, 0.0
        if text != self.text:
            self.text_alpha = 0.0
        self.state, self.text = state, text
        self.lines = self._wrap(text)
        self._measure()
        self.vis_target, self.knob_target = 1.0, 1.0
        if state in HIDE_AFTER_MS:
            delay = HIDE_AFTER_MS[state] + (60 * max(0, len(text) - 60) if state in ("answer", "pending") else 0)
            self.hide_job = self.root.after(delay, lambda: self._apply("hide", ""))
        self._kick()

    # --- Геометрия -------------------------------------------------------------------
    def _wrap(self, text: str) -> list[str]:
        limit = MAX_TEXT_WIDTH * self.k
        lines, line = [], ""
        for word in text.split(" "):
            probe = f"{line} {word}".strip()
            if line and self.font.getlength(probe) > limit:
                lines.append(line)
                line = word
            else:
                line = probe
        return lines + [line]

    def _measure(self) -> None:
        k = self.k
        self.line_h = round(21 * k)
        text_w = max(self.font.getlength(line) for line in self.lines)
        self.width_target = round(14 * k + 44 * k + 12 * k + text_w + 18 * k)
        self.height_target = round(max(46 * k, len(self.lines) * self.line_h + 24 * k))
        if self.width == 0:
            self.width, self.height = self.width_target, self.height_target

    # --- Анимация --------------------------------------------------------------------
    def _kick(self) -> None:
        if not self.frame_job:
            self.last = time.monotonic()
            self.frame_job = self.root.after(0, self._frame)

    def _frame(self) -> None:
        self.frame_job = None
        now = time.monotonic()
        dt = min(0.05, now - self.last)
        self.last = now
        if self.hiding and abs(self.knob) < 0.25:
            self.vis_target = 0.0
        self.vis = _approach(self.vis, self.vis_target, dt, 0.07)
        self.knob = _approach(self.knob, self.knob_target, dt, 0.075)
        self.width = _approach(self.width, self.width_target, dt, 0.06)
        self.height = _approach(self.height, self.height_target, dt, 0.06)
        self.color_t = _approach(self.color_t, 1.0, dt, 0.08)
        self.text_alpha = _approach(self.text_alpha, 1.0, dt, 0.07)
        if self.hiding and self.vis < 0.02:
            self._hide_window()
            return
        self._render(now)
        settled = (abs(self.vis - self.vis_target) < 0.005 and abs(self.knob - self.knob_target) < 0.005
                   and abs(self.width - self.width_target) < 0.5 and abs(self.height - self.height_target) < 0.5
                   and self.color_t > 0.995 and self.text_alpha > 0.995)
        if not settled or self.hiding or self.state in ANIMATED:
            self.frame_job = self.root.after(16, self._frame)

    def _track_color(self):
        return _mix(self.color_from, self.color, self.color_t)

    # --- Отрисовка -------------------------------------------------------------------
    # Каждый кадр рисуется заново только участок с переключателем. Фон с тенью собирается
    # из маленькой заготовки (9 частей), текст кэшируется — так кадр занимает считанные мс.
    def _proto(self) -> tuple[Image.Image, int]:
        """Заготовка: скруглённая карточка с тенью; углы потом не растягиваются."""
        if getattr(self, "_proto_cache", None) is None:
            k = self.k
            m, r, off = round(16 * k), round(22 * k), round(3 * k)
            border = m + r + off + 2
            size = 2 * border + 4
            shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            ImageDraw.Draw(shadow).rounded_rectangle((m, m + off, size - m, size - m + off), r, fill=(0, 0, 0, 110))
            img = shadow.filter(ImageFilter.GaussianBlur(7 * k))
            big = Image.new("RGBA", (size * SS, size * SS), (0, 0, 0, 0))
            ImageDraw.Draw(big).rounded_rectangle((m * SS, m * SS, (size - m) * SS, (size - m) * SS), r * SS,
                                                  fill=BG, outline=(255, 255, 255, 22), width=SS)
            img.alpha_composite(big.resize((size, size), Image.LANCZOS))
            self._proto_cache = (img, border)
        return self._proto_cache

    def _background(self, w: int, h: int, m: int) -> Image.Image:
        proto, b = self._proto()
        W, H = w + 2 * m, h + 2 * m
        P = proto.width
        out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        xs = [(0, b, 0, b), (b, P - b, b, W - b), (P - b, P, W - b, W)]   # (из x0, из x1, в x0, в x1)
        ys = [(0, b, 0, b), (b, P - b, b, H - b), (P - b, P, H - b, H)]
        for sx0, sx1, dx0, dx1 in xs:
            for sy0, sy1, dy0, dy1 in ys:
                if dx1 > dx0 and dy1 > dy0:
                    piece = proto.crop((sx0, sy0, sx1, sy1))
                    if piece.size != (dx1 - dx0, dy1 - dy0):
                        piece = piece.resize((dx1 - dx0, dy1 - dy0), Image.BILINEAR)
                    out.paste(piece, (dx0, dy0))
        return out

    def _text_layer(self, lines: tuple, width: int, height: int, x: float, y: float) -> Image.Image:
        key = (lines, width, height, round(x), round(y))
        if getattr(self, "_text_cache", (None,))[0] != key:
            layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            d = ImageDraw.Draw(layer)
            for i, line in enumerate(lines):
                d.text((x, y + i * self.line_h), line, font=self.font, fill=(255, 255, 255, 255))
            self._text_cache = (key, layer)
        return self._text_cache[1]

    def _base(self, w: int, h: int, m: int, tx: float) -> np.ndarray:
        """Фон + текст, уже в формате для окна (BGRA, умножено на альфу). Кэш, пока ничего не меняется."""
        ta = round(self.text_alpha * 20)  # ступени прозрачности текста при появлении
        key = (w, h, tuple(self.lines), ta)
        if getattr(self, "_base_cache", (None,))[0] != key:
            img = self._background(w, h, m)
            k = self.k
            x = tx + 44 * k + 12 * k
            y = m + (h - len(self.lines) * self.line_h) / 2 - 2 * k
            text = self._text_layer(tuple(self.lines), img.width, img.height, x, y)
            clip = round(m + w - 6 * k)   # пока карточка растёт, текст не вылезает за край
            if clip < text.width or ta < 20:
                text = text.copy()
                if clip < text.width:
                    text.paste((0, 0, 0, 0), (clip, 0, text.width, text.height))
                if ta < 20:
                    text.putalpha(text.getchannel("A").point(lambda v: v * ta // 20))
            img.alpha_composite(text)
            self._base_cache = (key, _premultiply(img))
        return self._base_cache[1]

    def _render(self, now: float) -> None:
        k = self.k
        w, h = round(self.width), round(self.height)
        m = round(16 * k)
        tw, th = 44 * k, 26 * k
        tx, ty = m + 14 * k, m + min((h - th) / 2, 10 * k)
        frame = self._base(w, h, m, tx).copy()

        # Участок с переключателем (с запасом под расходящееся кольцо)
        pad = 9 * k
        px0, py0 = int(tx - pad), int(ty - pad)
        px1, py1 = int(tx + tw + pad) + 1, int(ty + th + pad) + 1
        pw, ph = px1 - px0, py1 - py0
        big = Image.new("RGBA", (pw * SS, ph * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        S = lambda v: round(v * SS)  # noqa: E731
        lx, ly = tx - px0, ty - py0
        phase = now - self.started
        on_color = self._track_color()
        track = _mix(OFF, on_color, max(0.0, min(1.0, self.knob)))
        if self.state == "pending":   # мягкое мигание: ждём ответа
            track = _mix(track, (255, 255, 255), 0.12 * (0.5 + 0.5 * math.sin(phase * 4)))
        if self.state in ("listen", "question") and self.knob > 0.5:   # «дыхание»: расходящееся кольцо
            p = (phase % 1.4) / 1.4
            grow = 7 * k * p
            alpha = round(150 * (1 - p) ** 2)
            d.rounded_rectangle((S(lx - grow), S(ly - grow), S(lx + tw + grow), S(ly + th + grow)),
                                S(th / 2 + grow), outline=on_color + (alpha,), width=max(1, round(2 * k * SS)))
        d.rounded_rectangle((S(lx), S(ly), S(lx + tw), S(ly + th)), S(th / 2), fill=track + (255,))
        kr = th / 2 - 3 * k
        kx = lx + th / 2 + self.knob * (tw - th)
        ky = ly + th / 2
        d.ellipse((S(kx - kr), S(ky - kr + k), S(kx + kr), S(ky + kr + k)), fill=(0, 0, 0, 50))  # тень ручки
        d.ellipse((S(kx - kr), S(ky - kr), S(kx + kr), S(ky + kr)), fill=(255, 255, 255, 255))
        if self.state == "think":   # крутящаяся дуга на ручке: «думаю»
            start = (phase * 400) % 360
            ar = kr - 2.5 * k
            d.arc((S(kx - ar), S(ky - ar), S(kx + ar), S(ky + ar)), start, start + 100,
                  fill=on_color + (255,), width=max(1, round(2.2 * k * SS)))
        patch = _premultiply(big.resize((pw, ph), Image.LANCZOS))
        region = frame[py0:py1, px0:px1].astype(np.uint16)
        a = patch[..., 3:4].astype(np.uint16)
        frame[py0:py1, px0:px1] = (patch + region * (255 - a) // 255).astype(np.uint8)  # «поверх» в premultiplied

        slide = round((1 - self.vis) * -10 * k)   # при появлении чуть съезжает сверху
        x0 = round((self.screen_w - frame.shape[1]) / 2)
        y0 = round(14 * k) - m + slide
        self._blit(frame, x0, y0, round(255 * self.vis))

    def _blit(self, bgra: np.ndarray, x: int, y: int, alpha: int) -> None:
        h, w = bgra.shape[:2]
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = gdi32.CreateDIBSection(mem, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        try:
            ctypes.memmove(bits, np.ascontiguousarray(bgra).ctypes.data, w * h * 4)
            old = gdi32.SelectObject(mem, bmp)
            blend = BLENDFUNCTION(0, 0, max(0, min(255, alpha)), 1)
            user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                                       ctypes.byref(wintypes.SIZE(w, h)), mem, ctypes.byref(wintypes.POINT(0, 0)),
                                       0, ctypes.byref(blend), 2)
            gdi32.SelectObject(mem, old)
        finally:
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)

    # --- Окно ------------------------------------------------------------------------
    def _show_window(self) -> None:
        self.root.deiconify()
        self.root.update_idletasks()
        self.hwnd = user32.GetAncestor(self.root.winfo_id(), 2) or self.hwnd
        style = user32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, style | WS_EX)
        # поверх всех окон, не активируя
        user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        self.visible = True

    def _hide_window(self) -> None:
        self._blit(np.zeros((1, 1, 4), np.uint8), -100, -100, 0)
        self.root.withdraw()
        self.visible = False
        self.hiding = False
        self.state, self.text = "hide", ""
        self.vis = self.vis_target = 0.0
        self.width = self.height = 0.0
