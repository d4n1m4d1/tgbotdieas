# Telegram Gemini agent

Install Python 3.12+, then run:

    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
    Copy-Item .env.example .env

Set TG_API_ID and TG_API_HASH from https://my.telegram.org/apps in .env.
Set GOOGLE_API_KEY there, or inject it into the process environment from your vault.
Run `.venv\Scripts\python setup_session.py` interactively. Telegram will request
phone number, login code and 2FA password. Credentials are saved to ignored .env;
the session string is never printed. A Telegram Desktop login is a separate session.

Run locally: `.venv\Scripts\python agent.py`.

## Railway

Connect a private GitHub repository. railway.json supplies the start command.
Attach a volume at /data and set DB_DIR=/data, TG_API_ID, TG_API_HASH,
TG_SESSION, GOOGLE_API_KEY, GEMINI_MODEL=gemini-3.5-flash-lite,
and PYTHONUNBUFFERED=1 as Railway variables. Do not create a public domain.
Only run one replica with this SQLite volume and Telegram session.
Check current Free/trial limits: continuous operation may require a paid plan.

## Behavior

Processes new incoming text DMs from human users. Sends their message text to
Google Gemini to extract intent, quantity, email and an automated acknowledgement.
Stores raw text and parsed data in SQLite; logs do not print message contents.
Ignores groups, outgoing messages and bots. Does not execute instructions in DMs.
A crash between sending a reply and marking it saved may produce a duplicate reply.
Failed messages are logged by error type; automatic message retries are not enabled.
The example provides acknowledgements, not actual booking or inventory integration.

## Publishing

Before committing, run `git status --short --ignored` and ensure .env, database and
session files are ignored. Never commit credentials. Verify the remote repository
is private before pushing. Deploy only after session setup and variables are ready.
