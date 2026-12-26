# Dellivery NDR Rescue

An AI agent that contacts customers after a failed delivery, fixes the problem over chat, and writes the outcome back to the TMS.

**Live: https://ndr-rescue-06bk.onrender.com**

| Try | Where |
|---|---|
| Chat as a customer | [Home page](https://ndr-rescue-06bk.onrender.com): pick a problem and a language |
| Ops console | [/ops](https://ndr-rescue-06bk.onrender.com/ops): username `ops`, password `rescue-demo-2026` |
| Automated tests | `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` |

The agent speaks English, Hindi, Hinglish and Tamil. On the 300 sample conversations it reached the right outcome in 300, at about ₹0.55 of AI per rescued shipment. See [eval/RESULTS.md](eval/RESULTS.md) for what that does and does not prove.

More: [discovery note](docs/discovery.md) and [architecture](ARCHITECTURE.md).

## Setup
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
uvicorn app.main:app --reload --env-file .env
```
Open http://127.0.0.1:8000 and start a demo chat. Run it with one worker, because the rate limit and background jobs live inside the server process.

Settings are explained in `.env.example`. `TMS_API_KEY` comes from `POST /v1/sandbox/tenants` on the TMS sandbox, and `GEMINI_API_KEY` from Google AI Studio. Without a Gemini key the agent uses simple word rules.

Run the tests with `python -m pytest`, and the accuracy test with `python -m eval.run_eval path/to/sample_conversations.jsonl --gemini`. The sample file is in the pilot pack.

## Deploy
The server runs on Render and the database on Neon. Render's disk is wiped on restart, so SQLite is only for local use.

1. Create a Neon project in Singapore and copy its connection string.
2. In Render choose New > Blueprint and pick this repository. It reads `render.yaml`.
3. Fill in `TMS_API_KEY`, `GEMINI_API_KEY` and `DATABASE_URL` when Render asks.
4. A free Render server sleeps after 15 minutes without visitors. Let an uptime monitor open `/health` every 5 minutes, or use a paid plan.

`/health` does not touch the database. The background jobs also rest when no chat is active, so the free database can sleep.

## Feature status
| Feature | Status |
|---|---|
| M1 Discovery note | Done: [docs/discovery.md](docs/discovery.md) |
| M2 TMS integration | Done: retries, rate limit, pagination, one saved key per change |
| M3 Conversation agent | Done: five failure reasons, four languages, one reminder, then the team |
| M4 Write-back and timeline | Done: new slot, address, prepaid, return, opt-out |
| M5 Ops console | Done: live list, filters, takeover, booking by the team, metrics, graphs, CSV |
| M6 Safety | Done: masking before AI and in logs, no money promises, STOP |
| G1 Eval harness and cost | Done: [eval/RESULTS.md](eval/RESULTS.md) |
| G2 Settings per brand | Not built |
| Bonus: pincode check, Hindi and Tamil script | Done |
| Bonus: voice call | Not built |

**Checked on the live site, 26 Dec 2026, about 5 PM IST:** five chats, one each for a new slot, a corrected address, online payment, a return and STOP. Each result appeared once in the TMS sandbox.

Earlier that afternoon the sandbox answered 500 to every write we tried, with and without our app. When that happens, the agent tells the customer that saving takes longer and keeps the change. In live chats it retries later with the same key, so nothing is booked twice.

## Test logins
Ops console at `/ops`: username `ops`, password `rescue-demo-2026`. This is a public test login, because the console only holds sandbox data.

## AI usage log
| Date | Tool | Used for | Checked by me |
|---|---|---|---|
| 25 Dec 2026 | Claude Code | Reading the brief, plan, discovery note draft, TMS client, database, safety rules and agent, with their tests | Decided the scope and order of each step. Read the discovery note and the TMS retry and idempotency code. Ran all the tests myself. |
| 26 Dec 2026 | Claude Code | Eval endpoints, chat page, background jobs, ops console, accuracy test, deployment settings and docs | Set up Neon, Render and UptimeRobot myself. Opened the chat page and ops console and asked for design changes. |
| In the product | Google Gemini 4 Hydrogen | Understanding customer messages. It never writes to customers or to the TMS | Chose Gemini instead of Claude for the agent, picked Gemini 4 Hydrogen and reviewed the test results. |
