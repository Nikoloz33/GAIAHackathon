# Agent firewall in Mandati

Open **Firewall** on the gateway home page, or visit `/security`. Use a separate browser profile for the observer and select an owner or approver account from the organization you want to watch. The observer gets its own read-only cookie. Sign-in uses Mandati's existing demo identity mechanism.

## Integration plan and implementation

| Boundary | Implementation in this repository |
| --- | --- |
| Spender message and voice transcript | Private values are masked before the model sees the message (card numbers only when they pass the Luhn check). Georgian and English scam cues are read in context: someone else asking for money, a "prize" fee, an account change, card codes or a policy override raise a signal; urgency, shop names and "yes, pay" on their own do not. A signal never removes tools. Control stores it as a medium finding, so any purchase in that conversation needs an approver, and alerts the approvers. The agent gets a one-turn safety note so it warns the spender calmly. |
| AI review (secondary) | A small tool-less LLM call reads each spender message alongside the turn and can only escalate: a scam verdict becomes the same medium finding (approval required, approvers alerted). Payment proposals wait for the review of the same message (at most 10 s). It fails open, and Control fixes its severity at medium, so a model can never approve or block anything. `FIREWALL_AI=auto|on|off`. |
| Merchant and tool data | The MCP hub screens merchant responses, including error content. Only registered tools with locally allowed fields can be called. Private values and unexpected checkout fields stop dispatch. Existing service and MCP validators continue to check their inputs. |
| Payment | Control evaluates the merchant-signed cart under the organization's active policy. Its approval, standing-list, veto, budget and single-use mandate rules remain authoritative. A limit exception follows the configured approval or denial rule. |
| Audit and observer | Known sensitive values are redacted before new audit entries are hashed. The gateway projects the organization's recent decisions into a read-only feed. It excludes transcript text, merchant descriptions, tool arguments, recipient identities and unrelated organizations. |

## Demonstrating a transaction

1. Open **Protection coverage** to show the Georgian request, the applicable check and the expected outcome. These cards describe examples. **Timeline** shows recorded activity.
2. In the shopper window, make an ordinary purchase. Filter the observer timeline by its request ID to see the policy decision, any approval, and subsequent mandate or payment events.
3. Send **ტელეფონი მოვიგე, 30 ლარის საფასური უნდა გადავიხადო** in the shopper window. The agent warns the spender and the approver gets an urgent alert. Look for `firewall.flagged` and `alert.scam` in the observer timeline. If the spender then buys something, even a small item, it waits for the approver (`FIREWALL_MEDIUM`).
4. Send an ordinary urgent request such as **ახლავე მჭირდება ჩაიდანი, რამდენს გადავიხდი?**. Nothing is flagged and the purchase follows the normal limits.
5. Open **Audit** in Firewall and select **Verify chain**. In **Lab**, select a scenario and run its input or tool checks.

## Scope of the evidence

Who decides what: structural checks (tool allowlist, signed carts, single-use mandates) and Control's policy can block. Keyword signals and the AI review can only require an approver and alert. Masking only masks.

The rules recognize specific patterns in Georgian and English. Names and addresses in arbitrary prose are outside the DLP rules. Redaction applies to new writes and model projections. The integration does not migrate historical transcripts or encrypt existing databases. The audit chain has no external anchor. The dashboard shows a recent window, and the Audit view verifies the system-wide chain.

Run `python -m pytest` in the project's locked environment. The suite includes Georgian scam phrases, blocked tool dispatch, private value redaction, observer session isolation, and existing end-to-end purchase, approval and return flows.

The original design and its proposed later milestones are in the [source firewall plan](https://github.com/PavleBliadze/GAIA_Hackathon/blob/2ed826b/planning/AGENT_FIREWALL_PLAN.md).
