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
Open http://127.0.0.1:8000/health

## Feature status
| Feature | Status |
|---|---|
| M1 Discovery note | Draft, under review |
| M2 TMS integration | Client built, tested against a fake TMS and the live sandbox |
| M3 Conversation agent | Built, tested with Gemini, the backup word rules and the live sandbox; reminder pending |
| M4 Write-back and timeline | Agent saves outcomes to the TMS with a full timeline; tested on SQLite |
| M5 Ops console | Not started |
| M6 Safety | STOP, masking and promise rules, used by the agent |
| Eval endpoints | Built, tested through a real server with lost TMS answers. Set `EVAL_ENABLED=true` to turn them on |

## Test logins
To be added with the ops console.

## AI usage log
| Date | Tool | Used for | Checked by me |
|---|---|---|---|
| 25 Dec 2026 | Claude Code | Reading the brief, plan, folder skeleton, discovery note draft, TMS client, database, safety rules, agent and eval endpoints with their tests, checking Gemini on the sample chats | To fill in |
