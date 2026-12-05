import { useEffect, useState } from 'react'
import { type Org, get, gel, SHOP_NAMES, time } from '../api'
import { CATEGORY, REQUEST_STATE, ruleText } from '../i18n'

type Allowance = {
  member: string; has_policy: boolean; budget?: { period: string; limit_tetri: number; spent_tetri: number; pending_tetri: number; remaining_tetri: number }
  approval_rules_ka?: string[]; categories_allowed?: string[]; merchants?: string[]; per_item_max_tetri?: number
}

export function Sponsor({ org }: { org: Org }) {
  const spenders = org.members.filter(m => m.roles.includes('spender'))
  const [allow, setAllow] = useState<Record<string, Allowance>>({})
  const [reqs, setReqs] = useState<any[]>([])

  useEffect(() => {
    spenders.forEach(m => get<Allowance>(`/api/control/v1/members/${m.member_id}/allowance`).then(a => setAllow(p => ({ ...p, [m.member_id]: a }))))
    get<{ requests: any[] }>(`/api/control/v1/requests?org_id=${org.org_id}`).then(r => setReqs(r.requests))
  }, [org.org_id])

  const first = allow[spenders[0]?.member_id]
  return (
    <div className="sponsor">
      <section>
        <h2>{org.name}: ბიუჯეტები ამ თვეში</h2>
        <div className="budget">
          {spenders.map(m => {
            const b = allow[m.member_id]?.budget
            if (!b) return <div className="m" key={m.member_id}>{m.display_name}: წესები არ არის</div>
            const pct = (x: number) => `${Math.min(100, (100 * x) / b.limit_tetri)}%`
            return (
              <div className="m" key={m.member_id}>
                <b>{m.display_name}</b>
                <div className="meter" aria-hidden="true"><span className="spent" style={{ width: pct(b.spent_tetri) }} /><span className="pending" style={{ width: pct(b.pending_tetri) }} /></div>
                <div>დახარჯული {gel(b.spent_tetri)}, მოლოდინში {gel(b.pending_tetri)}, დარჩა {gel(b.remaining_tetri)} / {gel(b.limit_tetri)}</div>
              </div>
            )
          })}
        </div>
      </section>
      {first?.has_policy && (
        <section>
          <h2>წესები</h2>
          <ul className="rules">
            {first.approval_rules_ka?.map((r, i) => <li key={i}>{ruleText(r)}</li>)}
            <li>ერთი ნივთი მაქსიმუმ {gel(first.per_item_max_tetri)}</li>
            <li>დაშვებული კატეგორიები: {first.categories_allowed?.map(c => CATEGORY[c] ?? c).join(', ')}</li>
            <li>მაღაზიები: {first.merchants?.map(s => SHOP_NAMES[s] ?? s).join(', ')}</li>
          </ul>
        </section>
      )}
      <section>
        <h2>შენაძენები</h2>
        <table>
          <thead><tr><th>დრო</th><th>ვინ</th><th>რა</th><th>მაღაზია</th><th>თანხა</th><th>სტატუსი</th></tr></thead>
          <tbody>
            {reqs.map(r => (
              <tr key={r.request_id}>
                <td>{time(r.created_at)}</td><td>{r.spender}</td><td>{r.cart.items.map((i: any) => `${i.title_ka} ×${i.qty}`).join(', ')}</td>
                <td>{SHOP_NAMES[r.merchant_id] ?? r.merchant_id}</td><td>{gel(r.cart.total_tetri)}</td><td>{REQUEST_STATE[r.state] ?? r.state}</td>
              </tr>
            ))}
            {!reqs.length && <tr><td colSpan={6}>შენაძენები ჯერ არ არის.</td></tr>}
          </tbody>
        </table>
        <p><a href={`/api/control/v1/ledger/export.csv?org_id=${org.org_id}`}>ლეჯერის ჩამოტვირთვა (CSV)</a></p>
      </section>
    </div>
  )
}
