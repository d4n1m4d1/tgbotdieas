from getpass import getpass
from pathlib import Path
from dotenv import dotenv_values, set_key
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

path = Path(__file__).resolve().parent / '.env'
values = dotenv_values(path)
api_id = values.get('TG_API_ID') or input('TG_API_ID: ').strip()
api_hash = values.get('TG_API_HASH') or getpass('TG_API_HASH (hidden): ').strip()
with TelegramClient(StringSession(), int(api_id), api_hash) as client:
    set_key(str(path), 'TG_API_ID', api_id)
    set_key(str(path), 'TG_API_HASH', api_hash)
    set_key(str(path), 'TG_SESSION', client.session.save())
print('Telegram credentials saved to ignored .env; session was not printed.')
