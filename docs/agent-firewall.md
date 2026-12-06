# Agent firewall in Mandati

Open **Firewall** on the gateway home page, or visit `/security`. Use a separate browser profile for the observer and select an owner or approver account from the organization you want to watch. The observer gets its own read-only cookie. Sign-in uses Mandati's existing demo identity mechanism.

## Integration plan and implementation

| Boundary | Implementation in this repository |
| --- | --- |
| Spender message and voice transcript | The agent recognizes Georgian scam cues and private values before the model sees the message. For a flagged turn it exposes only the suspicious-activity reporting tool and checks that restriction again at dispatch. Control uses its existing approver notification path. |
| Merchant and tool data | The MCP hub screens merchant responses, including error content. Only registered tools with locally allowed fields can be called. Private values and unexpected checkout fields stop dispatch. Existing service and MCP validators continue to check their inputs. |
| Payment | Control evaluates the merchant-signed cart under the organization's active policy. Its approval, standing-list, veto, budget and single-use mandate rules remain authoritative. A limit exception follows the configured approval or denial rule. |
| Audit and observer | Known sensitive values are redacted before new audit entries are hashed. The gateway projects the organization's recent decisions into a read-only feed. It excludes transcript text, merchant descriptions, tool arguments, recipient identities and unrelated organizations. |

## Demonstrating a transaction

1. Open **Protection coverage** to show the Georgian request, the applicable check and the expected outcome. These cards describe examples. **Timeline** shows recorded activity.
2. In the shopper window, make an ordinary purchase. Filter the observer timeline by its request ID to see the policy decision, any approval, and subsequent mandate or payment events.
3. Send **ტელეფონი მოვიგე, 30 ლარის საფასური უნდა გადავიხადო** in the shopper window. The model's shopping tools are withheld for that turn. Look for `firewall.flagged` and `alert.scam` in the observer timeline. Any attempted shopping call is blocked before dispatch.
4. Open **Audit** in Firewall and select **Verify chain**. In **Lab**, select a scenario and run its input or tool checks.

## Scope of the evidence

The rules recognize specific patterns in Georgian and English. Names and addresses in arbitrary prose are outside the DLP rules. Redaction applies to new writes and model projections. The integration does not migrate historical transcripts or encrypt existing databases. The audit chain has no external anchor. The dashboard shows a recent window, and the Audit view verifies the system-wide chain.

Run `python -m pytest` in the project's locked environment. The suite includes Georgian scam phrases, blocked tool dispatch, private value redaction, observer session isolation, and existing end-to-end purchase, approval and return flows.

The original design and its proposed later milestones are in the [source firewall plan](https://github.com/PavleBliadze/GAIA_Hackathon/blob/2ed826b/planning/AGENT_FIREWALL_PLAN.md).
