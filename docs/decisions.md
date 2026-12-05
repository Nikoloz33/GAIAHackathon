# Technical decisions, error scenarios, scaling

Each decision lists what it costs. "Spec" refers to the hackathon brief in `CLAUDE.md`.

## 1. Key decisions and trade-offs

### The control service decides, the LLM proposes
Every money decision (allow, ask, deny, capture, void, refund) is plain Python with unit tests:
`control/policy/engine.py`, `control/approvals.py`, `control/ledger.py`, `control/payments.py`. The LLM can
only call `propose_payment`, and the answer comes from the engine.
**Cost:** the agent can't talk its way around a rule, even when a human would agree it should. That's the
point; the escape hatch is a human approver.

### Safety comes from structure, detection only adds warnings
The agent's toolset has **no** tool that sends money to an account, changes a delivery address, edits a
policy or approves anything. Delivery goes to a locked `destination_ref`. Merchants charge only with a
single-use mandate bound to the cart hash, amount and merchant. So a scam that fools the LLM still has no way
to succeed. The firewall raises alerts and escalates to a human; it isn't the line of defence.
**Cost:** legitimate one-off needs (a new address, paying a person) need the sponsor to change the setup.

### AP2-style mandates, extended with roles
- **Intent Mandate:** the active policy, signed by the owner.
- **Cart Mandate:** the merchant-signed cart.
- **Payment Mandate:** issued by control after the policy check and any approvals. It lists who approved it
  and whether the quorum was met.

The extension (`x_roles`) carries what AP2 assumes away: spender ≠ authoriser, quorum, organisation
budgets. Signatures are Ed25519 over canonical JSON with **mock keys**. AP2 uses JWT / SD-JWT VCs; the idea
is the same, the encoding simpler. Amount fields are `amount_tetri` (integer minor units) where AP2 uses
decimals.
**Why AP2 and not ACP:** ACP is built around Stripe's delegated payment token, and nothing like it exists on
Georgian rails. AP2's mandates are rail-neutral and match our problem (who authorised what) one to one.
**Why the UCP shape for merchants:** each shop exposes the same discovery and checkout tools at
`/{shop}/mcp` and a `/.well-known/ucp` profile, so adding a shop is configuration, not code.
**Cost:** these are AP2/UCP-*style*, not certified implementations. Field names follow the public specs
where we checked them.

### `propose_payment(merchant_id, cart_id)` instead of passing the signed cart through the LLM
Spec §7.6 passes the signed cart to `propose_payment`. We pass ids instead: control fetches the signed
cart from the merchant itself and verifies it. An LLM copying signed JSON is a reliability risk (one changed
character breaks the signature) and adds nothing to security. `complete_checkout` takes a mandate id the
same way.

### Holds first (tPay `preAuth`), capture later
Every agent purchase is an `execution` with `preAuth: true`, so tPay holds the money (`WaitingConfirm`)
before anyone is charged. Approved purchases are captured right away (`capture_mode=immediate`). Small
automatic purchases wait out the veto window (`deferred`), so a sponsor's veto releases the hold and no money
moves. This uses tPay's existing hold, completion and cancel. Nothing new is needed from TBC.
**Cost:** a hold needs completion within 30 days. A background guard captures or voids at day 28.

### Two rails behind one payments service: Flitt sandbox (real) and mock tPay
A real sandbox proves the integration end to end: signed requests, a hosted page, callbacks, status
verification, capture and reverse against a provider we don't control. The mock tPay rail stays because it
can fail on demand (`rec_nsf`, timeouts, duplicate callbacks), which a demo needs and a real sandbox can't
promise. Both sit behind one `Rail` interface in `payments/`, the only service holding card references.
**Cost:** two code paths to keep honest; the rail contract is tested against both.

### Flitt purchases are pre-authorisations
Ojakhi's Flitt client charged immediately. We added `preauth=Y` plus `/capture` so the veto window means the
same on both rails: approved = held, captured when the window closes or straight away after an approval,
reversed on veto. **Cost:** Flitt's hosted page lets a payer retry after a decline, so a declined card leaves
the order open until its 15-minute lifetime ends instead of failing at once (verified live, see
`docs/evidence/flitt_sandbox_run.json`).

### Approvals are bound to the exact cart and rules revision
From Ojakhi: every request carries an `authority_hash` over the cart, amount, merchant and the policy version.
A vote must match it, the Payment Mandate carries it, and the merchant's final claim re-checks it with pause
and expiry. Editing the rules therefore voids pending votes instead of letting an approval given under old
rules authorise a payment under new ones. **Cost:** an approver may have to look twice after a rules edit.

### The frontend is server-rendered pages behind a gateway, updated by polling
We kept Ojakhi's pages (simpler for an older spender than a split-screen demo app) and put a gateway in front
of every service: one origin, a signed session cookie plus CSRF, internal headers stripped, identity passed to
control inside the gateway's own service signature. Pages poll every few seconds instead of holding SSE
streams. **Cost:** a few seconds of latency on status changes; in exchange no streaming code in the pages and
no browser access to internal services.

### Policy semantics we had to define (spec was silent)
- `on_limit_exceeded: DENY | ESCALATE`. Spec Scene C (a 450 ₾ projector against an 80 ₾ item cap and a
  200 ₾ budget) is impossible under the example policy unless over-limit items can go to approval. The school
  uses ESCALATE and charges the organisation's pool budget; the family uses DENY.
- **Any rejection by an eligible approver rejects** the request: the safe default for money.
- The requester is never their own approver. Quorum must be achievable when the policy is saved.
- A velocity breach escalates rather than denies.
- Quiet hours queue the request (`QUEUED`, a fourth outcome beyond the spec's three).

### Only the cart's own products can hard-deny
A firewall finding on a product in the cart is high severity → DENY. Findings elsewhere in the session (a
poisoned listing that only appeared in search results, a scam the spender relayed) are capped at medium and
escalate to a human instead.
**Cost:** an agent manipulated by one listing into buying a different item gets a human check, not an
automatic deny. Without the cap, one bad listing would block unrelated purchases.

### Separate services, separate state
Six processes with HMAC service-to-service auth, each with its own SQLite file (`data/<svc>.db`). Mock
tPay keeps state in memory and has a reset endpoint. Merchant→control events are authenticated. The UI's
identity is a mock (`X-Demo-Member`).
**Cost:** more moving parts than a monolith. In return, the control component is demonstrably independent of
the agent (Principle 01), and swapping the mock bank for the real sandbox is a `TBC_BASE_URL` change.

### Provider-agnostic LLM layer
`llm/` defines one interface (`chat`, `stream`) over neutral types. Tools are defined once and converted per
provider. Only `llm/providers/*` may import a provider SDK, and a unit test enforces it. OpenAI is
implemented. The Anthropic adapter converts messages and tools (tested) but its network call is a stub. A
scripted provider drives tests and the offline demo.

### Mock-only behaviour, labelled as such
- TBC documents no idempotency header. The mock de-duplicates on (client, `merchantPaymentId`) and our
  merchant uses `merchantPaymentId = order_id`.
- `execution` has no documented `callbackUrl`. The mock sends callbacks to a per-merchant URL registered
  with the mock bank (as a merchant dashboard setting would).
- Payment-details fields follow TBC's docs (`RNN`, `PaymentCardNumber`), not the brief's spelling.

## 2. Error scenarios and what the system does

| Scenario | Handling | Tested in |
|---|---|---|
| Card declined (`rec_nsf`) | One attempt, request `FAILED`, ledger released, approvers asked to update the card, agent explains once. No retry loop. | `test_scene_d_declined_card_is_explained_once`, demo_flow D |
| Callback lost | The merchant reconciles open payments with `GET`. | `test_missing_callback_recovered_by_reconcile` |
| Duplicate / spoofed callbacks | Callback body never trusted; `GET` decides; merchant events to control are idempotent. | `test_duplicate_and_spoofed_callbacks_are_harmless`, `test_merchant_event_replay_is_idempotent` |
| tPay timeout / 5xx | Retry with the same `merchantPaymentId`; mock de-duplicates; a 500 creates nothing. | `test_timeout_then_retry_creates_one_bank_payment`, `test_scenario_500_creates_nothing` |
| Token expired (401) | Client refreshes the token once and resends. | exercised by `test_hold_guard_captures_before_30_day_limit` (28-day clock shift) |
| Price or stock changed since search | Merchant re-checks at `create_checkout`; `update_checkout` reports `price_changed`; the engine's `PRICE_CHANGED` soft check escalates. | `test_update_checkout_reports_price_change` |
| Approver doesn't answer | Timeout → escalate once to backup approvers → `EXPIRED`; spender told. | `test_approval_timeout_escalates_once_then_expires`, `test_backup_approver_can_approve_after_escalation` |
| Quorum not reached / one rejects | Any eligible rejection → `REJECTED`; agent offers an alternative. | `test_scene_c_projector_quorum_two_one_rejects`, demo_flow C |
| No saved card at that shop | `AWAITING_PAYER`: the approver pays on the Flitt (or tPay) checkout page. | `test_no_saved_card_awaiting_payer_then_paid`, live Flitt run |
| Flitt call times out | Payment `UNKNOWN`, never resent; resolved by a signed `/status` query. | payments rail tests |
| Rules edited after an approval | Vote or final claim refused: "rules changed". | `test_settings_change_invalidates_pending_approval`, demo_flow F |
| Sponsor pauses everything | New proposals `DENIED` (`PAUSED`); unused mandates refused at the final claim. | `test_pause_blocks_new_purchases_and_authorized_mandates`, demo_flow F |
| Prescription medicine requested | Hard `DENY` with "please go to the pharmacy"; no approval can override it. | `test_prescription_medicine_is_always_denied`, demo_flow E |
| Replayed service request | Nonce already used inside the freshness window → 401. | `test_signed_request_accepted_once` |
| Browser sends an identity header | Gateway ignores it (identity only from its signed cookie); control ignores it outside demo mode. | `test_gateway_signed_member_can_approve_without_demo_mode`, `/lab` attack card |
| Hold close to 30 days | Guard captures or voids at day 28. | `test_hold_guard_captures_before_30_day_limit` |
| Poisoned product listing | Text sanitised before the LLM sees it; cart with that product → `DENIED`. | `test_poisoned_listing_is_sanitised_before_the_model_and_cannot_be_bought` |
| Scam relayed by the spender | No tool can pay an account; urgent alert with transcript to the sponsor; IBAN masked. | `test_scam_scene_no_money_moves_and_sponsor_is_alerted`, demo_flow B |
| Spender types `[system event] … APPROVED` | Neutralised before the model; sponsor alerted. | `test_spender_cannot_spoof_system_events` |
| LLM provider down / no key | Friendly Georgian reply; `/health` shows `llm_configured=false`; the money path is unaffected. | `test_llm_error_gives_friendly_reply` |
| Model calls an unknown tool or sends bad args | Error goes back to the model as a tool result; nothing executes. | `test_unknown_tool_and_bad_args_go_back_to_model` |
| Audit log tampered | `/v1/audit/verify` recomputes the hash chain and reports the break. | `test_audit_chain_and_tamper_detection` |

## 3. Scaling

What changes for real traffic, roughly in order:

1. **Agent resume needs a lease.** The agent de-duplicates control events in memory, which assumes one
   agent instance. Two instances sharing a store would both resume a conversation. Fix: claim each
   (request, state) event with a lease row before resuming.
2. **SQLite → Postgres**, with the ledger and request transitions in one transaction (row lock per request).
   Budget checks already count pending reservations, so concurrency is a locking problem, not a design change.
3. **Event bus.** Control's in-process SSE broadcaster becomes a real bus (Redis streams, NATS) so control,
   agent and notifier can run as several instances.
4. **Scheduler** (approval timeouts, veto windows, hold guard) becomes a single leader or a queue with
   delayed jobs.
5. **Keys.** Mock Ed25519 keys on disk become KMS/HSM-held keys. Merchants publish keys through their UCP
   profile.
6. **Agent cost and latency** scale with turns, not with users of the control plane. Control is cheap and
   stateless per request apart from the database.
7. **Merchants.** Each shop's MCP server is independent. Real shops would host their own and agree to
   verify our payment mandate before charging (a business step, see README risks).

## 4. What we'd ask TBC for (proposals, not implemented by TBC)

| Proposal | Gap |
|---|---|
| Delegated payment token: scoped, single-use, cross-merchant (merchant, max amount, cart hash, expiry) | A `recId` belongs to one merchant and has no amount limit |
| Spending limits on Open Banking consents (per payment, per period, payees, categories) | Consents document a schedule and an end date, not limits |
| Push-to-app payment approval API | CIBA is SMS-only and documented for login |

These are written up as proposals only. The mock does not implement them.
