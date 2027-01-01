# Telegram perfume sales assistant

A Telethon assistant for a personal Telegram account. Incoming text DMs are
classified by Gemini; order handling and forwarding are controlled by Python.

## Customer flow

- Identifies itself as an automated perfume sales consultant.
- Collects delivery address, phone number and perfume name across messages. A named perfume already identifies the fragrance; separate scent preferences are optional.
- Reads the sender's actual Telegram username; uses their Telegram ID/contact link if absent.
- Availability, selection, catalog and price questions receive https://t.me/parfum_on_raspiv.
- Answers customer questions without restarting the order checklist or losing saved details. Payment alternatives always receive the cash-only policy. Delivery-time questions receive the usual schedule. Pickup and delivery fees require seller clarification. Order-status answers use the actual forwarding queue state.
- Payment and delivery notices appear in the confirmation summary or when answering the relevant question. Other replies stay brief and conversational; greetings and thanks do not repeat the order summary or use a Gemini API call.
  The seller must agree on the exact time; availability and prices are never invented.
- Shows a full summary and names Nikolay (permanent Telegram ID 7478448003) as the recipient of the order details.
- Queues an order only after the customer explicitly confirms that summary.
- /cancel clears an unsubmitted draft. Cancellation of submitted orders requires the seller.
- Drafts expire after 24 hours. Catalog questions preserve an existing draft. Older drafts stuck on a redundant scent question recover on confirmation without losing saved address/phone details.
- This assistant handles perfume only.

Confirmed order notifications include address, phone, model, scent, Telegram
username/ID and cash/delivery terms. A durable SQLite outbox retries failed sends
with Telegram's persisted random_id to reduce duplicates after restarts. The seller,
bots, groups, outgoing messages and Telegram's login service chat are excluded
from customer handling. Logs contain status/error types rather than customer details.
Raw messages, drafts and order details are stored in SQLite on the attached volume.

## Setup

Use Python 3.12+:

    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
    Copy-Item .env.example .env

Set TG_API_ID and TG_API_HASH from https://my.telegram.org/apps in ignored .env.
Set GOOGLE_API_KEY (or GEMINI_API_KEY) through .env or the process environment.
Run `.venv\Scripts\python setup_session.py` interactively for the initial phone,
code and 2FA login. It saves TG_SESSION to ignored .env without printing it.
Run locally with `.venv\Scripts\python agent.py`.
Do not run the local account session while the Railway instance is running.

## Railway

railway.json supplies `python -u agent.py`. Attach a volume at /data and set:
TG_API_ID, TG_API_HASH, TG_SESSION, GOOGLE_API_KEY, DB_DIR=/data,
GEMINI_MODEL=gemini-3.5-flash-lite and PYTHONUNBUFFERED=1.
Use one replica. No public domain is needed. Existing parsed_logs are retained;
new draft/outbox tables are created automatically. Startup resolves the fixed
order recipient and fails visibly if the account cannot be found.

## Verification

    python -m unittest discover -p test_agent.py -v

Tests use temporary SQLite files and a simulated Telegram transport. They send no
real Telegram messages. A crash between replying and marking a message replied
may duplicate a customer acknowledgement; order notification retries retain their
Telegram deduplication ID. Failed Gemini calls are logged by exception type and
wait for a new customer message rather than automatically repeating an API call.

Before committing, verify .env, session and database files are ignored. Never
publish credentials. Railway's running cost and trial availability depend on the
account plan and resource usage.

## Manual takeover

Set CONTROL_BOT_TOKEN as a private Railway variable for @nikolaystop_bot.
The bot accepts private commands from the personal account owner, Nikolay (permanent Telegram ID 7478448003) and @temple_manager, resolved to Telegram user IDs at startup. Open the bot and send /start.
The Остановить button replies exactly «остановил»; Продолжить replies
«продолжил работу». /stop, /resume and /status are also available.

Pause persists in the SQLite volume across restarts, cancels in-progress model
requests, and blocks automatic customer replies and order forwarding. A Telegram
send already in progress completes before stop is acknowledged. Confirmed orders
remain queued while paused; resume sends them. Customer messages received during
pause are ignored and not replayed after resume. The personal account remains
signed in so a human can respond normally.

## Operator handoff

Unresolved requests, complaints and refusal/inability to pay cash trigger an offer:
«нужно ли вызвать оператора?». A first neutral payment-method question only gets
the cash-only policy. The prompt explains that the question and Telegram contact
will be sent to Nikolay (permanent Telegram ID 7478448003). Only an affirmative response queues the notice;
«Нет» declines it. Offers persist for 24 hours and do not erase the customer's draft.
The notice includes a short problem summary, the original triggering message and
the actual customer username/Telegram contact link. Handoffs use the same durable
retry queue and pause switch, but are stored separately from orders by message kind.
No completed order or address/phone is required to request an operator.

## Individual customer takeover

New customer consent to an operator handoff atomically pauses that customer chat.
The final acknowledgement is the last automated customer reply until Nikolay
resumes the specific chat. Drafts remain saved, regular order forwarding for that
customer is held, and the operator notice can still reach Nikolay. Other customer
chats continue normally. The global Resume button never clears individual pauses.

@nikolaystop_bot sends each authorized administrator a separate Russian message for each handoff, with
Telegram ID, username, the problem, original message and pause time (explicit UTC).
The message has a «Продолжить для этого клиента» button; any authorized administrator may use it. Resuming updates the card and records the resume time. Messages
received during the individual pause are not replayed. Old cards cannot resume a
newer pause for the same customer. Individual pauses survive process restarts.

Nikolay must have pressed Start in @nikolaystop_bot so Telegram permits the bot to
send him cards. Failed card notifications remain queued for retry; /start or /status
also lists active paused chats. Bot notification errors log types rather than tokens.

## Missing-card recovery

The authorized admins are the personal account owner, Nikolay (permanent Telegram ID 7478448003) and
@temple_manager. Every authorized admin can see and resume all paused customer
chats through /start, /status, /paused or the «Клиенты на паузе» button.
The fallback command /resume_client TELEGRAM_ID resumes a customer without needing
the original message. Automatic notifications have an independent durable delivery
record for each admin, so one person who has not started the bot cannot block others.
Existing active pauses automatically receive delivery records for newly added admins.
Each admin must press Start in the control bot before Telegram permits direct
notifications to that account. Telegram errors are logged as safe reason codes.

## Nikolay account

Orders use ORDER_DESTINATION=-5001096471 (Бешпармак и кумыс). Operator notices remain directed to Nikolay. DB_FILENAME=parsed_logs_nikolay.db isolates the new account's conversations. CONTROL_ADMIN_IDS preserves additional administrators as comma-separated numeric IDs. TG_SESSION must belong to Nikolay and must remain secret.
