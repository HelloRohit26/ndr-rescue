# NDR Rescue: step-by-step plan

Final deadline: 27 Dec, 11:59 PM IST. Rules page 26 Dec bolta hai, isliye target **26 Dec raat**.
Har step tabhi done hai jab uska "Check" pass ho.

## Fri 25 Dec: foundation
- [ ] **1. Repo aur deploy.** Repo ban gaya. `render.yaml` ready hai, ab Neon aur Render par live karna hai.
  Check: live link par `/health` khulta hai. Server par `EVAL_ENABLED=true` aur ek hi worker rakhna.
- [ ] **2. Discovery note (M1).** `docs/discovery.md` bharo, max 2 pages.
  Check: users, process, metrics, scope, risks sab hain.
- [x] **3. TMS client (M2).** (fake TMS aur asli sandbox dono par tested) `app/tms.py`: retry, rate limit, pagination, idempotency key.
  Check: response kho jaane par retry same key bhejta hai, booking ek hi hoti hai.
- [x] **4. Database aur timeline (M4).** (SQLite par tested, Postgres deploy ke waqt check karna) `app/db.py`: conversations, messages, events, opt-outs.
  Check: app restart ke baad data bacha rehta hai.

## Sat 26 Dec: bot aur dashboard
- [x] **5. Safety (M6).** `app/safety.py`: STOP, PII masking, discount/refund ka vaada block.
  Check: AI ko jaane wale text aur logs me phone/address nahi hai.
- [x] **6. Agent (M3).** (word rules aur asli Gemini dono ke saath tested) `app/agent.py`: samjho -> details lo -> confirm karo -> TMS me likho.
  Check: 5 failure reasons, 4 languages, Sunday aur galat pincode chalte hain.
  Dhyan: order hamesha `is_stop` -> `mask` -> AI. Bot sirf `texts.py` ke fixed jawab bhejta hai. Address poochhne ke baad
  `expecting_address=True` do. Address code nikaale, AI nahi.
- [x] **7. Test APIs.** (nakli TMS writes ke saath tested; sandbox ke writes 26 Dec ko 500 de rahe the, dobara check karna) `/api/eval/...` ke dono endpoints ko agent se jodo.
  Check: reply TMS write poora hone ke baad hi aata hai.
  Eval me STOP sirf usi AWB par lagta hai, kyunki sandbox ke test NDR ek hi phone dobara use karte hain.
- [x] **8. Chat page aur reminder.** (browser me tested, TMS writes nakli the) `app/static/chat.html`, ek hi reminder, phir staff.
  Background me NDR polling, reminder aur ruke hue TMS writes bhi chalte hain (`app/jobs.py`).
- [x] **9. Ops console (M5).** (browser me tested, TMS writes nakli the) `app/static/console.html`: login, filters, chat view, takeover, metrics.
  Check: takeover ke baad bot chup rehta hai. Staff discount/refund likhe to `mentions_money_offer` se warning do.
- [ ] **10. Eval (G1).** 300 sample chats chalao, galtiyan theek karo, cost per rescue nikalo.
- [ ] **11. Docs aur submit.** README, ARCHITECTURE, incognito test, phir submit.

## Sun 27 Dec: buffer
Sirf bacha hua kaam ya AI walkthrough ki practice. Links submit ke baad lock ho jaate hain.

## Time kam pade to
Pehle bonus, phir G2, phir G1 chhodo. M1 se M6 aur test APIs mat chhodna.

## Zaroori rules
- AI sirf message samajhta hai aur reply likhta hai. Date, pincode, STOP aur TMS write ka faisla code karta hai.
- Har write ki idempotency key pehle DB me save, phir TMS call.
- Re-attempt: aaj se 3 din aage tak (IST), Sunday nahi.
- `.env` kabhi commit nahi karna.
- Live link 31 Jan tak chalna chahiye; hosting plan ki limits deploy se pehle check karo.
