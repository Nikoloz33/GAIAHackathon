// Thin client for our own backends (via the Vite proxy). The bank API is never called from the browser.

export type Member = { member_id: string; org_id: string; display_name: string; roles: string[]; profile?: { tone?: string } }
export type Org = { org_id: string; name: string; name_en?: string; kind?: string; merchants: string[]; members: Member[] }
export type AgentEvent = { type: string; [k: string]: any }

export const SHOP_NAMES: Record<string, string> = { zoommer: 'ზუმერი', extra: 'ექსტრა', dressup: 'დრესაპი', alta: 'ალტა' }

async function j<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText
    try { detail = (await res.json()).detail ?? detail } catch { /* not json */ }
    throw new Error(`${res.status}: ${detail}`)
  }
  return res.json() as Promise<T>
}

export const get = <T,>(url: string, member?: string) =>
  fetch(url, { headers: member ? { 'X-Demo-Member': member } : {} }).then(r => j<T>(r))

export const post = <T,>(url: string, body: unknown = {}, member?: string) =>
  fetch(url, {
    method: 'POST',
    headers: { 'content-type': 'application/json', ...(member ? { 'X-Demo-Member': member } : {}) },
    body: JSON.stringify(body),
  }).then(r => j<T>(r))

/** POST that answers with an SSE stream (one agent turn). */
export async function postStream(url: string, body: unknown, onEvent: (e: AgentEvent) => void): Promise<void> {
  const res = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })
  if (!res.ok || !res.body) throw new Error(`${res.status}`)
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true })
    let i
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim()
      buf = buf.slice(i + 1)
      if (line.startsWith('data:')) {
        try { onEvent(JSON.parse(line.slice(5))) } catch { /* partial line */ }
      }
    }
  }
}

/** GET SSE stream; returns a close function. Listens to every named event. */
export function listen(url: string, onEvent: (e: AgentEvent) => void, names: string[]): () => void {
  const es = new EventSource(url)
  const handler = (m: MessageEvent) => { try { onEvent(JSON.parse(m.data)) } catch { /* ignore */ } }
  names.forEach(n => es.addEventListener(n, handler as EventListener))
  es.onmessage = handler
  return () => es.close()
}

export const gel = (tetri?: number | null) => (tetri == null ? '' : `${(tetri / 100).toFixed(2)} ₾`)

export const time = (iso?: string) => (iso ? new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }) : '')
