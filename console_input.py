"""Ввод текста в консоль другого процесса, как будто его напечатали на клавиатуре.
Запуск отдельным процессом: python console_input.py <pid> <текст> [--no-enter]
(AttachConsole меняет консоль процесса, поэтому основной Джарвис так не делает)."""
import ctypes
import sys
import time
from ctypes import wintypes

k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD), ("wVirtualScanCode", wintypes.WORD),
                ("uChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]


class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("KeyEvent", KEY_EVENT_RECORD)]


KEY_EVENT, VK_RETURN = 0x0001, 0x0D


def _records(text: str, vk: int = 0) -> ctypes.Array:
    arr = (INPUT_RECORD * (len(text) * 2))()
    for i, ch in enumerate(text):
        for j, down in enumerate((True, False)):
            r = arr[i * 2 + j]
            r.EventType = KEY_EVENT
            r.KeyEvent = KEY_EVENT_RECORD(down, 1, vk, 0, ch, 0)
    return arr


def _write(handle, records) -> None:
    written = wintypes.DWORD()
    if not k32.WriteConsoleInputW(handle, records, len(records), ctypes.byref(written)):
        raise OSError(ctypes.get_last_error(), "WriteConsoleInputW")


def send(pid: int, text: str, enter: bool = True) -> None:
    k32.FreeConsole()
    if not k32.AttachConsole(pid):
        raise OSError(ctypes.get_last_error(), f"AttachConsole({pid})")
    try:
        k32.CreateFileW.restype = wintypes.HANDLE
        handle = k32.CreateFileW("CONIN$", 0xC0000000, 3, None, 3, 0, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), "CONIN$")
        text = " ".join(text.split())  # перевод строки отправил бы сообщение раньше времени
        _write(handle, _records(text))
        if enter:
            time.sleep(0.4)  # чтобы Enter не попал в «вставку» вместе с текстом
            _write(handle, _records("\r", VK_RETURN))
        k32.CloseHandle(handle)
    finally:
        k32.FreeConsole()


if __name__ == "__main__":
    send(int(sys.argv[1]), sys.argv[2], "--no-enter" not in sys.argv)
