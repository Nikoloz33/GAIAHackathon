import { useEffect, useRef, useState } from 'react'
import { type AgentEvent, gel, listen, post, postStream, SHOP_NAMES } from '../api'
import { ORDER_STATUS, TOOL_ACTIVITY } from '../i18n'
import { MandateSeal } from './MandateSeal'

type Entry =
  | { kind: 'user' | 'assistant'; text: string }
  | { kind: 'note'; text: string }
  | { kind: 'activity'; id: string; label: string; state: 'running' | 'done' | 'bad' | 'shield'; detail?: string }
  | { kind: 'card'; card: any }

type Session = { session_id: string; member_name: string; org_name: string; tone: string }

const EVENT_NAMES = ['turn_started', 'text_delta', 'text_break', 'tool_started', 'tool_done', 'card', 'done', 'error']

function activityLabel(full: string): string {
  const [server, tool] = full.includes('__') ? full.split('__') : ['', full]
  const shop = SHOP_NAMES[server] ?? server
  return (TOOL_ACTIVITY[tool] ?? (() => tool))(shop)
}

export function Chat({ memberId }: { memberId: string }) {
  const [session, setSession] = useState<Session | null>(null)
  const [entries, setEntries] = useState<Entry[]>([])
  const [busy, setBusy] = useState(false)
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const scroller = useRef<HTMLDivElement>(null)
  const open = useRef(false) // is the last assistant entry still receiving text?
  const [tracks, setTracks] = useState<Record<string, string>>({}) // request_id -> latest payment state (from Control)

  // One session per spender; everything is rendered from the session's event stream (includes turns that
  // start on their own, e.g. when an approval arrives).
  useEffect(() => {
    let close = () => {}
    let cancelled = false
    setEntries([]); setSession(null); setError(''); setTracks({})
    post<Session>('/api/agent/v1/chat/sessions', { member_id: memberId })
      .then(s => {
        if (cancelled) return
        setSession(s)
        const a = listen(`/api/agent/v1/chat/sessions/${s.session_id}/events`, onEvent, EVENT_NAMES)
        const b = listen(`/api/control/v1/events/stream?session_id=${s.session_id}`, ev => {
          if (ev.type === 'request.updated') setTracks(t => ({ ...t, [ev.request_id]: ev.state }))
        }, ['request.updated'])
        close = () => { a(); b() }
      })
      .catch(e => setError(`აგენტთან კავშირი ვერ დამყარდა (${e.message}). გაუშვით სერვისები: uv run python -m scripts.dev up`))
    return () => { cancelled = true; close() }
  }, [memberId])

  useEffect(() => { scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: 'smooth' }) }, [entries])

  function onEvent(ev: AgentEvent) {
    const add = (...items: Entry[]) => setEntries(prev => [...prev, ...items])
    switch (ev.type) {
      case 'turn_started':
        open.current = false
        setBusy(true)
        if (ev.system_event) add({ kind: 'note', text: 'გადახდის სტატუსი შეიცვალა' })
        break
      case 'text_delta': {
        const append = open.current
        open.current = true
        setEntries(prev => {
          const last = prev[prev.length - 1]
          if (append && last?.kind === 'assistant') return [...prev.slice(0, -1), { ...last, text: last.text + ev.text }]
          return [...prev, { kind: 'assistant', text: ev.text }]
        })
        break
      }
      case 'text_break':
        open.current = false
        break
      case 'tool_started':
        open.current = false
        add({ kind: 'activity', id: ev.id, label: activityLabel(ev.name), state: 'running' })
        break
      case 'tool_done':
        setEntries(prev => {
          const next = prev.map(e => (e.kind === 'activity' && e.id === ev.id ? { ...e, state: ev.ok ? 'done' : 'bad' } as Entry : e))
          if (ev.firewall) next.push({ kind: 'activity', id: `${ev.id}-fw`, label: 'გამყიდველის ტექსტში ინსტრუქცია იყო. ფაირვოლმა ამოიღო', state: 'shield' })
          return next
        })
        break
      case 'card':
        open.current = false
        add({ kind: 'card', card: ev.card })
        break
      case 'done':
        open.current = false
        setBusy(false)
        break
    }
  }

  async function send(t: string) {
    const msg = t.trim()
    if (!msg || !session || busy) return
    setText('')
    setEntries(prev => [...prev, { kind: 'user', text: msg }])
    open.current = false
    setBusy(true)
    try {
      await postStream(`/api/agent/v1/chat/sessions/${session.session_id}/messages`, { text: msg }, () => {})
    } catch (e: any) {
      setError(`შეტყობინება ვერ გაიგზავნა (${e.message})`)
      setBusy(false)
    }
  }

  // the live payment track goes under the latest decision for each request only
  const lastDecision: Record<string, number> = {}
  entries.forEach((e, i) => { if (e.kind === 'card' && e.card.type === 'decision') lastDecision[e.card.request_id] = i })
  const lastAssistant = [...entries].reverse().find(e => e.kind === 'assistant' || e.kind === 'user')
  const offerYesNo = !busy && lastAssistant?.kind === 'assistant' && lastAssistant.text.trim().endsWith('?')

  return (
    <>
      <div className="col-head">
        <strong>{session?.member_name ?? '…'}</strong>
        <span>{session?.org_name}</span>
      </div>
      <div className="chat" ref={scroller} aria-live="polite">
        {!entries.length && !error && (
          <div className="empty-chat">
            <div className="who">გამარჯობა{session ? `, ${session.member_name}` : ''}</div>
            მითხარით, რა გჭირდებათ. მოვძებნი მაღაზიებში, შევადარებ და ავგიხსნით, რომელს ვირჩევ.
          </div>
        )}
        {error && <div className="err">{error}</div>}
        {entries.map((e, i) => <EntryView key={i} e={e} tracks={tracks} showTrack={lastDecision[(e as any).card?.request_id] === i} />)}
      </div>
      <div className="composer">
        {offerYesNo && (
          <div className="quick">
            <button onClick={() => send('კი, ვიყიდოთ')}>კი, ვიყიდოთ</button>
            <button onClick={() => send('არა, სხვა მაჩვენე')}>არა, სხვა მაჩვენე</button>
          </div>
        )}
        <form onSubmit={ev => { ev.preventDefault(); send(text) }}>
          <input value={text} onChange={e => setText(e.target.value)} placeholder="დაწერეთ, რა გჭირდებათ" aria-label="შეტყობინება" disabled={!session} />
          <button className="send" disabled={!session || busy || !text.trim()}>გაგზავნა</button>
        </form>
      </div>
    </>
  )
}

const STEPS = [
  { key: 'AUTHORIZED', label: 'მანდატი გაიცა', bank: '' },
  { key: 'HELD', label: 'თანხა დაიბლოკა', bank: 'TBC: WaitingConfirm, ბანკთან გადამოწმებული' },
  { key: 'CAPTURED', label: 'გადახდილია', bank: 'TBC: Succeeded' },
]
const RANK: Record<string, number> = { PENDING_APPROVAL: -1, QUEUED: -1, AUTHORIZED: 0, EXECUTING: 0, AWAITING_PAYER: 0, HELD: 1, CAPTURED: 2, PARTIALLY_REFUNDED: 2, REFUNDED: 2 }
const STOPPED: Record<string, string> = {
  FAILED: 'ბარათმა უარი თქვა (TBC: Failed). ფული არ ჩამოჭრილა',
  VOIDED: 'გაუქმდა. დაბლოკილი თანხა გათავისუფლდა',
  REJECTED: 'დამმტკიცებელმა უარი თქვა',
  EXPIRED: 'ვადა გავიდა',
  AWAITING_PAYER: 'ელოდება გადახდას TBC-ის გვერდზე სპონსორის ტელეფონზე',
}

/** Live payment progress for one request, driven by Control's state machine (never by the agent's words). */
function PaymentTrack({ state }: { state: string }) {
  const rank = RANK[state] ?? -1
  return (
    <div className="track" aria-label="გადახდის მდგომარეობა">
      {STEPS.map((s, i) => (
        <div key={s.key} className={`step${i <= rank ? ' on' : ''}`}>
          <span className="pip" />
          <span>{s.label}{i <= rank && s.bank && <small>{s.bank}</small>}</span>
        </div>
      ))}
      {STOPPED[state] && <div className={`stopped${state === 'AWAITING_PAYER' ? ' wait' : ''}`}>{STOPPED[state]}</div>}
    </div>
  )
}

function EntryView({ e, tracks, showTrack }: { e: Entry; tracks: Record<string, string>; showTrack: boolean }) {
  if (e.kind === 'user' || e.kind === 'assistant') return <div className={`msg ${e.kind}`}>{e.text}</div>
  if (e.kind === 'note') return <div className="msg system-note">{e.text}</div>
  if (e.kind === 'activity')
    return <div className={`activity ${e.state === 'running' ? '' : e.state}`}><span className="dot" />{e.label}{e.state === 'bad' && ': ვერ მოხერხდა'}</div>
  if (e.kind !== 'card') return null
  const c = e.card
  if (c.type === 'products') {
    if (!c.items?.length) return <div className="activity done"><span className="dot" />{SHOP_NAMES[c.merchant_id] ?? c.merchant_id}: შესაბამისი ნივთი არ არის</div>
    return (
      <div className="products">
        {c.items.map((p: any) => (
          <div className="product" key={p.id}>
            <div className="shop">{SHOP_NAMES[c.merchant_id] ?? c.merchant_id}, მიტანა {p.delivery_days} დღეში</div>
            <div className="t">{p.title_ka}</div>
            <div className="p">{gel(p.price_tetri)}</div>
          </div>
        ))}
      </div>
    )
  }
  if (c.type === 'cart')
    return (
      <div className="receipt">
        {(c.items ?? []).map((it: any) => (
          <div className="row" key={it.product_id}><span>{it.title_ka} ×{it.qty}</span><span>{gel(it.line_total_tetri)}</span></div>
        ))}
        <div className="row"><span>მიტანა</span><span>{gel(c.shipping)}</span></div>
        <div className="row total"><span>სულ, {SHOP_NAMES[c.merchant_id] ?? c.merchant_id}</span><span>{gel(c.total)}</span></div>
      </div>
    )
  if (c.type === 'decision') {
    if (!['AUTHORIZED', 'PENDING_APPROVAL', 'DENIED', 'QUEUED', 'REJECTED', 'EXPIRED'].includes(c.state)) return null
    const live = tracks[c.request_id] ?? c.state
    return (
      <div className="decision">
        <MandateSeal d={c} />
        {showTrack && c.state !== 'DENIED' && <PaymentTrack state={live} />}
      </div>
    )
  }
  if (c.type === 'order' || c.type === 'return') {
    const ok = ['HELD', 'PAID', 'CAPTURED', 'REFUNDED', 'PARTIALLY_REFUNDED'].includes(c.status)
    const bad = ['FAILED', 'VOIDED'].includes(c.status)
    return <div className={`order ${ok ? 'ok' : bad ? 'bad' : ''}`}>შეკვეთა: {ORDER_STATUS[c.status] ?? c.status}</div>
  }
  if (c.type === 'alert') return <div className="order bad">სპონსორს გაეგზავნა გაფრთხილება</div>
  return null
}
