# Dellivery NDR Rescue

An AI agent that contacts customers after a failed delivery, fixes the problem over chat, and writes the outcome back to the TMS.

**Status: in progress. See the feature table below.**

## Setup
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --reload --env-file .env
```
Open http://127.0.0.1:8000 and start a demo chat. Run it with one worker, because the rate limit and background jobs live inside the server process.

## Feature status
| Feature | Status |
|---|---|
| M1 Discovery note | Draft, under review |
| M2 TMS integration | Client built, tested against a fake TMS and the live sandbox |
| M3 Conversation agent | Built, tested with Gemini, the backup word rules and the live sandbox. One reminder, then the team takes over |
| Customer chat page | Built, with quick reply buttons and dark mode. Open `/` to start a demo chat with a sandbox shipment |
| NDR polling | Built. `PILOT_LIMIT` caps how many chats it starts |
| M4 Write-back and timeline | Agent saves outcomes to the TMS with a full timeline; tested on SQLite |
| M5 Ops console | Built at `/ops`: live list, filters, conversation view, takeover, booking by the team, ready replies, metrics, graphs, CSV export, shipment timeline |
| M6 Safety | STOP, masking and promise rules, used by the agent |
| Eval endpoints | Built, tested through a real server with lost TMS answers. Set `EVAL_ENABLED=true` to turn them on |

## Test logins
Ops console at `/ops`: username `ops`, password from `OPS_PASSWORD` on the server. The public test password will be added here after deployment.

## AI usage log
| Date | Tool | Used for | Checked by me |
|---|---|---|---|
| 25 Dec 2026 | Claude Code | Reading the brief, plan, folder skeleton, discovery note draft, TMS client, database, safety rules, agent, eval endpoints, chat page, background jobs and ops console with their tests, checking Gemini on the sample chats | To fill in |
