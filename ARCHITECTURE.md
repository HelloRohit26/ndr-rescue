# Architecture

```
TMS sandbox --poll--> background jobs ----> agent <----> web chat <--> customer
     ^                (new NDRs,            |   |
     |                 reminder, retry)     |   +--masked text--> Gemini
     |                                      |   <--filled form---
     +-------- write-back, saved key -------+
                                            |
                                            v
                 ops console <--------> database (Neon Postgres)
```

One FastAPI server on Render runs all of this. The eval endpoints use the same agent.

## Data model
Built in `app/db.py`. SQLite locally, Postgres on the server through `DATABASE_URL`.

- conversations: one per NDR, with language, state, collected details, owner (bot or human) and outcome
- messages: conversation, sender, text, time
- events: per-shipment timeline, rows are only added
- writes: idempotency key, action, payload, status. Saved before the TMS is called, so a restart retries with the same key. Only one unfinished write is allowed per conversation.
- opt_outs: customers who must not be messaged, by phone number, across all brands

## Safety
Built in `app/safety.py` as plain code rules, not AI. Order for each customer message:
STOP check, mask personal data, AI, fixed reply.

- Masking hides too much rather than too little. Once a message shows signs of an address, the rest of it is hidden except parts that are only about time.
- Known gap: a name we don't already know, or a landmark sent when the bot did not ask for an address, is not recognised.
- The AI never writes to the customer. In our test, Tamil replies from Gemini 3.5 Flash-Lite made no sense, and fixed texts cannot promise a discount or refund.

## Agent
- `app/understand.py`: Google Gemini turns one masked message into a fixed form (language, intent, date, slot). If the AI fails, word rules fill in the same form.
- `app/address.py`: reads the address in plain code, so it never goes to the AI provider.
- `app/agent.py`: decides the next step. Nothing is saved until the customer confirms.
- `app/texts.py`: fixed replies in four languages.

## Chat page and background jobs
- `app/chat_api.py`: serves the chat page. The link holds a random id that can't be guessed. The page asks for new messages every two seconds, which is simpler than a live connection and survives restarts.
- `app/jobs.py`: polls the TMS for new NDRs every five minutes. Every 30 seconds it sends due reminders and retries unfinished writes with the same key.
- When nothing has been saved for ten minutes, the reminder check runs only every half hour, so the free database can sleep. A reminder can then be up to 30 minutes late.
- A silent customer gets one reminder, then the team takes over. Both waits are settings, 120 minutes by default.

## Ops console
- `app/ops_api.py` and `app/static/console.html`. The look follows my earlier EvolveAI project; the page is written new for this repo in plain HTML and JavaScript. The desk signs in with one shared password, kept in a signed cookie for 12 hours. A real rollout needs one account per person.
- Takeover silences the bot until the team hands the chat back or marks it done. The team is warned before sending anything about discounts or refunds, and cannot message a customer who said STOP.
- The team can book a delivery during a takeover. It uses the same saved key and retry as the bot, and a second booking for the same shipment is refused. Address and payment changes still go through the bot.
- Return freight avoided is rescued parcels times ₹150 to ₹200, the range in the client brief. It is an estimate until the parcels are delivered.
- The CSV export leaves out names, phone numbers and addresses.
- Resolved: the customer's choice is saved in the TMS, returns included. Rescued: a new slot, address or online payment is saved. Rescue rate: rescued out of contacted. Time to resolve is the median from the first message.
- AI cost per rescue counts Gemini tokens at the prices in the settings, for all chats, not only the rescued ones. Hosting and staff time are not included.

## Eval endpoints
Built in `app/eval_api.py` with the same agent as real chats. Each test's TMS key stays in memory, so a test chat must be started again if the server restarts. Here STOP applies to one AWB, because sandbox shipments share phone numbers.

## Trade-offs
- Gemini's free tier may use prompts to improve Google products, and people may read them. We send only masked text, but a real rollout should use the paid tier.
- Model: Gemini 4 Hydrogen. Gemini 3.5 Flash-Lite gave the same results on our samples, about ten times cheaper and a little faster, so it is the one to switch to if cost or speed matters. Change it with `GEMINI_MODEL`.
- The AI understands, code decides. Replies are less varied, but the AI alone cannot book or promise anything.
- A change after a booking goes to a person. The TMS accepts a second booking, which could send the courier twice.
- After an address or payment change the bot also asks for a slot, because the TMS does not book one by itself.
- The city is taken from the NDR. If the new pincode is in another city, the customer has to notice it in the confirmation.
