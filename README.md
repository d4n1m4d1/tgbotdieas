# Telegram одноразки sales assistant

A Telethon assistant for a personal Telegram account. Incoming text DMs are
interpreted and answered by GLM 5.3 via OpenRouter; order handling and forwarding are controlled by Python.

## Customer flow

- Identifies itself as an automated одноразки sales consultant.
- Collects several products, flavors and quantities in one basket across messages. Customers can add, edit or remove items. Every item needs a model and flavor.
- Collects address and phone before asking for delivery time. The bot explains that 16:00 and 21:00 are courier departure times. From 21:20 Almaty time (GMT+5), it offers tomorrow's daytime or evening departure. Draft and conversational context are retained for 30 hours.
- Reads the sender's actual Telegram username; uses their Telegram ID/contact link if absent.
- Availability, selection, catalog and price questions receive https://t.me/TempleSmok/8.
- Confirmed orders are forwarded in this exact form (catalog price + 1000 for delivery; omitted if the model is not listed):

```
Клиент : @username
Адрес : сыганак 13
Номер : 877544848…
Модель : вака 10к
Вкус : манго
Доставка : Вечерняя (21:00)

16000
```

- Calculates the total as the sum of catalog price × quantity for each item, plus 1000 for delivery once per order. The summary and group notification include every item and the full total. Unknown prices require clarification rather than a partial total.
- Shows the delivery surcharge at the start and final summary, and when explicitly asked.

- ETA, urgent delivery, deadlines and address changes receive the courier contact @sulikeeee (https://t.me/sulikeeee). Before dispatch, ETA answers state the selected departure time; after dispatch, the bot points customers to the courier for an arrival estimate. Order collection continues. Address changes after confirmation go to the courier without creating a new draft.
- Explicit operator handoffs preserve the whole basket. When an administrator resumes the chat, the bot sends the next missing question or a fresh confirmation summary. Paused drafts do not expire during the handoff. Sending the order still requires customer confirmation.

Pickup questions state that only delivery is available; delivery costs +1000 on top of the item price. Order-status answers use the actual forwarding queue state.
- Payment and delivery notices appear in the confirmation summary or when answering the relevant question. Other replies stay brief and conversational; greetings and thanks do not repeat the order summary.
  The courier clarifies the exact arrival time; departure times are not arrival promises.
- Shows a full summary saying the data will be passed to the operator; confirmed orders are routed to the manager/operator (Telegram ID 7478448003) or the configured order group.
- Queues an order only after the customer explicitly confirms that summary.
- /cancel clears an unsubmitted draft. Cancellation of submitted orders requires the manager.
- Drafts expire after 24 hours. Catalog questions preserve an existing draft. Older drafts without awaiting_confirmation recover on confirmation without losing saved address/phone details.
- This assistant handles одноразки only.

Prices are read from post 8 of https://t.me/TempleSmok/8 via Telethon at startup and
refreshed every 5 minutes (and before processing messages when stale), so price edits
in the channel are picked up automatically. Model matching handles Russian/Latin
spelling and shorthand such as «вака 20к»; no price is invented for unknown models.
GLM matches every ordered model that is not an exact catalog name (cached per catalog
revision). The order then uses the catalog name. If nothing matches, or several entries fit,
the customer is asked to clarify the model. If GLM is unavailable, the customer's wording
is kept. Temporary GLM server errors are retried; if message parsing still fails, the
customer is asked to resend. The forwarded final price and the summary total are the
sum of catalog prices times quantities, plus 1000 for delivery once.
When the customer has no username, the Клиент line contains their `tg://user?id=...`
contact link. A durable SQLite outbox retries failed sends
with Telegram's persisted random_id to reduce duplicates after restarts. The manager,
bots, groups, outgoing messages and Telegram's login service chat are excluded
from customer handling. Logs contain status/error types rather than customer details.
Raw messages, drafts and order details are stored in SQLite on the attached volume.

## Setup

Use Python 3.12+:

    python -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
    Copy-Item .env.example .env

Set TG_API_ID and TG_API_HASH from https://my.telegram.org/apps in ignored .env.
Inject OPENROUTER_API_KEY into the bot process from your secret manager. The bot sends the current message, draft, catalog and up to six recent exchanges from that chat to OpenRouter. Confirmations and cancellations are handled locally.
Run `.venv\Scripts\python setup_session.py` interactively for the initial phone,
code and 2FA login. It saves TG_SESSION to ignored .env without printing it.
Run locally with `.venv\Scripts\python agent.py`.
Do not run the local account session while the Railway instance is running.

## Railway

railway.json supplies `python -u agent.py`. Attach a volume at /data and set:
TG_API_ID, TG_API_HASH, TG_SESSION, OPENROUTER_API_KEY, DB_DIR=/data,
OPENROUTER_MODEL=z-ai/glm-5.3 and PYTHONUNBUFFERED=1.
Use one replica. No public domain is needed. Existing parsed_logs are retained;
new draft/outbox tables are created automatically. Startup resolves the fixed
order recipient and fails visibly if the account cannot be found.

## Verification

    python -m unittest discover -p test_agent.py -v

Tests use temporary SQLite files and a simulated Telegram transport. They send no
real Telegram messages. A crash between replying and marking a message replied
may duplicate a customer acknowledgement; order notification retries retain their
Telegram deduplication ID. Failed GLM calls are logged by exception type and
wait for a new customer message rather than automatically repeating an API call.

Before committing, verify .env, session and database files are ignored. Never
publish credentials. Railway's running cost and trial availability depend on the
account plan and resource usage.

## Manual takeover

Set CONTROL_BOT_TOKEN as a private Railway variable for @nikolaystop_bot.
The bot accepts private commands from the personal account owner, the manager/operator (Telegram ID 7478448003) and @temple_manager, resolved to Telegram user IDs at startup. Open the bot and send /start.
The Остановить button replies exactly «остановил»; Продолжить replies
«продолжил работу». /stop, /resume and /status are also available.

Pause persists in the SQLite volume across restarts, cancels in-progress model
requests, and blocks automatic customer replies and order forwarding. A Telegram
send already in progress completes before stop is acknowledged. Confirmed orders
remain queued while paused; resume sends them. Customer messages received during
pause are ignored and not replayed after resume. The personal account remains
signed in so a human can respond normally.

## Operator handoff

Unresolved requests, complaints, refusal/inability to pay cash, and special delivery
requests (an exact time such as 18:00, a specific deadline, or faster/urgent delivery)
trigger an offer: «Вызвать оператора? «Да» или «Нет».». A first neutral payment-method or
delivery-schedule question only gets the standard policy/schedule. The prompt explains that the question and Telegram contact
will be sent to the operator (Telegram ID 7478448003). Only an affirmative response queues the notice;
«Нет» declines it. Offers persist for 24 hours and do not erase the customer's draft.
The notice includes a short problem summary, the original triggering message and
the actual customer username/Telegram contact link. Handoffs use the same durable
retry queue and pause switch, but are stored separately from orders by message kind.
No completed order or address/phone is required to request an operator. The greeting and
question answers also include the note «Вы можете вызвать оператора в любой момент
фразой "Вызвать оператора"». Sending that phrase (or an equivalent direct call) at any
point immediately queues the operator notice and pauses that chat without a consent prompt.

## Individual customer takeover

New customer consent to an operator handoff atomically pauses that customer chat.
The final acknowledgement is the last automated customer reply until the operator
resumes the specific chat. Drafts remain saved, regular order forwarding for that
customer is held, and the operator notice can still reach the operator. Other customer
chats continue normally. The global Resume button never clears individual pauses.

@nikolaystop_bot sends each authorized administrator a separate Russian message for each handoff, with
Telegram ID, username, the problem, original message and pause time (GMT+5).
The message has a «Продолжить для этого клиента» button; any authorized administrator may use it. Resuming updates the card and records the resume time. Messages
received during the individual pause are not replayed. Old cards cannot resume a
newer pause for the same customer. Individual pauses survive process restarts.

The operator must have pressed Start in @nikolaystop_bot so Telegram permits the bot to
send him cards. Failed card notifications remain queued for retry; /start or /status
also lists active paused chats. Bot notification errors log types rather than tokens.

## Missing-card recovery

The authorized admins are the personal account owner, the operator (Telegram ID 7478448003) and
@temple_manager. Every authorized admin can see and resume all paused customer
chats through /start, /status, /paused or the «Клиенты на паузе» button.
The fallback command /resume_client TELEGRAM_ID resumes a customer without needing
the original message. Automatic notifications have an independent durable delivery
record for each admin, so one person who has not started the bot cannot block others.
Existing active pauses automatically receive delivery records for newly added admins.
Each admin must press Start in the control bot before Telegram permits direct
notifications to that account. Telegram errors are logged as safe reason codes.

## Manager account

Confirmed orders are saved in SQLite separately from new order drafts, including their
basket, contact details, price snapshot and total. Existing structured group messages
in the durable outbox are migrated on startup. The AI receives the customer's own recent
orders and pending amendment so it can distinguish a correction from a separate purchase.
Amendments require customer confirmation and survive restarts. For daytime orders,
changes close at 16:00 on the order's delivery date; for evening orders they close at
21:00, using Almaty time (GMT+5). The deadline is checked again when confirming changes.
After departure, products/flavors cannot change, and address/phone changes are directed
to @sulikeeee. Before departure the bot can update all order details. Group amendment
notices omit amounts for address/phone/flavor changes and include a recalculated total
when the model changes. An original order still awaiting its first sending attempt is
updated in place. Other amendment notices wait until the original order is delivered.

Orders use ORDER_DESTINATION=-5001096471 (Бешпармак и кумыс). Operator notices remain directed to the operator. DB_FILENAME=parsed_logs_nikolay.db isolates the new account's conversations. CONTROL_ADMIN_IDS preserves additional administrators as comma-separated numeric IDs. TG_SESSION must belong to the operator and must remain secret.


## Shop-only assistant and order memory

Unrelated coding, homework, games, roleplay and general-purpose requests receive a short
orders-only refusal. GLM classifies scope and the application supplies the refusal without
altering drafts or triggering operator handoffs. Greetings and genuine shop questions remain
allowed. All displayed times use Almaty GMT+5, including operator cards.

Confirmed order memory expires 24 hours after its original confirmation. Edits do not renew
this period. Expiry removes the structured order and pending amendment from conversational
memory, clears earlier conversation context, and prevents legacy migration from restoring
the order. Total/status lookup cannot fall back to an expired order. Durable delivery records
remain available so queued group messages can finish sending. Order numbers are never reused.


## Replacing an order when its amount changes

Confirmed total changes queue a full replacement with address, phone, basket and the bare
numeric amount on the final line. The sender first replies /отмена to the previous priced
message, then waits for Заказ убран из выручки from @templemoney_bot, linked by reply to
that order or cancellation, or correlated to its preceding cancellation command.
It sends and saves the full replacement before deleting the pinned old order. Cancellation, bot
acknowledgement, deletion and replacement progress survive retries and restarts. A later
price change targets the latest priced version. Unsent orders are updated in place.
Historical messages without saved Telegram IDs require a unique exact outgoing match in
the recent group history. Missing or ambiguous matches and missing bot acknowledgements
leave the old message intact and keep the replacement queued.

Edit sessions remember both the selected confirmed order and the field being changed,
so replies such as Последний, Адрес and the new address continue the same amendment.


Accounting confirmations may be unthreaded. They must come from the verified bot and
follow this exact cancellation as the most recent cancellation command in group history.
The bot also handles Это сообщение и так не учтено for idempotent/manual cancellation
recovery. The old message ID is pinned before cancellation. After acknowledgement the
complete replacement is sent and its Telegram ID saved BEFORE deleting the old message.
A deletion retry reuses the saved new message rather than sending it again. The new
message can never be the deletion target. Existing queued replacements resume on upgrade.
