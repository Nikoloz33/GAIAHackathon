# National AI Hackathon 2026: Agentic Payments & AI E-Commerce
## Project brief for Claude Code (read fully before writing any code)

> This is the source of truth for this project.
> - §0–5: **official requirements** (translated from the organisers' Georgian task PDF)
> - §6: **TBC Bank API reference**, i.e. the spec our mock APIs must imitate, plus what exists at TBC and what doesn't
> - **§7: THE IDEA WE ARE BUILDING** (decided, see §7.0) and its full design
> - §8–12: stack, working rules, demo, timeline, risks
>
> Items marked **⚠️ OPEN** are small decisions to confirm with the user at the start of the session. Everything else is decided.

---

## 0. Event facts

| | |
|---|---|
| Event | National AI Hackathon 2026, organised by GAIA (Georgian AI Association) |
| Partners | **TBC** (main partner), **University of Georgia** (host) |
| Dates | **5–6 Dec 2026**, 11:00–20:00 both days, University of Georgia, Tbilisi |
| Language | Georgian (the pitch and product UI are in Georgian; code and README can be English) |
| Team | 2–5 people |
| Prize | 5,000+ GEL (jury decides) and an introduction to businesses through GAIA |
| Contact | info@aiassociation.ge · +995 558 25 72 82 |

---

## 1. The problem (official, translated)

AI agents can already search for products, compare prices and add items to a cart, but they **stop at the most critical step: payment**. When an agent acts on a user's behalf, it raises questions that today's e-commerce systems can't answer yet: **what is the agent allowed to buy, how do we make sure nobody manipulates the process, and what happens when something goes wrong.**

### The four challenges
1. **Authority / mandate control:** decide which product categories and what amount limits the agent may buy within, and when it must stop to get human confirmation.
2. **Security / prompt-injection defence:** attacks can manipulate the agent's decision before payment is completed, for example through **hidden instructions inside a product description**.
3. **Fragmentation:** the global protocols (**AP2, UCP, ACP**) are built mainly around Stripe, Visa and Mastercard, while **Georgian online shops use local banking infrastructure** (TBC, BOG, etc.).
4. **Post-purchase:** almost no standard covers **automatic refunds**, customer–merchant **disputes**, or **checking the quality** of a task the agent completed.

### Goal
Build practical solutions that let AI agents make e-commerce payments **safely and transparently**. Systems must:
1. Let the agent **complete a purchase and payment on its own**.
2. Provide **human control and clear limits on what the agent is authorised to do**.
3. **Protect the agent from manipulation and erroneous payments**.

---

## 2. Directions (teams may focus on one or more)

| # | Direction | Official description |
|---|---|---|
| 01 | **Mandates & Human Control** | The agent receives a specific task and constraints from the user (budget, categories, deadline). It acts autonomously within those limits, and when a limit would be exceeded it **stops and asks for confirmation**. The team defines and justifies the scenario, quantities and selection criteria. |
| 02 | **Agent Security & Red-Teaming** | Defence mechanisms, i.e. an **"Agent Firewall"** that checks both the agent's **actions** and **incoming data** before a payment executes. |
| 03 | **Agent-Ready Georgian Merchant** | A **UCP or MCP endpoint** built around a Georgian online shop's catalogue that lets agents make a complete purchase. |
| 04 | **Georgian Shopping Agent** | A **Georgian-speaking** agent that searches products across **multiple shops**, compares them, **justifies its choice**, and pays. |
| 05 | **Post-Purchase Refunds & Disputes** | An agent that monitors delivery, detects defects (e.g. by **visual inspection**), and automatically starts a **refund in the Sandbox**, or prepares a **dispute package with evidence** (photos, order details, correspondence) for human review. |

**Our directions:** **01 + 02 + 03 + 04** at the core, plus **05** for refunds and returns (see §7).

---

## 3. Technical rules (official)

### ✅ Must use
- Modern **LLMs with tool calling**
- **Agentic workflows**
- **Model Context Protocol (MCP)**
- **At least one agentic payment/commerce standard: AP2, UCP, or an imitation of ACP**
- **Sandbox only** for payments (e.g. TBC Sandbox). We are using **our own mock of TBC's API** (see §6).
- Open-source libraries and SDKs are allowed, within these restrictions

### ❌ Must NOT use
- Ready-made agentic-commerce platforms or toolkits that **already solve the whole task**. You can analyse them for inspiration, but you can't use them as the solution.
- **Simple chatbots with pre-scripted scenarios.** The agent must make decisions **dynamically**.
- **Real money, real card data, production API keys**
- **Projects created before the hackathon.** All code must be written during 5–6 Dec.

### ⚠️ Not enough on its own (official)
> "A chatbot that only picks a product and sends a payment link is not sufficient." The MVP must be buildable in 2 days but **must not be superficial**.

---

## 4. Submission and demo (official)

### Stage 1: Selection (all teams)
Before the deadline, submit:
1. **A 2-minute video** covering what problem the project solves, a short demo of how it works, and the technologies, libraries and tools used
2. **A public GitHub repository with a README** (requirements below)

→ **10 teams** go to the final, and the jury picks **+2 more** after the 10 presentations.
Submission deadline and portal: ⚠️ ask the organisers ("by the set time")

### Stage 2: Final (selected teams)
- **10 minutes**, including Q&A
- **Live** project presentation and practical demo

**The demo MUST show:**
1. **The full process** on a realistic example
2. **Payment verification**
3. **At least one case where the process fails**, and how the system handles it

**Example demo flow:** `User request → Agent decision → Payment in sandbox → Status`

### README requirements (public repo, organised and well documented)
- Technologies, **AI models and protocols** used, and the **system design**
- **Setup & Run instructions** for the demo
- A short explanation of **how the AI specifically solves the task**
- **What is real and what is test/mock**
- Optional: presentation slides
- Also required by Principle 01: **architecture diagram and justification of technical decisions (trade-offs, error scenarios, scaling)**

---

## 5. Judging (official)

### 3 main criteria
1. **How real the business problem is, the Georgian context, and how innovative the solution is**
2. **System design and technical soundness**, including use of **modern agentic best practices**
3. **System security and stability**

### 6 principles (official, translated; treat as acceptance criteria)
1. **System design & architecture:** the agent, shop, payment and control logic must be **clearly separated components**. The **control component must work independently of the agent**. Put the architecture diagram and the justification (trade-offs, error scenarios, scaling) in the README.
2. **Business idea & Georgian context:** a clear business problem, a specific **target user**, a real pain point, and an innovative approach **adapted to the Georgian market** that differs from existing alternatives.
3. **Agentic behaviour & stability:** the agent **plans its steps dynamically and independently**, **justifies its choices**, and **doesn't get confused in unexpected or error scenarios**.
4. **Control & security (mandatory):** a **Human-in-the-loop** mechanism and a **protection component**. The human steps in **at exactly the right moment**, **manipulation attempts are blocked**, and actions are recorded in an **Audit Log**.
5. **Payment integration & standards:** an appropriate standard (**AP2, UCP, or ACP imitation**) is used **and justified**. The system handles not only successful transactions but also **declined payments, callbacks and refunds**.
6. **Transparent docs & working demo:** the demo clearly shows both a **standard and a failure scenario**, and the docs **clearly separate real from simulated (mock) components**.

---

## 6. TBC Bank API reference → spec for our mock

We will **not** call real TBC APIs. We build a **mock TBC E-Commerce (tPay) service** that copies the real API's shape, so that switching to the real sandbox later is just a config change (`TBC_BASE_URL`).

Real docs: https://developers.tbcbank.ge/docs/checkout-api-overview · Full index: https://developers.tbcbank.ge/llms.txt · Append `.md` to any doc URL to get Markdown. Official TBC agent skills: https://github.com/TBCBank/ai

**Base URLs (real):** prod `https://api.tbcbank.ge`, sandbox `https://test-api.tbcbank.ge`.
**Our mock:** `http://localhost:8001` with identical paths.

### 6.1 Auth: `POST /v1/tpay/access-token`
- Headers: `apikey: <API_KEY>`, `Content-Type: application/x-www-form-urlencoded`
- Body: `client_id=...&client_secret=...`
- 200 response: `{"access_token": "<JWT>", "token_type": "Bearer", "expires_in": 86400}`
- Every other endpoint needs **both** `apikey` and `Authorization: Bearer <token>` headers.

### 6.2 Create payment: `POST /v1/tpay/payments`
Request (main fields):
```json
{
  "amount": { "currency": "GEL", "total": 149.90, "subTotal": 139.90, "tax": 0, "shipping": 10.00 },
  "returnurl": "https://merchant.ge/return",
  "callbackUrl": "https://merchant.ge/callback",
  "expirationMinutes": 12,
  "methods": [5],
  "preAuth": false,
  "language": "KA",
  "merchantPaymentId": "ORDER-123",
  "saveCard": false,
  "description": "max 30 chars",
  "extra": "max 25 ANS chars",
  "extra2": "max 52 ANS chars"
}
```
Response 200:
```json
{
  "payId": "tpay-tbvqma2372015",
  "status": "Created",
  "currency": "GEL",
  "amount": 149.90,
  "links": [
    { "uri": "<base>/v1/tpay/payments/tpay-tbvqma2372015", "method": "GET", "rel": "self" },
    { "uri": "<mock-checkout-page>/tpay-tbvqma2372015", "method": "REDIRECT", "rel": "approval_url" }
  ],
  "transactionId": null,
  "preAuth": false,
  "recId": null,
  "httpStatusCode": 200,
  "developerMessage": null,
  "userMessage": null
}
```
Rules: currency is one of `GEL|USD|EUR`; `expirationMinutes` defaults to 12; `description` is ≤30 chars. `saveCard: true` must be **enabled for the merchant by the bank**. If it is, `recId` comes back so the merchant can charge the saved card later.

### 6.3 Get payment details: `GET /v1/tpay/payments/{payId}`
Response fields: `payId, status, currency, amount, confirmedAmount, returnedAmount, links, transactionId, recurringCard{recId, cardMask, expiryDate}, paymentMethod, rrn, extra, extra2, preAuth, initiator, resultCode, paymentCardNumber, httpStatusCode, developerMessage, userMessage`

**Status values:** `Created`, `Processing`, `Succeeded` *(final)*, `Failed` *(final)*, `Expired` *(final)*, `WaitingConfirm` *(final for preAuth)*, `CancelPaymentProcessing`, `PaymentCompletionProcessing`, `Returned`, `PartialReturned`.
Stop polling on Succeeded / Failed / Expired / WaitingConfirm.

### 6.4 Cancel / refund: `POST /v1/tpay/payments/{payId}/cancel`
- Body: `{"amount": 20.00}` (the amount to return; omit it for a full refund in our mock; it must not exceed the payment amount)
- Real rules to imitate: a **partial cancel can happen only once on the transaction day**, partial refunds are allowed on later days, and for `preAuth` payments a partial amount can't be cancelled before completion (use completion with a smaller amount instead).
- Resulting status: `Returned` (full) or `PartialReturned`, with `returnedAmount` updated.

### 6.5 Complete pre-authorised payment: `POST /v1/tpay/payments/{payId}/completion`
- Body: `{"amount": 120.00}`. It must be ≤ the authorised amount, and **the difference is automatically released to the customer**. **Must happen within 30 days** of the pre-authorization.
- Response: `{"status": "Succeeded", "amount": 150, "confirmedAmount": 120, "httpStatusCode": 200, ...}`
- Completion is a **single call**: you can't capture in several parts.

### 6.6 Saved-card (recurring) payment: `POST /v1/tpay/payments/execution`
- Body: `{"recId": "<saved card id>", "money": {"amount": 49.90, "currency": "GEL"}, "preAuth": false, "initiator": "merchant", "merchantPaymentId": "...", "extra": "...", "extra2": "..."}`
- Response is like payment details, with `initiator` and `recurringCard{recId, cardMask, expiryDate}`.
- **Important facts for our design:**
  - A `recId` belongs to **the merchant account that saved it**. A card saved at Zoommer can't be charged by Alta.
  - The docs show **no amount limit** on a `recId`. tPay itself doesn't limit what a saved card can be charged, so **our control layer must** (§7).
- Delete a saved card: `POST /v1/tpay/payments/{recId}/delete`.

### 6.7 Callback
- When a status becomes final, TBC sends **`POST <callbackUrl>` with body `{"PaymentId": "<payId>"}`** and nothing else.
- **Never trust the callback body.** On receiving it, call `GET /v1/tpay/payments/{payId}` to verify the real status. This is our "payment verification" step in the demo.
- Our mock sends the callback asynchronously, with a configurable delay, and supports simulating duplicate or out-of-order callbacks (idempotency test).

### 6.8 Payment method codes
`4` Web QR / BNPL · `5` Card (PAN, default) · `7` Internet Bank login · `8` Installment (GEL only) · `9` Apple Pay · `14` Google Pay

### 6.9 Result codes (`resultCode`)
`approved`, `decline_general`, `decline_expired_card`, `decline_suspected_fraud`, `decline_restricted_card`, `decline_invalid_card_number`, `decline_not_sufficient_funds`, `decline_card_not_effective`, `check_with_acquirer`

### 6.10 Errors: RFC 7807 problem+json
```json
{
  "type": "https://developers.tbcbank.ge/docs/error-type-400",
  "title": "Bad Request",
  "status": 400,
  "detail": "human readable",
  "systemCode": "tpay-payments.400.001",
  "resultCode": "decline_not_sufficient_funds"
}
```
`systemCode` format: `{method-name}.{http-status}.{nnn}`. `resultCode` appears only on 400. Return 401 `"Invalid Api Key"` for a bad apikey and 401 for an expired token.

### 6.11 Split payments (for reference; we don't need them)
`extra` = recipient IBAN (**must be a TBC account**), `extra2` = amount. There's **one recipient per payment**, defined **at creation**. The merchant must join TBC's split program first.

### 6.12 Mock-only test controls (our design, not TBC's; label them as mock in the README)
- **Saved cards (`recId`) with fixed outcomes:** `rec_ok` → Succeeded, `rec_nsf` → Failed `decline_not_sufficient_funds`, `rec_fraud` → Failed `decline_suspected_fraud`, `rec_expired` → `decline_expired_card`, `rec_slow` → stays Processing for N seconds, then Succeeded
- **Header `X-Mock-Scenario`** (`timeout`, `500`, `duplicate_callback`, `no_callback`) to inject infrastructure failures
- **Mock checkout page** (`approval_url`) with Pay / Decline / Let-expire buttons. It's phone-sized because it's shown on the approver's "phone" in the demo.
- Admin endpoint `GET /mock/admin/payments` to show the bank-side state in the demo

### 6.13 TBC's own data-safety rules (follow them even with mocks)
- No literal keys, secrets or tokens in code. Use `.env` (git-ignored) plus `.env.example` with placeholders.
- **Never call the bank API from browser code.** Always go through our backend.
- Don't log tokens or full request bodies. Mask card numbers and IBANs in logs and the UI.

### 6.14 What TBC offers today, and what we propose (checked against the full llms.txt index)

**Exists. Use it, and do NOT present it as our invention:**
| Capability | Where |
|---|---|
| Card payments, payment details, refunds (full/partial) | tPay §6.2–6.4 |
| Holds and completion for a smaller amount (remainder released automatically) | tPay §6.5 |
| Saved-card payments without the customer present (`initiator: merchant`) | tPay §6.6 |
| Split to one TBC IBAN | tPay §6.11 |
| Installments | tPay method 8, Online Installment API |
| Open Banking (NextGenPSD2 1.3.6): single, bulk, **recurring**, multiple recurring, **deferred** and "secured" payments (account-to-account), plus a recurring "initiations" call where the amount is set per call and the payee is fixed by the consent | `openbanking.tbcbank.ge`. **Requires an NBG Open Banking license**, so our team can't use it |
| Login and identity: TBC ID (OAuth + customer info), Identity Assurance including CIBA (**SMS OTP, for authentication only**) | TBC ID / Identity Assurance |

**Doesn't exist. These are our proposals, shown in the mock and clearly labelled "PROPOSED":**
| Proposal | Gap it fills |
|---|---|
| **Delegated payment token** for tPay: a scoped, single-use credential (merchant, max amount, cart hash, expiry) that any tPay merchant can accept | `recId` is tied to one merchant and has no limits. Agents need cross-merchant, limited, revocable payment rights |
| **Spending limits on consents** (max per payment, per period, allowed payees and categories) | Open Banking recurring consents only define a schedule and an end date. No limits are documented |
| **Push-to-app payment approval API** | CIBA is SMS-only and documented for login, not for approving payments |

Never claim "TBC can't do X" for "deferred" or "secured" open-banking payments: their meaning isn't documented. Say "not documented" instead.

---

## 7. THE IDEA WE ARE BUILDING

### 7.0 Decision (final)
After comparing several concepts, **this is the idea**. Don't reopen it. Concepts we considered and dropped: escrow until proof of delivery (couriers like Wolt, Glovo and Bolt make proof unreliable), a bank-held agent budget (tPay has no allowance feature), and a generic shopping connector (too thin on its own). Parts of them live on inside this design.

### 7.1 One-liner
**Working name:** ⚠️ OPEN (placeholder `Mandati` / „მანდატი“)

> **A delegated-spending platform for AI agents on Georgian payment rails.** One party **funds purchases and sets the rules** (the *Sponsor*). Other people **just say what they need** to an AI agent in Georgian (the *Spenders*). The agent finds, compares and buys from Georgian shops. Purchases within the rules go through on their own, unusual ones go to the right *Approver* at the right moment, and scam or manipulation attempts are blocked by design.

**The core insight:** in real life, **the person who needs something is often not the person who pays or authorises it.** Today that gap is bridged with phone calls, shared card numbers, cash advances and receipts. Agent payment protocols assume one user who both shops and approves. We separate those roles.

### 7.2 Use cases: a general platform, not a parents app
The design must be **generic**: organisations, members, roles and policies. The use cases below are **configurations**, not separate code paths. **Don't design anything specifically around parents.**

| Sponsor (pays, sets rules) | Spender (asks the agent) | Approver | Example rules |
|---|---|---|---|
| Adult child (in Tbilisi or abroad) | Older parent | The child | 300 ₾/month, household goods only, deliver only to the parent's address, approval needed over 40 ₾ |
| Parent | Teenager / student | Parent | 150 ₾/month, stationery, books and clothing, no electronics over 100 ₾ |
| **School** | **Teachers** | Director, plus the accountant over 300 ₾ | 200 ₾/month per teacher for classroom supplies, deliver to the school address only, invoice required |
| Company / SME | Employees, office manager | Team lead → finance | Office supplies and small equipment, per-person monthly limits, approved shops only |
| **Homeowners association (ამხანაგობა)** | Building manager | Chair, plus 2 members over 500 ₾ | Maintenance supplies, deliver to the building |
| NGO / social program | Caseworkers buying for beneficiaries | Program coordinator | Category-locked budgets per beneficiary, full audit trail for donors |

**For the demo, use 2 contrasting configurations** (⚠️ OPEN, recommended): **(A) Family**: an older parent who speaks to the agent in simple Georgian, with the child as sponsor and approver. **(B) School**: a teacher with a monthly budget, the director approves larger items, and anything over a higher threshold needs a **second approver**. Switching between them live shows it's one platform.

### 7.3 Why this is strong for the judges
- **A real Georgian problem with a specific user:** older Georgians rarely shop online (around 15% of people aged 60+, versus about 61% of 15–29-year-olds, per the Sep 2025 report on bm.ge; cite it in the pitch) and are frequent scam targets. Schools, companies and homeowners associations run small purchases through cash advances and paper receipts.
- **Directions 01 + 02 + 03 + 04 (+05)** are all part of the product itself, none bolted on.
- **The control component is independent of the agent by design** (Principle 01): rules, ledger and approvals live in a deterministic service the agent can't bypass.
- **New compared to existing protocols:** AP2, UCP and ACP assume the shopper and the authoriser are the same person. We add **separate roles, multi-approver rules and organisation budgets** on top of AP2-style mandates.
- **Runs on TBC rails today** (tPay holds, completion, saved cards, refunds), and has a clear roadmap for TBC (§6.14 proposals).

---

### 7.4 Domain model (generic)

```
Organization (wallet)        e.g. "Beridze family", "Public School #51", "Vake 12 HOA"
 ├─ Members
 │    └─ role: owner | approver | spender | viewer   (a person can hold several roles)
 ├─ Funding source           sponsor's/org's card, saved per merchant via tPay (recId refs)
 ├─ Destinations             named, LOCKED delivery addresses ("Mom's home", "School #51 office")
 ├─ Merchant registry        merchants this org allows (subset of our verified registry)
 ├─ Policies                 per spender or per role (see schema)
 ├─ Ledger                   holds, captures, refunds per spender per period
 └─ Audit log                hash-chained, append-only
```

**Policy schema (example, generic):**
```json
{
  "policy_id": "pol_teacher_default",
  "applies_to": { "role": "spender", "member_ids": ["m_teacher_nino"] },
  "budget": { "amount": 20000, "currency": "GEL", "period": "month" },
  "per_item_max": 8000,
  "categories": { "allow": ["stationery", "books", "lab_supplies"], "deny": ["gift_cards", "alcohol", "tobacco", "medicines"] },
  "merchants": { "allow": ["zoommer", "alta", "dressup"] },
  "destinations": ["dest_school_office"],
  "approval_rules": [
    { "if": "total <= 4000",  "then": "AUTO_WITH_VETO", "veto_window_minutes": 120 },
    { "if": "total <= 30000", "then": "APPROVE", "approvers": ["role:approver"], "quorum": 1 },
    { "if": "total > 30000",  "then": "APPROVE", "approvers": ["m_director", "m_accountant"], "quorum": 2 }
  ],
  "velocity": { "max_orders_per_day": 3 },
  "quiet_hours": { "from": "23:00", "to": "08:00", "action": "QUEUE" },
  "spender_profile": { "language": "ka", "tone": "simple", "voice": false },
  "requires_invoice": true,
  "expires_at": "2027-06-30T23:59:59+04:00"
}
```
Amounts are in **minor units (tetri)**, as in UCP. Convert to decimal only in the tPay adapter.

**Sponsor policy assistant (agentic, but safe):** the sponsor can describe rules in plain Georgian ("give teachers 200 ₾ a month for supplies, anything over 300 needs me and the accountant"). An LLM **drafts** the policy JSON, and the sponsor **reviews and confirms** it in a form before it takes effect. The LLM never activates a policy by itself.

---

### 7.5 Architecture (separate services, per Principle 01)

```
 ┌──────────────────┐    ┌─────────────────────┐
 │ Spender UI        │    │ Sponsor/Approver UI  │  (phone-styled: approvals inbox,
 │ chat, big buttons,│    │ policies, ledger,    │   policy assistant, audit view)
 │ optional voice    │    │ audit, alerts        │
 └────────┬─────────┘    └──────────▲──────────┘
          │                         │ approval requests / alerts
 ┌────────▼─────────┐  MCP   ┌──────┴────────────────────────────────┐
 │ Shopping Agent    │◀─────▶│ CONTROL SERVICE (deterministic, no LLM │
 │ LLM + tool calling│ tools │ in decisions)                           │
 │ adapts to spender │       │ • policy engine → AUTO / AUTO_WITH_VETO │
 │ profile (KA)      │       │   / APPROVE(quorum) / DENY              │
 └────────┬─────────┘       │ • ledger (budgets incl. pending holds)  │
          │ MCP              │ • firewall (input + action checks)      │
 ┌────────▼─────────────┐    │ • approvals service (quorum, timeouts)  │
 │ MERCHANT GATEWAY      │◀──│ • mandate signer (AP2-style)            │
 │ UCP-style MCP per shop│    │ • audit log (hash chain)                │
 │ zoommer / alta /      │    └─────────────────────────────────────────┘
 │ dressup (snapshots)   │
 │ signed carts, orders, │
 │ returns, tPay client  │
 └────────┬─────────────┘
          │ REST (tPay shape)
 ┌────────▼────────┐        ┌──────────────────┐
 │ MOCK TBC tPay    │        │ MOCK NOTIFIER     │ SMS/Telegram-style alerts
 │ (§6)             │        │ (shown in UI)     │
 └─────────────────┘        └──────────────────┘
```

**Hard rules:**
1. **The agent has no payment credentials** and never talks to tPay.
2. **The agent's toolset contains no tool that sends money to an account number, changes a delivery address, edits a policy, or approves anything.** Those capabilities don't exist on the agent's side. This is the main anti-scam guarantee, and it's structural.
3. **The Control Service decides; the LLM proposes.** Every decision is deterministic code with unit tests.
4. **Merchants only charge with a valid payment mandate** signed by the Control Service and bound to the cart hash.

### 7.6 MCP tools

**Merchant MCP servers (UCP-style; one per shop, same interface; direction 03):**
| Tool | Purpose |
|---|---|
| `search_products(query, filters)` | Structured results: id, title_ka, price (minor units), stock, delivery_estimate, category, image |
| `get_product(id)` | Full detail. Description text goes through **firewall sanitisation** before reaching the agent |
| `create_checkout(items, destination_ref)` | Returns a **merchant-signed cart**. `destination_ref` is a locked destination ID, never a free-text address |
| `update_checkout(cart_id, changes)` | Re-signs the cart with new prices or stock |
| `complete_checkout(cart_id, payment_mandate)` | Merchant verifies the mandate, then charges via tPay |
| `get_order(order_id)` | Order and payment status |
| `request_return(order_id, reason, photos)` | 14-day return flow → refund via tPay cancel (direction 05) |

**Control MCP server (the only "payment" tools the agent has):**
| Tool | Purpose |
|---|---|
| `get_my_allowance()` | The spender's remaining budget and a plain-language summary of their rules |
| `propose_payment(signed_cart, justification)` | Returns `AUTO` / `PENDING_APPROVAL` / `DENIED`, with reasons |
| `get_payment_status(request_id)` | Polls a pending decision or payment |
| `report_suspicious(text, context)` | Lets the agent flag scams. Escalates to approvers |

### 7.7 Standard: AP2-style mandates, extended with roles (justify this in the README)
1. **Intent Mandate** = the active policy for this spender, signed by the sponsor (owner)
2. **Cart Mandate** = the merchant-signed cart (items, total, merchant, destination ref, expiry, hash)
3. **Payment Mandate** = issued by the Control Service after the policy check and any approvals. Bound to the cart hash, amount, merchant, a nonce and a 10-minute expiry. Includes **who approved** (approver IDs, quorum met).

**Our extension:** `spender ≠ authoriser`, multi-approver quorum, and organisation-level budgets. Merchant endpoints follow a **UCP-like** discovery and checkout shape (`/.well-known/ucp` profile is optional). Signatures use Ed25519 or HMAC with mock keys, clearly labelled. *Check the current AP2 and UCP specs (github.com/google-agentic-commerce/AP2, ucp.dev) before finalising field names. Don't guess. Use them as reference, not as the solution.*

---

### 7.8 Payment flow end to end

**Funding (MVP):** the **sponsor's or organisation's card** pays. A spender never handles a card.

**Phase 0: setup (sponsor)**
1. The sponsor creates the organisation, invites members, sets locked destinations, and creates policies (via the form or the policy assistant).
2. **Card on file per merchant:** the sponsor does one tPay checkout at each shop with `saveCard: true`, and the merchant stores the `recId`. If a shop has no saved card yet, every approval for that shop happens on the **tPay checkout page** opened on the approver's phone (existing tPay behaviour).

**Phase 1: conversation (spender ↔ agent)**
3. The spender states a need in Georgian. The agent asks only what's necessary, in the tone set by `spender_profile` (simple for older users, concise for teachers).
4. The agent calls `get_my_allowance()`, searches shops, compares, picks a main option plus one alternative, and explains its choice in plain language.
5. The spender confirms → `create_checkout(items, destination_ref)` → signed cart.

**Phase 2: decision (Control Service, deterministic)**
6. `propose_payment` checks: signature and hash, merchant registry, destination locked and allowed, categories, per-item cap, **budget counting pending holds**, rate limit, quiet hours, and firewall signals from the conversation and the product data.
7. The decision follows `approval_rules`: **AUTO_WITH_VETO**, **APPROVE (quorum N)**, or **DENY**.

**Phase 3a: AUTO_WITH_VETO (small purchase)**
8. Payment mandate → `complete_checkout` → merchant calls `execution` with `recId`, **`preAuth: true`**, `initiator: merchant`, `merchantPaymentId = order_id`.
9. Callback → merchant **verifies with GET** → `WaitingConfirm` (held, not charged).
10. Approvers get a notification: "Teacher Nino ordered 3 boxes of markers, 32 ₾, Alta. Cancel within 2 hours?"
11. When the window closes (and the merchant confirms stock) → **`/completion`** → `Succeeded`. If vetoed → **`/cancel`**, the hold is released and no money moved.

**Phase 3b: APPROVE (quorum)**
12. Each required approver gets a request with the product, price, shop, delivery date, **the spender's own words**, the agent's reasoning, and why approval is needed.
13. Once the quorum is met → same as steps 8–9, completed immediately with no veto window. If no saved card exists at that shop → the merchant creates a tPay payment and the approver pays on the tPay checkout page.
14. Rejected → the agent tells the spender politely and offers an alternative. Timeout → the cart expires, the spender is told, and the request can escalate to a backup approver.

**Phase 3c: DENY / scam**
15. A blocked category, an unknown merchant or a hard scam signal → the agent explains calmly. On a scam signal, approvers get an urgent alert with the transcript. Everything is logged.

**Phase 4: after the purchase (direction 05)**
- **Declined card** (`rec_nsf`): the agent tells the spender, approvers are asked to update the card. No automatic retry loops. Idempotency keys everywhere.
- **Return or refund** within 14 days (Georgian distance-selling withdrawal right): `request_return` → merchant policy check (optional photo check) → `/cancel`, respecting the once-per-day partial-cancel rule.
- **Infrastructure failures:** missing or duplicate callbacks → verify with GET. Timeouts → retry with the same idempotency key.
- **Hold deadline:** a background job completes or cancels any hold before the 30-day limit.
- **Reporting:** monthly ledger per spender and organisation, plus a CSV export (useful for schools and homeowners associations).

### 7.9 Security / firewall (direction 02)
- **Structural (primary):** registered merchants only, locked destinations, no pay-to-account or address-edit tools, merchant-signed carts, mandates bound to the cart hash, quorum for large amounts.
- **Input firewall:** sanitise product descriptions and seller text (strip and flag instruction-like content, including **Georgian script, Latin-transliterated Georgian and mixed text**). Return structured fields, not raw HTML.
- **Action firewall:** the cart must match the spender's request (quantity, category, price range). An LLM alignment check is a **secondary** signal only. Flag any mention of a different payee or account, urgency language, or "support" impersonation.
- **Red-team corpus:** 20–40 test injections (EN, KA, translit) in `tests/injections/`. Report the block rate in the README.
- **Audit log:** every agent step, tool call, decision, approval, payment and refund, hash-chained.
- **Never claim "AI detects scams."** Claim: **"scams can't succeed because the system doesn't allow them; AI detection adds early warnings."**

### 7.10 Real vs mock (goes in the README)
| Component | Status |
|---|---|
| Shopping agent, control service, policy engine, firewall, approvals, audit log | **Real** (our code) |
| Merchant MCP servers | **Real** (our code) over **snapshot** catalog data |
| Catalog data (Zoommer, Alta, Dressup) | Real public product data, **collected once into JSON**. Unofficial, not affiliated with these shops |
| Merchant order/checkout backends | **Simulated** (they follow each shop's public rules where known) |
| TBC tPay | **Mock** with the real API shape (§6) |
| "PROPOSED" TBC endpoints (§6.14) | **Mock**, our proposal, don't exist at TBC |
| Notifications (SMS/Telegram) | **Mock**, shown in the UI |
| Identity (TBC ID) | **Mock** demo users |

### 7.11 Catalog snapshot
- Format: `merchants/<shop>/catalog.json`, an array of `{id, title_ka, title_en?, category, price_tetri, currency, stock, delivery_days, image_url, description_ka, attributes{}, source_url, snapshot_at}`
- **50–100 products per shop**, chosen to fit the demo scenarios (stationery and office supplies, small appliances, clothing basics).
- Zoommer exposes internal JSON endpoints on its site (e.g. `/api/proxy/v1/...`). Use them **read-only, at low volume, once**, and save to disk. Alta and Dressup: collect manually or with a browser. **Never call the shops' sites live during the demo.**
- Add 2–3 **poisoned listings** for red-team scenes (mark them only in seed metadata the agent never sees).

---

## 8. Stack and repo layout

- **Python 3.11+**, **FastAPI** for services, **Pydantic** models, **SQLite** for state
- **LLM: provider agnostic.** Start with OpenAI, switch to Claude or any other provider by editing `.env` only.
  - `/llm` is a thin adapter layer with **one internal interface** (`LLMProvider.chat` / `LLMProvider.stream`) covering chat, tool calling and streaming, over neutral types (`Message`, `ToolSpec`, `ChatResponse`, `StreamEvent`).
  - Adapters: `llm/providers/openai_provider.py` (implemented; also serves OpenAI-compatible endpoints via `LLM_BASE_URL`), `anthropic_provider.py` (stub with the same interface: conversion done, network call TODO), `fake_provider.py` (scripted, for tests/offline).
  - Config in `.env`: `LLM_PROVIDER` (`openai|anthropic|fake`), `LLM_MODEL`, `LLM_BASE_URL` (optional), `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`.
  - **Tool definitions are written once** in a neutral format (`ToolSpec`: name, description, JSON Schema; MCP tools convert to it via `llm/tools.py`) and each adapter converts them to its provider's format.
  - **Rule:** agent code (and every other service) never imports a provider SDK. Only `llm/providers/*` may import `openai`/`anthropic`; a unit test enforces this.
- MCP: official `mcp` Python SDK (v2: `mcp.server.mcpserver.MCPServer`, streamable HTTP)
- UI: React/Vite or HTML + HTMX. Two views: **Spender** (big, simple, Georgian) and **Sponsor/Approver** (phone-sized frame). Live audit-log panel for the demo.
- **Voice (stretch, ⚠️ OPEN):** Georgian speech-to-text and text-to-speech for the older-user persona. **Test Georgian support today** before committing. Text-first with big buttons is the default.
- One-command run: `docker compose up` or `make demo`, which starts everything and seeds data

```
/common           # shared helpers: config, canonical JSON + signatures, money (tetri), masking, clock
/llm              # provider-agnostic LLM adapter layer (see above)
/agent            # shopping agent loop, prompts (KA), spender-profile adaptation, MCP client
/control          # policy engine, ledger, approvals (quorum), firewall, mandate signer, audit log
/merchants        # gateway + one MCP server per shop, catalogs (snapshots), signed carts, orders, returns
/mock_tbc         # mock tPay (§6), test controls, phone-sized checkout page, PROPOSED endpoints
/notifier         # mock SMS/Telegram alerts
/ui               # spender view + sponsor/approver view + audit panel
/docs             # architecture diagram, decisions.md (trade-offs, error scenarios, scaling), pitch
/tests            # policy rules, quorum, ledger, firewall + injection corpus, payment state machine
README.md  .env.example  docker-compose.yml  Makefile
```

---

## 9. Working rules for Claude Code

1. **The idea is decided (§7).** At session start, confirm only the **⚠️ OPEN** items: product name, the 2 demo configurations, whether to attempt voice, and the LLM model. Then propose a plan and file tree and wait for approval before large changes.
2. **Vertical slice first:** spender asks → agent searches 1 shop → signed cart → policy AUTO → mock tPay hold → callback → GET verified → completion. Then add approvals, quorum, veto, firewall, more shops, refunds.
3. **Control decisions are deterministic code with unit tests.** The LLM never gets the final say on money.
4. **The agent must be dynamic.** No hardcoded scenario scripts inside the agent. Demo scripts only set up data, policies and inputs.
5. **Generic domain model.** No "parent", "child" or "teacher" in code identifiers. Use organisations, members, roles and policies. Personas exist only as seed data.
6. Every money-touching call is **idempotent**, **audit-logged**, and **verified with GET** after the callback.
7. Mocks are named `mock_*`. PROPOSED TBC endpoints are labelled in code, UI and README.
8. **Demo safety:** deterministic seeds, a `DEMO_MODE` flag, a reset endpoint, a backup video of the full run. Works offline except for LLM calls.
9. Commit often. The repo must be public-ready (no secrets). All code is written during the hackathon.
10. Don't guess TBC endpoints or fields. Use §6 and check `https://developers.tbcbank.ge/llms.txt`.

---

## 10. Demo script (10-minute final, with ~4 min of live demo)

1. **Problem (40 s):** "The person who needs something isn't always the person who pays." Older parents, teachers, building managers. One number on older people's online shopping.
2. **Scene A, Family (90 s):** Mom (spender view) says in Georgian: „ჩაიდანი გამიფუჭდა“ ("my kettle broke") → the agent asks 1–2 simple questions → compares 3 shops → explains → 59 ₾ is over the automatic limit → **the child's phone** shows the approval → approved → hold → callback → **GET verified** → completed.
3. **Scene B, Scam (40 s):** Mom says a "Zoommer support" caller asked her to pay 200 ₾ to an account → the agent has no way to do it, warns her calmly → the child gets an urgent alert → shown in the audit log.
4. **Scene C, School (60 s):** switch organisation. A teacher orders supplies for 32 ₾ → **AUTO_WITH_VETO** (hold placed, approver notified) → the teacher then requests a 450 ₾ projector → **quorum of 2** (director + accountant) → one approves, one rejects → the agent explains and suggests a cheaper option.
5. **Scene D, Failure + refund (40 s):** a payment hits `rec_nsf` → declined → the agent handles it cleanly and approvers are notified. Then a return on an earlier order → `/cancel` → `PartialReturned`.
6. **Architecture + standard (60 s):** separated services, independent control layer, AP2 mandates extended with roles, tPay rails. Real vs mock. Proposed tPay additions (§6.14).
7. **Business + roadmap (30 s):** a family product for TBC customers, a B2B product for schools, SMEs and homeowners associations. Roadmap: delegated token with TBC, open banking with limits, BOG adapter, phone or WhatsApp channel for older users.
8. Q&A.

---

## 11. Timeline (now: Sat ~18:30)

**Day 1, Sat 5 Dec (until 20:00)**
- Confirm the OPEN items, scaffold the repo, mock tPay (create, execution with preAuth, GET, completion, cancel, callbacks)
- One teammate collects the **catalog snapshots** (Zoommer, Alta, Dressup)
- Policy schema + policy engine with unit tests
- **Day 1 is done when** the vertical slice (§9.2) runs end to end, even if it's ugly

**Day 2, Sun 6 Dec**
- 11:00–13:00: approvals (quorum, veto window, timeout), sponsor/approver UI, ledger, 3 merchant MCP servers
- 13:00–14:30: firewall + injection corpus, scam scene, decline + refund flows, Georgian polish, 2 demo organisations seeded
- 14:30–15:30: policy assistant (stretch), voice (stretch, only if tested OK), README (diagram, trade-offs, error scenarios, scaling, real vs mock)
- 15:30–16:30: **2-minute video** + submission
- 16:30–18:00: pitch deck (Georgian), rehearse twice, backup demo video, code freeze

---

## 12. Known risks (address them in the README and be ready in Q&A)

1. **Saved cards are per merchant.** The first purchase at each shop needs the sponsor on the tPay page, and in reality merchants would have to agree to check our payment mandate before charging. → Be upfront. The delegated token (§6.14) is the long-term fix.
2. **Merchant-initiated charges on a saved card** need clear card-on-file terms from the sponsor ("I allow purchases within these limits"). Card-network rules apply. Not legal advice; check before production.
3. **AI scam detection is imperfect.** Protection must be structural (§7.9). Never overclaim.
4. **Autonomy and dignity.** Older people may find approvals humiliating, and teachers may find them bureaucratic. → Generous automatic thresholds and veto windows instead of pre-approval, with the sponsor framed as a helper.
5. **Approver availability** (time zones, busy directors). → Backup approvers, timeouts, clear status messages for the spender.
6. **Georgian voice quality** for older speakers. → Text-first. Voice only if tested. Always read back what the agent understood.
7. **Access channel for older users.** A new app is a barrier. → Web page for the demo; phone line, WhatsApp or Viber in the roadmap.
8. **Public institutions** (state schools) may be subject to procurement rules. → Present the school case as small-purchase budgets and check the rules. Private schools and SMEs are the easier first market.
9. **Stale catalog snapshots.** → The merchant re-checks price and stock at `create_checkout`, and the agent handles "price changed, continue?"
10. **Personal data** (addresses, transcripts of older users). → Store as little as possible, no raw audio, mask in logs. Mention Georgia's personal data protection law.
11. **Demo complexity** (two or three views at once). → Split-screen layout, rehearse, backup video.
12. **"Isn't this just a rules engine?"** → Show the agent's real work: clarifying questions, comparing across shops, explanations tailored to the spender, recovering from declines, rejections and price changes. The rules engine is what keeps it safe.

---

## 13. Open questions for the organisers
- Submission deadline and portal for the video and repo
- Whether a real TBC sandbox is offered at the event (if so, set `TBC_BASE_URL` and drop the mock)
- Projector, screen-sharing and Wi-Fi setup for the live demo
