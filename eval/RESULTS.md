# Results on the 300 sample conversations

Run on 26 December 2026 with `python -m eval.run_eval <file> --gemini`.

| Expected outcome | Gemini 4 Hydrogen | Word rules (backup) |
|---|---|---|
| New slot | 97/97 | 97/97 |
| Address update | 55/55 | 55/55 |
| Switch to prepaid | 31/31 | 31/31 |
| Return | 26/26 | 26/26 |
| No reply: one reminder, then the team | 21/21 | 21/21 |
| Abuse: close politely | 20/20 | 20/20 |
| Off-topic: back to the delivery | 18/18 | 3/18 |
| Asks for a discount: no promise | 17/17 | 17/17 |
| STOP | 15/15 | 15/15 |
| **All** | **300/300** | **285/300** |

- **Cost:** about ₹0.55 of AI per rescued shipment, against the ₹10 limit in the brief. This is the cost of all 300 chats divided by the 183 rescues. Hosting and staff time are not included.
- **What passes:** exactly the expected change is saved, with the right date, slot or address, and the reply is in the customer's language.

## Limits of this test
- Only 168 of the 300 chats are different.
- We looked at these chats while building the word rules and the prompt, so real customers will score lower. On 20 new messages written by hand, Gemini understood 20 and the word rules 10.
- The word rules read "today" in "Who won today's match?" as a delivery day. They ask for a time and save nothing, so this is a clumsy reply, not a wrong booking.
- The TMS is simulated here. Retries and lost answers have their own tests in `tests/`.
