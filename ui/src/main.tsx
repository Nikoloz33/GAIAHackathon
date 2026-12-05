import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, NavLink, Route, Routes } from 'react-router-dom'
import { type Org, get, post } from './api'
import { AuditPanel } from './components/AuditPanel'
import { Chat } from './components/Chat'
import { Phone } from './components/Phone'
import { Sponsor } from './components/Sponsor'
import { PRODUCT } from './i18n'
import './styles.css'

const DEFAULT_APPROVER: Record<string, string> = { org_family: 'm_fam_owner', org_school: 'm_sch_director' }

function App() {
  const [orgs, setOrgs] = useState<Org[]>([])
  const [orgId, setOrgId] = useState('org_family')
  const [spender, setSpender] = useState('')
  const [approver, setApprover] = useState('')
  const [epoch, setEpoch] = useState(0) // bump to restart sessions after a demo reset
  const [msg, setMsg] = useState('')

  useEffect(() => {
    get<{ orgs: Org[] }>('/api/control/v1/orgs').then(r => setOrgs(r.orgs)).catch(() => setMsg('სერვისები არ მუშაობს. გაუშვით: uv run python -m scripts.dev up'))
  }, [epoch])

  const org = orgs.find(o => o.org_id === orgId)
  useEffect(() => {
    if (!org) return
    setSpender(org.members.find(m => m.roles.includes('spender'))?.member_id ?? '')
    setApprover(DEFAULT_APPROVER[org.org_id] ?? org.members.find(m => m.roles.includes('approver'))?.member_id ?? '')
  }, [org?.org_id, epoch])

  async function reset() {
    setMsg('ვანულებ დემოს')
    await post('/api/control/v1/demo/reset')
    await post('/api/agent/v1/demo/reset')
    setMsg(''); setEpoch(e => e + 1)
  }

  async function setCard(kind: 'ok' | 'nsf') {
    if (!org) return
    for (const shop of org.merchants) {
      await post('/api/merchants/demo/saved-cards', { merchant_id: shop, org_id: org.org_id, rec_id: `rec_${kind}_${org.org_id}_${shop}` })
    }
    setMsg(kind === 'nsf' ? 'სპონსორის ბარათზე თანხა არ არის (სიმულაცია)' : 'ბარათი აღდგენილია')
    setTimeout(() => setMsg(''), 4000)
  }

  return (
    <BrowserRouter>
      <header className="bar">
        <div className="brand">
          <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="13" fill="none" stroke="var(--gold)" strokeWidth="3" /><circle cx="16" cy="16" r="6" fill="var(--lapis)" /></svg>
          {PRODUCT}
        </div>
        <div className="orgs" role="group" aria-label="ორგანიზაცია">
          {orgs.map(o => <button key={o.org_id} aria-pressed={o.org_id === orgId} onClick={() => setOrgId(o.org_id)}>{o.name}</button>)}
        </div>
        {org && (
          <select value={spender} onChange={e => setSpender(e.target.value)} aria-label="ვინ ყიდულობს">
            {org.members.filter(m => m.roles.includes('spender')).map(m => <option key={m.member_id} value={m.member_id}>{m.display_name}</option>)}
          </select>
        )}
        <nav className="nav"><NavLink to="/" end>დემო</NavLink><NavLink to="/sponsor">სპონსორი</NavLink></nav>
        <span className="spacer" />
        {msg && <span className="err" role="status">{msg}</span>}
        <button className="ghost" onClick={() => setCard('nsf')} title="სიმულაცია: ბარათი უარს იტყვის">ბარათი: თანხა არ არის</button>
        <button className="ghost" onClick={() => setCard('ok')}>ბარათი: აღდგენა</button>
        <button className="ghost" onClick={reset}>დემო თავიდან</button>
      </header>
      {org && spender && (
        <Routes>
          <Route path="/" element={
            <main className="demo" key={`${orgId}-${epoch}`}>
              <section aria-label="მყიდველი"><Chat memberId={spender} key={spender} /></section>
              <section aria-label="დამმტკიცებელი">
                <div className="col-head"><strong>დამმტკიცებლის ტელეფონი</strong></div>
                {approver && <Phone org={org} memberId={approver} onMember={setApprover} />}
              </section>
              <section aria-label="აუდიტი"><AuditPanel orgId={orgId} /></section>
            </main>
          } />
          <Route path="/spender" element={<main className="demo" style={{ gridTemplateColumns: '1fr' }}><section><Chat memberId={spender} key={`${spender}-${epoch}`} /></section></main>} />
          <Route path="/phone" element={approver ? <Phone org={org} memberId={approver} onMember={setApprover} /> : null} />
          <Route path="/sponsor" element={<Sponsor org={org} key={`${orgId}-${epoch}`} />} />
        </Routes>
      )}
    </BrowserRouter>
  )
}

createRoot(document.getElementById('root')!).render(<App />)
