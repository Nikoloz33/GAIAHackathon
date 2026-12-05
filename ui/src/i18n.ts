// Georgian UI strings. The product name lives here and in common/config.py.
export const PRODUCT = 'მანდატი'

export const TOOL_ACTIVITY: Record<string, (shop: string) => string> = {
  get_my_allowance: () => 'ვამოწმებ ბიუჯეტს და წესებს',
  search_products: shop => `ვეძებ ${shop}-ში`,
  get_product: shop => `ვკითხულობ აღწერას (${shop})`,
  create_checkout: shop => `ვამზადებ კალათას (${shop})`,
  update_checkout: shop => `ვაახლებ კალათას (${shop})`,
  propose_payment: () => 'ვამოწმებ, რას ამბობს წესები',
  get_payment_status: () => 'ვამოწმებ გადახდის სტატუსს',
  complete_checkout: shop => `ვიხდი TBC-ით (${shop})`,
  get_order: shop => `ვამოწმებ შეკვეთას (${shop})`,
  request_return: shop => `ვიწყებ დაბრუნებას (${shop})`,
  report_suspicious: () => 'ვატყობინებ სპონსორს',
}

export const ORDER_STATUS: Record<string, string> = {
  PAYMENT_PENDING: 'გადახდა მიმდინარეობს',
  HELD: 'თანხა დაბლოკილია, ჯერ არ ჩამოჭრილა',
  PAID: 'გადახდილია',
  CAPTURED: 'გადახდილია',
  FAILED: 'ბარათმა უარი თქვა',
  AWAITING_PAYER: 'ელოდება გადახდას სპონსორის ტელეფონზე',
  VOIDED: 'გაუქმდა, თანხა არ ჩამოჭრილა',
  REFUNDED: 'თანხა სრულად დაბრუნდა',
  PARTIALLY_REFUNDED: 'თანხა ნაწილობრივ დაბრუნდა',
}

export const REQUEST_STATE: Record<string, string> = {
  PENDING_APPROVAL: 'ელოდება დადასტურებას',
  AUTHORIZED: 'ნებადართულია',
  EXECUTING: 'მიმდინარეობს გადახდა',
  HELD: 'თანხა დაბლოკილია',
  CAPTURED: 'გადახდილია',
  DENIED: 'უარყოფილია წესებით',
  REJECTED: 'უარი თქვა დამმტკიცებელმა',
  EXPIRED: 'ვადა გავიდა',
  FAILED: 'ბარათმა უარი თქვა',
  VOIDED: 'გაუქმებულია',
  AWAITING_PAYER: 'ელოდება გადახდას',
  QUEUED: 'დილით დამუშავდება',
  PARTIALLY_REFUNDED: 'ნაწილობრივ დაბრუნდა',
  REFUNDED: 'დაბრუნდა',
}

export const AUDIT_TYPE: Record<string, string> = {
  'session.started': 'საუბარი დაიწყო',
  'transcript.user': 'ადამიანმა დაწერა',
  'transcript.assistant': 'აგენტმა უპასუხა',
  'transcript.system': 'სისტემური მოვლენა',
  'agent.tool_call': 'აგენტის ინსტრუმენტი',
  'agent.reply': 'აგენტის პასუხი',
  'payment.proposed': 'გადახდის მოთხოვნა',
  'policy.decision': 'წესების გადაწყვეტილება',
  'payment.state': 'გადახდის სტატუსი',
  'approval.approve': 'დამმტკიცებელმა დაადასტურა',
  'approval.reject': 'დამმტკიცებელმა უარი თქვა',
  'approval.escalated': 'გადაეგზავნა სარეზერვოს',
  'mandate.issued': 'მანდატი გაიცა',
  'mandate.consume': 'მანდატი გამოყენებულია',
  'firewall.flagged': 'ფაირვოლმა მონიშნა',
  'alert.scam': 'თაღლითობის განგაში',
  'notification.sent': 'შეტყობინება',
  'capture.requested': 'ჩამოჭრის ბრძანება',
  'approval.veto': 'სპონსორმა გააუქმა',
  'demo.seeded': 'დემო მონაცემები',
  'policy.drafted': 'წესების პროექტი',
  'policy.revoked': 'წესები გაუქმდა',
  'merchant.event_ignored': 'გამეორებული მოვლენა',
  'policy.activated': 'წესები გააქტიურდა',
}

export const CATEGORY: Record<string, string> = {
  kitchen_appliances: 'სამზარეულოს ტექნიკა', home_appliances: 'საყოფაცხოვრებო ტექნიკა', home_goods: 'სახლის ნივთები',
  personal_care: 'პირადი მოვლა', clothing: 'ტანსაცმელი', footwear: 'ფეხსაცმელი', stationery: 'საკანცელარიო',
  books: 'წიგნები', lab_supplies: 'ლაბორატორიის მასალები', office_supplies: 'საოფისე მასალები',
  classroom_equipment: 'საკლასო აღჭურვილობა', electronics: 'ელექტრონიკა', computers: 'კომპიუტერები',
  gift_cards: 'სასაჩუქრე ბარათები', alcohol: 'ალკოჰოლი', tobacco: 'თამბაქო', medicines: 'მედიკამენტები',
}

/** "total <= 4000" -> "ჯამი ≤ 40.00 ₾" */
export function ruleText(r: string): string {
  return r
    .replace(/\b(total|max_item_price)\s*(<=|>=|<|>|==)\s*(\d+)/g, (_, f, op, n) =>
      `${f === 'total' ? 'ჯამი' : 'ნივთის ფასი'} ${({ '<=': '≤', '>=': '≥', '==': '=' } as Record<string, string>)[op] ?? op} ${(Number(n) / 100).toFixed(2)} ₾`)
    .replace(/\balways\b/g, 'ყოველთვის')
}
