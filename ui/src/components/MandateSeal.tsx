import { useId } from 'react'
import { SHOP_NAMES } from '../api'

export type Decision = {
  request_id?: string
  decision?: string
  state?: string
  amount?: string
  merchant_id?: string
  reasons_ka?: string[]
  approvers?: string[]
  approved_by?: string[]
  quorum?: number
  capture_mode?: string
  veto_window_minutes?: number
}

const LOOK: Record<string, { word: string; color: string; dashed?: boolean; cross?: boolean }> = {
  AUTO: { word: 'ნებადართულია', color: 'var(--gold)' },
  APPROVED: { word: 'დადასტურდა', color: 'var(--gold)' },
  PENDING_APPROVAL: { word: 'ელოდება', color: 'var(--lapis)', dashed: true },
  QUEUED: { word: 'დილით', color: 'var(--lapis)', dashed: true },
  DENIED: { word: 'უარი', color: 'var(--stop)', cross: true },
  REJECTED: { word: 'უარი', color: 'var(--stop)', cross: true },
  EXPIRED: { word: 'ვადა გავიდა', color: 'var(--ink-2)', cross: true },
}

/** A payment decision drawn as a stamped mandate: the signed permission (or refusal) to pay this exact cart. */
export function MandateSeal({ d, appear = true }: { d: Decision; appear?: boolean }) {
  const id = useId().replace(/:/g, '')
  const key = d.decision ?? d.state ?? 'PENDING_APPROVAL'
  const look = LOOK[key] ?? { word: key, color: 'var(--ink-2)' }
  const shop = SHOP_NAMES[d.merchant_id ?? ''] ?? d.merchant_id ?? ''
  let headline = ''
  if (key === 'AUTO')
    headline = d.capture_mode === 'deferred'
      ? `ავტომატურად. სპონსორს შეუძლია გააუქმოს ${d.veto_window_minutes ?? ''} წუთში`
      : 'ავტომატურად ნებადართულია'
  else if (key === 'APPROVED') headline = `დაადასტურა: ${(d.approved_by ?? []).join(', ') || 'დამმტკიცებელმა'}`
  else if (key === 'PENDING_APPROVAL') headline = `დასადასტურებლად გაეგზავნა: ${(d.approvers ?? []).join(', ')}`
  else if (key === 'DENIED') headline = 'წესები ამ შენაძენს არ უშვებს'
  else if (key === 'REJECTED') headline = 'დამმტკიცებელმა უარი თქვა'
  else if (key === 'QUEUED') headline = 'ღამის საათებია, დილით დამუშავდება'
  else headline = look.word

  return (
    <div className={`seal${appear ? ' appear' : ''}`} role="img" aria-label={`მანდატი: ${look.word}, ${d.amount ?? ''}`}>
      <svg width="116" height="116" viewBox="0 0 116 116" aria-hidden="true">
        <defs>
          <path id={`ring${id}`} d="M58,58 m-43,0 a43,43 0 1,1 86,0 a43,43 0 1,1 -86,0" />
        </defs>
        <circle cx="58" cy="58" r="54" fill="none" stroke={look.color} strokeWidth="3" strokeDasharray={look.dashed ? '6 5' : undefined} />
        <circle cx="58" cy="58" r="34" fill="none" stroke={look.color} strokeWidth="1.2" />
        <text fill={look.color} fontSize="9.5" fontFamily="var(--sans)">
          <textPath href={`#ring${id}`} textLength="266" lengthAdjust="spacing">მანდატი ✦ {shop} ✦ მანდატი ✦ {shop} ✦</textPath>
        </text>
        <text x="58" y="56" textAnchor="middle" fill={look.color} fontFamily="var(--serif)" fontWeight="600" fontSize="15">{d.amount}</text>
        <text x="58" y="72" textAnchor="middle" fill={look.color} fontFamily="var(--sans)" fontSize="9.5">{look.word}</text>
        {look.cross && <line x1="22" y1="94" x2="94" y2="22" stroke={look.color} strokeWidth="3" strokeLinecap="round" />}
      </svg>
      <div className="meta">
        <b>{headline}</b>
        {!!d.reasons_ka?.length && ['PENDING_APPROVAL', 'DENIED', 'QUEUED'].includes(key) && <ul>{d.reasons_ka.map((r, i) => <li key={i}>{r}</li>)}</ul>}
      </div>
    </div>
  )
}
