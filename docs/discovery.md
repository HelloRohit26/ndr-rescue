# Discovery note: Dellivery NDR Rescue

**Sources:** client brief, kick-off call, 2,000 sample NDR events, 300 sample conversations, TMS docs.

## Problem
About 18% of Dellivery's cash-on-delivery shipments fail on the first attempt (an NDR, non-delivery report). If the parcel goes back to the brand (RTO), it costs the brand ₹150–200 in freight. Customers are usually called after the parcel is already marked for return, so fixable failures become returns.

## Users
| User | Needs |
|---|---|
| Customer | A quick fix, in their own language, without repeated messages |
| NDR desk (40 people, led by Fatima) | See every conversation and take over when needed |
| Ops head (Ritu) | Number of shipments rescued and cost per rescue |
| TMS engineer (Karan) | No overload and no duplicate bookings |
| Courier | The correct slot and address on the next run |

Brands and Legal don't use the tool, but they set limits on promises and customer data.

## Today's process
1. A delivery fails and the TMS records an NDR.
2. The desk works through a spreadsheet and calls customers by hand.
3. They reach about 35% of customers, often too late.

What the sample events show:

| Failure reason | Share | Likely fix |
|---|---|---|
| Customer not reachable | 38% | New slot |
| Address issue | 23% | Corrected address and pincode |
| Future delivery requested | 14% | New slot |
| Customer refused | 13% | Confirm, then return |
| Cash not ready | 12% | Switch to prepaid |

- About 87% of failures have a reason that may be fixable. This is an upper limit, not a forecast.
- 31% of customers have no saved language, so the agent must detect it from the reply.

## Success metrics
| Metric | Today | Pilot target (4 weeks) |
|---|---|---|
| RTO rate on pilot brands | 31% | Below 24% |
| Re-attempt success | Not given | Above 70% |
| Median time to resolve | Not given | Under 2 hours |
| First message after failure | Not given | Within 30 minutes |
| Cost per rescued shipment | Not given | ₹10 or less |
| Duplicate bookings; messages after STOP | Not given | Zero |

**Definitions.** *Resolved*: the customer's choice is saved in the TMS, including a confirmed return. *Rescued*: a new slot, address fix or prepaid switch is saved. A rescue is only proven when the parcel is delivered, so we will report delivered rescues separately once that data is available.

**Week 1:** record the missing baselines, and check contact rate, reply rate, wrong write-backs and human takeovers every day.

## Scope
**In the pilot**
- Read NDRs from the TMS by polling, because the webhook sometimes drops events.
- Web chat in English, Hindi, Hinglish and Tamil.
- New slot, address correction with pincode check, prepaid switch, and confirmed return.
- Confirmation before every change, except STOP, which applies immediately.
- One reminder, then handover to the desk.
- Ops console with filters, conversation view, takeover, metrics and shipment timeline.

**Not in the pilot**
- Refunds, discounts or free delivery. The agent never offers these.
- Real WhatsApp messages. We use a web chat to prove the workflow first.
- Collecting payments. The TMS sends the payment link.
- Courier route planning or changes to the courier app.
- Voice calls and per-brand settings. These come later if the core is stable.

**Main trade-off:** we chose reliable write-backs over more channels, because one wrong booking hurts couriers and trust more than a missing feature.

## Risks
| Risk | How we reduce it |
|---|---|
| TMS saves a change but the response is lost, so a retry books twice | Save one idempotency key per change and reuse it on every retry |
| TMS errors and the limit of 30 requests a minute | Backoff and one shared request queue, with customer actions before polling |
| Agent misunderstands a date or address | Code checks dates and pincodes, and the customer confirms |
| Personal data reaches an AI provider | Mask phone numbers and addresses before AI calls and in logs |
| Agent promises a discount | Block such replies in code and test for them |
| Customer is messaged after STOP | Check opt-out before every message |
| Customer does not trust or answer the chat | Name the brand, send one reminder, then hand over |

## Assumptions to confirm with Dellivery
1. The sandbox books no delivery after an address or payment change, so the agent asks for a slot. Is that the same in production?
2. Does STOP apply to one shipment or to the customer across all brands? We assume all brands.
3. Can messages be sent at night, given the 30-minute target?
4. Half of the sample events are second attempts. How many attempts are allowed before a return?
