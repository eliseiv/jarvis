"""Джарвис: голосовой помощник ноутбука. Запуск: python jarvis.py [--dry-run]"""
import argparse
import ctypes
import logging
import logging.handlers
import os
import queue
import sys
import threading
import time
import winsound
from pathlib import Path

import sounddevice as sd
from vosk import Model, SetLogLevel

import config  # noqa: F401  (читает .env)
from assistant import Assistant
from indicator import Indicator
from listener import RATE, Listener
from reminders import Reminders
import tray

ROOT = Path(__file__).resolve().parent
VOSK_DIR = ROOT / "models" / "vosk" / "vosk-model-small-ru-0.22"
log = logging.getLogger("jarvis")


def microphone_loop(listener: Listener) -> None:
    audio: queue.Queue[bytes] = queue.Queue()
    while True:
        try:
            with sd.RawInputStream(samplerate=RATE, blocksize=RATE // 8, dtype="int16", channels=1,
                                   callback=lambda data, *_: audio.put(bytes(data))):
                log.info("Слушаю. Скажите «Джарвис».")
                while True:
                    # Нет звука 5 секунд (например, после сна) → переподключить микрофон
                    listener.feed(audio.get(timeout=5))
        except (queue.Empty, sd.PortAudioError) as error:
            log.warning("Микрофон недоступен (%r), переподключаюсь.", error)
            time.sleep(2)
            sd._terminate()
            sd._initialize()


def main() -> None:
    parser = argparse.ArgumentParser(description="Голосовой помощник")
    parser.add_argument("--dry-run", action="store_true", help="не выполнять действия по-настоящему")
    args = parser.parse_args()

    handlers = [logging.handlers.RotatingFileHandler(ROOT / "jarvis.log", maxBytes=3_000_000, backupCount=2,
                                                     encoding="utf-8")]
    if sys.stdout:
        handlers.append(logging.StreamHandler(sys.stdout))
    else:  # автозапуск через pythonw: консоли нет, а библиотеки могут писать в неё
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, "JarvisVoiceAssistant")  # noqa: F841
    if ctypes.get_last_error() == 183:
        log.info("Джарвис уже запущен.")
        return

    indicator = Indicator()

    def show(state: str, text: str) -> None:
        if text:
            log.info("[%s] %s", state, text)
        indicator.post(state, text)

    def remind(item: dict) -> None:
        show("reminder", f"Напоминание: {item['text']}")
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        if assistant.bot and assistant.bot.away:
            assistant.bot.send(f"⏰ Напоминание: {item['text']}")

    reminders = Reminders(ROOT / "data" / "reminders.json", remind)
    assistant = Assistant(show, reminders, args.dry_run)
    if os.environ.get("ANTHROPIC_API_KEY"):
        from brain import Brain
        assistant.brain = Brain(assistant.brain_show, assistant.request_confirmation, reminders, args.dry_run)
        log.info("Мозг: %s (effort %s)", config.MODEL, config.EFFORT)
    else:
        log.info("Ключа ANTHROPIC_API_KEY нет в .env — работают только базовые команды")

    from browser import Browser
    assistant.browser = Browser()
    if assistant.brain:
        assistant.brain.browser = assistant.browser

    if assistant.brain and os.environ.get("TELEGRAM_API_ID") and os.environ.get("TELEGRAM_API_HASH"):
        def connect_telegram() -> None:
            try:
                from telegram_user import TelegramUser
                user = TelegramUser(int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"])
            except Exception:
                log.exception("Не удалось подключить аккаунт Telegram")
                return
            while True:  # сразу после включения ноутбука сети может ещё не быть
                try:
                    user.connect()
                    assistant.brain.telegram = user
                    return
                except Exception as error:
                    log.warning("Telegram-аккаунт: нет связи (%r), повтор через 30 с", error)
                    time.sleep(30)

        threading.Thread(target=connect_telegram, daemon=True).start()

    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        from brain import TelegramChannel
        from telegram_bot import TelegramBot

        def on_task(text: str) -> None:
            if assistant.brain:
                assistant.brain.ask_async(text, TelegramChannel(assistant.bot))
            else:
                assistant.bot.send("Без ключа Claude API я понимаю только голосовые команды.")

        assistant.bot = TelegramBot(os.environ["TELEGRAM_BOT_TOKEN"], ROOT / "data" / "telegram.json", on_task, show)
        threading.Thread(target=assistant.bot.run_forever, daemon=True).start()

    def start() -> None:
        try:
            show("think", "Джарвис загружается…")
            from stt import Transcriber
            SetLogLevel(-1)
            transcriber = Transcriber()
            log.info("Whisper на %s", transcriber.device)
            listener = Listener(Model(str(VOSK_DIR)), assistant, transcriber.transcribe, transcriber.name_score)
            show("done", "Джарвис готов" if assistant.brain else "Джарвис готов (без Claude: нет ключа в .env)")
            microphone_loop(listener)
        except Exception:
            log.exception("Распознавание остановлено из-за ошибки")
            show("error", "Джарвис: ошибка, см. jarvis.log")

    threading.Thread(target=reminders.run_forever, daemon=True).start()
    threading.Thread(target=start, daemon=True).start()
    icon = tray.start("Джарвис (тестовый режим)" if args.dry_run else "Джарвис", indicator.quit)
    indicator.run()

    log.info("Выход")
    icon.stop()
    if assistant.brain and assistant.brain.telegram:
        try:
            assistant.brain.telegram.disconnect()
        except Exception:
            log.warning("Telegram-аккаунт не закрылся вовремя")
    logging.shutdown()
    os._exit(0)  # фоновые потоки (микрофон, Whisper) не должны задерживать выход


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("Джарвис не запустился")
        raise
