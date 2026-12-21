"""Один раз войти в ваш аккаунт Telegram. Номер, код и пароль вводите здесь сами — они никуда не сохраняются,
кроме файла сессии data/telegram_user.session на этом ноутбуке."""
import os

import config  # noqa: F401  (читает .env)
from telethon.sync import TelegramClient

from telegram_user import SESSION

api_id, api_hash = os.environ.get("TELEGRAM_API_ID"), os.environ.get("TELEGRAM_API_HASH")
if not (api_id and api_hash):
    raise SystemExit("Впишите TELEGRAM_API_ID и TELEGRAM_API_HASH в .env")
SESSION.parent.mkdir(exist_ok=True)
with TelegramClient(str(SESSION), int(api_id), api_hash) as client:
    me = client.get_me()
    print(f"Готово: вход выполнен как {me.first_name}. Перезапустите Джарвиса.")
