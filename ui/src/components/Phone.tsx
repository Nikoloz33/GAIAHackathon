import { useCallback, useEffect, useState } from 'react'
import { type Org, get, gel, listen, post, SHOP_NAMES, time } from '../api'
import { REQUEST_STATE } from '../i18n'

type Req = {
  request_id: string; state: string; decision: string; merchant_id: string; amount: string; spender: string
  reasons_ka: string[]; approved_by?: string[]; quorum?: number; cart: { items: any[]; total_tetri: number }
  spender_words?: string[]; justification?: string; eligible: { member_id: string; name: string }[]
  vetoers: string[]; veto_deadline?: string; votes: { member_id: string; vote: string }[]; approval_url?: string; created_at: string
}
type Note = { id: string; title: string; body: string; severity: string; channel: string; at: string; data: any }

function useNow(ms = 1000) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(t) }, [ms])
  return now
}

export function Phone({ org, memberId, onMember }: { org: Org; memberId: string; onMember: (m: string) => void }) {
  const [reqs, setReqs] = useState<Req[]>([])
  const [notes, setNotes] = useState<Note[]>([])
  const [banner, setBanner] = useState<Note | null>(null)
  const [tpay, setTpay] = useState<string | null>(null)
  const [error, setError] = useState('')
  const now = useNow()
  const approvers = org.members.filter(m => m.roles.some(r => r !== 'spender'))

  const loadReqs = useCallback(() => {
    get<{ requests: Req[] }>(`/api/control/v1/requests?org_id=${org.org_id}&member_id=${memberId}`).then(r => setReqs(r.requests)).catch(() => {})
  }, [org.org_id, memberId])
  const loadNotes = useCallback(() => {
    get<{ items: Note[] }>(`/api/notifier/v1/inbox/${memberId}`).then(r => setNotes(r.items)).catch(() => {})
  }, [memberId])

  useEffect(() => {
    loadReqs(); loadNotes(); setBanner(null); setTpay(null)
    const a = listen(`/api/control/v1/events/stream?org_id=${org.org_id}`, ev => { if (ev.type === 'request.updated') loadReqs() }, ['request.updated'])
    const b = listen(`/api/notifier/v1/stream/${memberId}`, ev => {
      if (ev.type === 'notification') { setBanner(ev.notification); loadNotes(); loadReqs() }
    }, ['notification'])
    return () => { a(); b() }
  }, [org.org_id, memberId, loadReqs, loadNotes])

  useEffect(() => { if (!banner) return; const t = setTimeout(() => setBanner(null), 6000); return () => clearTimeout(t) }, [banner])

  async function act(path: string, id: string) {
    setError('')
    try { await post(`/api/control/v1/${path.replace('{id}', id)}`, {}, memberId); loadReqs() }
    catch (e: any) { setError(e.message) }
  }

  const mine = (r: Req) => r.eligible.some(e => e.member_id === memberId)
  const voted = (r: Req) => r.votes?.some(v => v.member_id === memberId)
  const vetoLeft = (r: Req) => (r.veto_deadline ? Math.max(0, Math.round((Date.parse(r.veto_deadline) - now) / 1000)) : 0)
  const pending = reqs.filter(r => r.state === 'PENDING_APPROVAL' && mine(r) && !voted(r))
  const vetoable = reqs.filter(r => r.state === 'HELD' && r.vetoers?.includes(memberId) && vetoLeft(r) > 0)
  const payable = reqs.filter(r => r.state === 'AWAITING_PAYER' && r.approval_url)
  const urgent = notes.filter(n => n.severity === 'urgent').slice(0, 3)
  const recent = reqs.filter(r => !pending.includes(r) && !vetoable.includes(r) && !payable.includes(r)).slice(0, 6)

  return (
    <div className="phone-wrap">
      <div className="phone" aria-label="დამმტკიცებლის ტელეფონი">
        <div className="notch">{new Date(now).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false })}</div>
        {banner && (
          <div className={`banner${banner.severity === 'urgent' ? ' urgent' : ''}`} role="status">
            <div><b>{banner.title}</b></div>
            <div>{banner.body}</div>
          </div>
        )}
        <div className="who">
          <select value={memberId} onChange={e => onMember(e.target.value)} aria-label="ვისი ტელეფონია">
            {approvers.map(m => <option key={m.member_id} value={m.member_id}>{m.display_name}</option>)}
          </select>
        </div>
        <div className="scroll">
          {error && <div className="err">{error}</div>}
          {urgent.map(n => (
            <div className="req urgent" key={n.id}>
              <div className="top"><span>{n.channel === 'sms' ? 'SMS' : 'Telegram'}</span><span>{time(n.at)}</span></div>
              <div className="what"><b>{n.title}</b></div>
              <div className="why">{n.body}</div>
              {!!n.data?.transcript?.length && <blockquote>{n.data.transcript.slice(-3).map((t: string, i: number) => <div key={i}>{t}</div>)}</blockquote>}
            </div>
          ))}
          {pending.map(r => (
            <RequestCard key={r.request_id} r={r}>
              <div className="actions">
                <button className="approve" onClick={() => act('requests/{id}/approve', r.request_id)}>დადასტურება</button>
                <button className="reject" onClick={() => act('requests/{id}/reject', r.request_id)}>უარი</button>
              </div>
            </RequestCard>
          ))}
          {payable.map(r => (
            <RequestCard key={r.request_id} r={r} note="ამ მაღაზიაში ბარათი არ არის შენახული. გადაიხადეთ TBC-ის გვერდზე.">
              <div className="actions"><button className="approve" onClick={() => setTpay(r.approval_url!)}>გადახდა TBC-ზე</button></div>
            </RequestCard>
          ))}
          {vetoable.map(r => (
            <RequestCard key={r.request_id} r={r} note={`თანხა დაბლოკილია, ჯერ არ ჩამოჭრილა. გაუქმება შეგიძლიათ კიდევ ${Math.floor(vetoLeft(r) / 60)}:${String(vetoLeft(r) % 60).padStart(2, '0')}`}>
              <div className="actions"><button className="veto" onClick={() => act('requests/{id}/veto', r.request_id)}>შენაძენის გაუქმება</button></div>
              <button className="link-btn" onClick={() => act('demo/requests/{id}/close-veto-window', r.request_id)}>დემო: ახლავე დახურე ფანჯარა</button>
            </RequestCard>
          ))}
          {!pending.length && !payable.length && !vetoable.length && !urgent.length && (
            <div className="note">ახლა თქვენგან არაფერია საჭირო. შენაძენები ავტომატურად მიდის წესების ფარგლებში.</div>
          )}
          {!!recent.length && <h3>ბოლო შენაძენები</h3>}
          {recent.map(r => (
            <div className="note" key={r.request_id}>
              <div className="t">{r.spender}: {r.cart.items.map(i => i.title_ka).join(', ')}</div>
              <div className="when">{gel(r.cart.total_tetri)}, {SHOP_NAMES[r.merchant_id] ?? r.merchant_id}. {REQUEST_STATE[r.state] ?? r.state}</div>
            </div>
          ))}
          {!!notes.length && <h3>შეტყობინებები</h3>}
          {notes.filter(n => n.severity !== 'urgent').slice(0, 8).map(n => (
            <div className="note" key={n.id}>
              <div className="t">{n.title}</div>
              <div>{n.body}</div>
              <div className="channel">{n.channel === 'sms' ? 'SMS' : 'Telegram'} (სიმულაცია), {time(n.at)}</div>
            </div>
          ))}
        </div>
        {tpay && (
          <div className="tpay">
            <iframe src={tpay} title="TBC tPay გადახდის გვერდი (სიმულაცია)" />
            <button className="close" onClick={() => { setTpay(null); loadReqs() }}>დახურვა</button>
          </div>
        )}
      </div>
    </div>
  )
}

function RequestCard({ r, note, children }: { r: Req; note?: string; children: React.ReactNode }) {
  const words = (r.spender_words ?? []).filter(w => w.length > 12 || !/^(კი|არა|ok)/i.test(w))
  return (
    <div className="req">
      <div className="top"><span>{r.spender}, {SHOP_NAMES[r.merchant_id] ?? r.merchant_id}</span><span>{time(r.created_at)}</span></div>
      <div className="what">{r.cart.items.map(i => `${i.title_ka} ×${i.qty}`).join(', ')}</div>
      <div className="amount">{gel(r.cart.total_tetri)}</div>
      {!!words.length && <blockquote>{words.map((w, i) => <div key={i}>„{w}“</div>)}</blockquote>}
      {r.justification && <div className="why">აგენტი: {r.justification}</div>}
      {!!r.reasons_ka?.length && <div className="why">რატომ გეკითხებით: {r.reasons_ka.join(' ')}</div>}
      {r.state === 'PENDING_APPROVAL' && (r.quorum ?? 1) > 1 && (
        <div className="why">საჭიროა {r.quorum} დადასტურება. უკვე: {(r.approved_by ?? []).join(', ') || 'არავის'}</div>
      )}
      {note && <div className="why">{note}</div>}
      {children}
    </div>
  )
}
