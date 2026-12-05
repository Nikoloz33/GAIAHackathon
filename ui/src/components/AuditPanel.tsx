import { useEffect, useRef, useState } from 'react'
import { get, listen, time } from '../api'
import { AUDIT_TYPE } from '../i18n'

type Ev = { seq: number; ts: string; actor: string; type: string; payload: any; prev_hash: string; hash: string; request_id?: string }

const MONEY = new Set(['payment.state', 'mandate.issued', 'mandate.consume', 'capture.requested', 'policy.decision'])
const ALARM = new Set(['alert.scam', 'firewall.flagged', 'approval.veto', 'approval.reject'])
const HIDE = new Set(['notification.sent', 'transcript.assistant', 'demo.seeded'])

function summary(e: Ev): string {
  const p = e.payload ?? {}
  switch (e.type) {
    case 'payment.state': return `${p.from} → ${p.to}${p.result_code ? ` (${p.result_code})` : ''}`
    case 'policy.decision': return `${p.action}${p.escalated ? ' (ესკალაცია)' : ''}: ${(p.reasons ?? []).map((r: any) => r.code).join(', ')}`
    case 'agent.tool_call': return `${p.tool}${p.ok === false ? ' (შეცდომა)' : ''}${p.firewall_findings ? `, ფაირვოლი: ${p.firewall_findings}` : ''}`
    case 'transcript.user': return String(p.text ?? '').slice(0, 90)
    case 'transcript.system': return String(p.text ?? '').split(':')[0].slice(0, 90)
    case 'firewall.flagged': return `${p.source}: ${[...new Set((p.findings ?? []).map((f: any) => f.rule_id))].join(', ')}`
    case 'payment.proposed': return `${p.merchant}, ${(p.amount_tetri / 100).toFixed(2)} ₾`
    case 'mandate.issued': return `${(p.amount_tetri / 100).toFixed(2)} ₾, კალათა #${String(p.cart_hash).slice(0, 8)}, ${p.capture_mode === 'deferred' ? 'გაუქმების ფანჯრით' : 'დაუყოვნებლივ'}`
    default: return Object.entries(p).filter(([, v]) => typeof v !== 'object').map(([k, v]) => `${k}: ${v}`).join(', ').slice(0, 90)
  }
}

export function AuditPanel({ orgId }: { orgId: string }) {
  const [events, setEvents] = useState<Ev[]>([])
  const [fresh, setFresh] = useState<number>(0)
  const [verify, setVerify] = useState<{ ok: boolean; count: number } | null>(null)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    setEvents([]); setVerify(null)
    get<{ events: Ev[] }>(`/api/control/v1/audit?org_id=${orgId}&limit=200`).then(r => setEvents(r.events)).catch(() => {})
    return listen(`/api/control/v1/events/stream?org_id=${orgId}`, ev => {
      if (ev.type !== 'audit') return
      setEvents(prev => (prev.some(p => p.seq === ev.event.seq) ? prev : [...prev, ev.event].slice(-300)))
      setFresh(ev.event.seq)
      setVerify(null)
    }, ['audit'])
  }, [orgId])

  useEffect(() => { box.current?.scrollTo({ top: box.current.scrollHeight }) }, [events])

  const shown = events.filter(e => !HIDE.has(e.type))
  return (
    <>
      <div className="col-head">
        <strong>აუდიტის ჯაჭვი</strong>
        <span>ყოველი ჩანაწერი წინას ჰეშზეა მიბმული</span>
      </div>
      <div className="audit" ref={box}>
        {shown.map(e => (
          <div key={e.seq} className={`link${MONEY.has(e.type) ? ' money' : ''}${ALARM.has(e.type) ? ' alarm' : ''}${e.seq === fresh ? ' fresh' : ''}`}>
            <span className="seq">{e.seq}</span>
            <div>
              <div className="ty">{AUDIT_TYPE[e.type] ?? e.type}</div>
              <div className="sub">{summary(e)}</div>
              <div className="hash" title={`prev ${e.prev_hash}\nhash ${e.hash}`}>{e.actor}, {time(e.ts)}, #{e.hash.slice(0, 10)}</div>
            </div>
          </div>
        ))}
      </div>
      <div className={`verify${verify ? (verify.ok ? ' ok' : ' bad') : ''}`}>
        {verify
          ? verify.ok ? `ჯაჭვი მთლიანია: ${verify.count} ჩანაწერი, არცერთი არ შეცვლილა` : 'ჯაჭვი დარღვეულია: ჩანაწერი შეცვლილია'
          : <button className="ghost" onClick={() => get<{ ok: boolean; count: number }>('/api/control/v1/audit/verify').then(setVerify)}>ჯაჭვის შემოწმება</button>}
      </div>
    </>
  )
}
