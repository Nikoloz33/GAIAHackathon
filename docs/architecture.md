# Architecture

Eight processes, each with its own state. The **control service** is the only component that can authorise
money, and it contains no LLM. The agent proposes; control decides; the merchant charges only with a mandate
control signed; the **payments service** is the only code that talks to a bank: the real Flitt sandbox, or a
mock with TBC tPay's real API shape. The browser talks only to the **gateway**.

## Components

```mermaid
flowchart TB
    subgraph People
        SP["/app: spender<br/>(chat, voice, photos)"]
        AP["/admin: owner / approver<br/>(approve, suggest, veto,<br/>rules, standing list, pause)"]
        SO["/console, /lab<br/>(audit chain, demo panel)"]
    end
    GW["Gateway :8000<br/>sessions + CSRF,<br/>header stripping"]

    subgraph AgentSide["Agent side (LLM)"]
        AG["Shopping agent :8004<br/>LLM + tool calling<br/>MCP hub, KA prompts"]
        LLM[("LLM provider<br/>OpenAI / Anthropic stub / fake")]
    end

    subgraph Trusted["Deterministic side (no LLM)"]
        CT["Control service :8002<br/>policy engine, ledger,<br/>approvals + quorum, firewall,<br/>mandate signer, audit chain,<br/>scheduler"]
        NT["Mock notifier :8005<br/>SMS / Telegram inbox"]
    end

    subgraph Commerce
        MG["Merchants :8003<br/>UCP-style MCP per shop<br/>signed carts, orders, returns"]
        PY["Payments :8006<br/>rails, saved cards,<br/>UNKNOWN reconciliation"]
        FL["Flitt sandbox (REAL)<br/>preauth, capture, reverse"]
        TB["MOCK TBC tPay :8001<br/>same paths and fields as tPay,<br/>checkout page, admin"]
    end

    SP & AP & SO --> GW
    GW -- "chat (SSE), voice" --> AG
    GW -- "REST, signed member identity" --> CT
    AG <--> LLM
    AG -- "MCP: allowance, propose_payment,<br/>payment_status, report_suspicious" --> CT
    AG -- "MCP: search, product, checkout,<br/>complete, order, return" --> MG
    CT -- "fetch signed cart, capture / void<br/>(HMAC service auth)" --> MG
    MG -- "consume mandate, order events<br/>(HMAC service auth)" --> CT
    MG -- "hold / capture / void / refund<br/>(HMAC service auth)" --> PY
    PY -- "signed REST" --> FL
    PY -- "REST (tPay shape)" --> TB
    FL & TB -- "callback (verified by status / GET)" --> PY
    PY -- "payment events" --> MG
    CT -- "alerts" --> NT
    AP -. "hosted checkout page only" .-> FL
```

Notes on the arrows:
- The agent never talks to tPay and holds no payment credentials. Its control session token is injected by
  the agent host as an MCP header; the model never sees it.
- The browser talks only to the gateway (:8000), which strips internal headers and takes identity only from
  its signed session cookie. The one bank page it shows is the Flitt sandbox (or mock tPay) checkout page,
  opened by the approver for shops where no card is saved yet.

## The money path (Scene A: approval needed)

```mermaid
sequenceDiagram
    autonumber
    actor S as Spender
    participant A as Agent (LLM)
    participant C as Control (no LLM)
    participant M as Merchant
    participant B as Mock tPay
    actor P as Approver

    S->>A: „ჩაიდანი გამიფუჭდა“ (my kettle broke)
    A->>C: get_my_allowance()
    A->>M: search_products("ჩაიდანი") on each allowed shop
    Note over A,M: product text is scanned by the control firewall<br/>before the LLM sees it
    A->>S: main option + alternative, why, "buy it?"
    S->>A: „კი“ (yes)
    A->>M: create_checkout(items, destination_ref)
    M-->>A: cart_id (Ed25519 merchant-signed cart)
    A->>C: propose_payment(merchant_id, cart_id, justification)
    C->>M: GET signed cart, verify signature + hash
    C->>C: policy engine: hard checks, limits, soft checks, rule
    C-->>A: PENDING_APPROVAL (reasons)
    C->>P: approval request (spender's words, agent reasoning, why)
    P->>C: approve
    C-->>A: event: request APPROVED (agent resumes the conversation)
    A->>C: get_payment_status() -> payment_mandate_id
    A->>M: complete_checkout(cart_id, payment_mandate_id)
    M->>C: consume mandate (single use, bound to cart hash, amount, merchant)
    M->>B: POST /v1/tpay/payments/execution (recId, preAuth=true, initiator=merchant)
    B-->>M: callback {PaymentId}
    M->>B: GET /v1/tpay/payments/{payId} -> WaitingConfirm (verified, not trusted)
    M->>B: POST /completion (capture_mode=immediate)
    B-->>M: callback, GET -> Succeeded
    M->>C: order event -> CAPTURED, ledger CAPTURE
    C-->>A: event: CAPTURED
    A->>S: "ordered, paid, arrives tomorrow"
```

Shown on the mock tPay rail. Bank calls are made by the payments service on the merchant's behalf; on the
Flitt rail the same steps are a signed preauth, a signed `/status` check and `/capture`.

For small purchases (`AUTO_WITH_VETO`) the mandate says `capture_mode=deferred`: the hold stays at
`WaitingConfirm` until the veto window closes, then control tells the merchant to capture (or void on veto).
No money moves if the sponsor vetoes.

## Payment request state machine (control)

```mermaid
stateDiagram-v2
    [*] --> PROPOSED
    PROPOSED --> DENIED: hard check failed
    PROPOSED --> QUEUED: quiet hours
    QUEUED --> PENDING_APPROVAL: re-evaluated after quiet hours
    QUEUED --> AUTHORIZED: re-evaluated after quiet hours
    QUEUED --> DENIED
    PROPOSED --> PENDING_APPROVAL: rule says APPROVE
    PROPOSED --> AUTHORIZED: AUTO / AUTO_WITH_VETO
    PENDING_APPROVAL --> AUTHORIZED: quorum met
    PENDING_APPROVAL --> REJECTED: any eligible approver rejects
    PENDING_APPROVAL --> EXPIRED: timeout (after one escalation)
    AUTHORIZED --> EXECUTING: mandate consumed by merchant
    AUTHORIZED --> EXPIRED: cart / mandate never used
    EXECUTING --> AWAITING_PAYER: no saved card, approver pays on tPay page
    AWAITING_PAYER --> HELD
    EXECUTING --> FAILED: card declined (no automatic retry)
    EXECUTING --> HELD: WaitingConfirm, verified by GET
    HELD --> CAPTURED: immediate, or veto window closed
    HELD --> VOIDED: veto
    CAPTURED --> PARTIALLY_REFUNDED: return
    PARTIALLY_REFUNDED --> REFUNDED
    CAPTURED --> REFUNDED
    DENIED --> [*]
    REJECTED --> [*]
    EXPIRED --> [*]
    FAILED --> [*]
    VOIDED --> [*]
    REFUNDED --> [*]
```

Transitions are a whitelist (`control/payments.py`); anything else raises and is audited. Ledger effects:
PENDING_APPROVAL/AUTHORIZED reserve; DENIED/REJECTED/EXPIRED/FAILED/VOIDED release; CAPTURED releases the
reservation and books the confirmed amount; returns book refunds. Available budget counts pending holds.
A background job captures or voids any hold still open after 28 days, inside tPay's 30-day completion limit.
