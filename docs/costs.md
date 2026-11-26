# Cost per company tested

## 20-company test

| Item | Cost | Per company |
|---|---|---|
| Allo AI Receptionist add-on (answers and transcribes every callback) | €54 / month | €2.70 |
| Claude API (form mapping, submission checks, attribution, auto vs human) | ~$0.45 | ~$0.02 |
| **Total** | | **≈ €2.72 (~$3)** |

## Estimate at 5,000 companies

| Item | Cost / month | Per company | Rationale |
|---|---|---|---|
| Allo Business license + AI Receptionist | $90 | ~$0.02 | One seat and one AI Receptionist ($45 each) answer and transcribe every callback, with no minute limit; calls and texts are read through the API. |
| Claude API | ~$110 | ~$0.02 | Same cost per company as measured in the test. |
| Phone number pool | $1,000 | $0.20 | Callbacks must reach Allo numbers to be answered and transcribed. One number per 25 companies: the number called back and the prospect's first name (unique among those 25) identify the company, and each number makes only a few calls a day, which avoids spam flags. 200 numbers × $5 ¹. |
| AI voice calls | ~$565 | ~$0.11 | Replaces manual calls for phone-only companies and CAPTCHA sites (55% of companies in the test): at most ~2,750 calls × 1.6 min (average test call) × $0.125 / min ². |
| SMS | $24 one-time | < $0.01 | A text instead of a call for mobile numbers, and a closing message to every company. Texts to US numbers are included in Allo Business; only the carrier registration is paid ³. |
| Infrastructure | ~$100 | ~$0.02 | One server runs 10–20 browsers in parallel (~85 browser-hours for 5,000 sites), the database and the Allo webhooks ⁴; plus a domain for one email address per company. |
| **Total** | **~$1,900** | **≈ $0.38** | |

1. **Phone numbers:** Allo list price for an additional US number, $5 / month, with no limit on the number of numbers; each one can be routed to the AI Receptionist ([Allo](https://help.withallo.com/en/phone-numbers/buy-additional-numbers)).
2. **AI voice calls:** Allo answers calls but does not place AI calls, so a voice AI platform is needed. [Retell AI](https://www.retellai.com/pricing) list prices per minute: voice engine $0.055 + voice $0.015 + AI model $0.04 + US phone line $0.015 = $0.125, plus $0.005 per call dialed. Similar platforms (Bland AI, Vapi) charge $0.11–0.30 per minute. The 6 test calls averaged 1 min 35 s, live answers and voicemails included.
3. **SMS:** [Allo](https://www.withallo.com/pricing) includes outbound texts to US numbers in Business, up to 150 per number per day: 200 numbers easily cover ~6,000 texts (a closing message per company, plus first contacts to mobile numbers). US carriers require a one-time registration (10DLC): $24.
4. **Server:** [DigitalOcean](https://www.digitalocean.com/pricing/droplets) list price for 8 vCPU / 16 GB, $96 / month; each headless browser uses ~0.5–1 GB. Domain: ~$12 / year, with every address forwarded to one inbox.

*Assumptions: contacts spread over one month and responses collected within that month (each extra month adds ~$1,200 of subscriptions: Allo, numbers, server); list prices as of October 2026, monthly billing.*
