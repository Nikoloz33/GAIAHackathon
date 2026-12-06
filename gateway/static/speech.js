// Spoken replies for the spender page: the reply is written and spoken at the same time.
//
// The agent's text streams in; it is cut into chunks at sentence ends (the first chunk short, so the voice starts
// quickly; later ones longer, so fewer separate TTS calls and a steadier voice). Each chunk is sent to /shop/api/tts
// at once (prefetch) and its PCM streams back; chunks play gaplessly through Web Audio in order, and each chunk's text
// appears in step with its audio. Without TTS (off, muted, or a chunk failed) the same text is typed out instead.
(() => {
  const FIRST_MIN = 20, NEXT_MIN = 160, TYPE_CPS = 55, EST_CPS = 14, PREBUFFER_S = 0.25;
  const S = { csrf: '', tts: false, muted: localStorage.getItem('mandati.muted') === '1', ctx: null, queue: [], nextAt: 0,
              sources: new Set(), aborts: new Set(), segs: [], raf: 0, onState: () => {} };

  function ctx() {
    if (!S.ctx) { const C = window.AudioContext || window.webkitAudioContext; if (!C) return null; S.ctx = new C() }
    if (S.ctx.state === 'suspended') S.ctx.resume().catch(() => {});
    return S.ctx;
  }
  // Browsers only allow audio after a user gesture: unlock on the first click / key press.
  const unlock = () => { if (S.tts && !S.muted) ctx() };
  ['pointerdown', 'keydown'].forEach(t => document.addEventListener(t, unlock, { capture: true, passive: true }));

  const speaking = () => S.tts && !S.muted && !!ctx();

  // ------------------------------------------------------------ audio: one TTS request per chunk, played in order
  function fetchAudio(seg) {
    const ac = new AbortController(); S.aborts.add(ac);
    seg.pcm = []; seg.buffered = 0; seg.rate = 24000;
    fetch('/shop/api/tts', { method: 'POST', signal: ac.signal, headers: { 'X-CSRF': S.csrf, 'Content-Type': 'application/json' },
                            body: JSON.stringify({ text: seg.text }) })
      .then(async r => {
        if (!r.ok || !r.body) throw new Error('tts ' + r.status);
        seg.rate = +(r.headers.get('x-sample-rate') || 24000);
        const rd = r.body.getReader(); let rest = null;
        for (;;) {
          const { value, done } = await rd.read(); if (done) break;
          let bytes = value;
          if (rest) { const m = new Uint8Array(rest.length + bytes.length); m.set(rest); m.set(bytes, rest.length); bytes = m; rest = null }
          if (bytes.length % 2) { rest = bytes.slice(-1); bytes = bytes.slice(0, -1) }
          if (!bytes.length) continue;
          const i16 = new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2), f = new Float32Array(i16.length);
          for (let k = 0; k < i16.length; k++) f[k] = i16[k] / 32768;
          seg.pcm.push(f); seg.buffered += f.length / seg.rate; pump();
        }
        seg.done = true; pump();
      })
      .catch(e => { if (e.name !== 'AbortError') { seg.failed = seg.buffered === 0; seg.done = true; pump() } })
      .finally(() => S.aborts.delete(ac));
  }

  // Schedule the current chunk's audio right after what is already playing; then move on to the next chunk.
  function pump() {
    const c = S.ctx;
    while (S.queue.length) {
      const seg = S.queue[0];
      if (seg.done && seg.buffered === 0) seg.failed = true;  // the voice returned nothing: show the text anyway
      if (seg.silent || seg.failed) {  // no audio: type it out at reading speed, in its turn
        const at = Math.max(S.nextAt, now()); seg.startAt = seg.startAt ?? at;
        seg.endAt = seg.startAt + seg.text.length / TYPE_CPS; S.nextAt = seg.endAt; S.queue.shift(); continue;
      }
      if (seg.startAt === undefined && !seg.done && seg.buffered < PREBUFFER_S) break;  // small cushion against gaps
      while (seg.pcm.length) {
        const f = seg.pcm.shift(), b = c.createBuffer(1, f.length, seg.rate); b.copyToChannel(f, 0);
        const src = c.createBufferSource(); src.buffer = b; src.connect(c.destination);
        const at = Math.max(S.nextAt, c.currentTime + 0.04); src.start(at);
        S.sources.add(src); src.onended = () => S.sources.delete(src);
        if (seg.startAt === undefined) seg.startAt = at;
        S.nextAt = at + b.duration; seg.endAt = S.nextAt;
      }
      if (!seg.done) break;
      S.queue.shift();
    }
    tick();
  }

  const now = () => (S.ctx ? S.ctx.currentTime : performance.now() / 1000);

  // ------------------------------------------------------------ text: reveal each chunk while its audio plays
  function tick() { if (!S.raf) S.raf = requestAnimationFrame(frame) }
  function frame() {
    S.raf = 0; const t = now(); let pending = false;
    for (const seg of S.segs) {
      let shown = 0;
      if (seg.startAt !== undefined && t >= seg.startAt) {
        const est = seg.text.length / (seg.silent || seg.failed ? TYPE_CPS : EST_CPS);
        const dur = seg.done || seg.silent || seg.failed ? Math.max(seg.endAt - seg.startAt, 0.01) : Math.max(seg.endAt - seg.startAt, est);
        shown = Math.min(1, (t - seg.startAt) / dur);
      }
      seg.shown = Math.round(seg.text.length * shown);
      if (shown < 1) pending = true;
    }
    for (const r of new Set(S.segs.map(s => s.reply))) r.render();
    S.segs = S.segs.filter(s => s.shown < s.text.length || !s.reply.closed);
    if (pending) tick(); else S.onState(false);
  }

  // ------------------------------------------------------------ one reply (may span several bubbles: text before a tool call, then the answer)
  class Reply {
    constructor(mkBubble) { this.mk = mkBubble; this.bubbles = []; this.cur = null; this.closed = false; this.first = true }
    push(delta) {
      if (!delta) return;
      if (!this.cur) { this.cur = { el: this.mk(), full: '', buf: '', segs: [] }; this.bubbles.push(this.cur) }
      this.cur.full += delta; this.cur.buf += delta; this.cut(false);
    }
    brk() { if (this.cur) { this.cut(true); this.cur = null } }
    end(fallback) {
      if (!this.bubbles.length && fallback) this.push(fallback);
      this.brk(); this.closed = true; tick();
    }
    text() { return this.bubbles.map(b => b.full).join('\n').trim() }
    // cut the buffer at the last sentence end that makes a chunk long enough (or everything, when forced)
    cut(force) {
      const b = this.cur; if (!b) return;
      for (;;) {
        const min = this.first ? FIRST_MIN : NEXT_MIN; let cutAt = -1;
        const re = /[.!?…](?=\s)|\n/g; let m;  // whole sentences only: a cut at ':' broke the intonation
        while ((m = re.exec(b.buf))) {
          if (m[0] !== '\n' && /(^|\s)\d+$/.test(b.buf.slice(0, m.index))) continue;  // "1." list number, not an end
          if (m.index + 1 >= min) { cutAt = m.index + 1; break }
        }
        if (cutAt < 0 && force && b.buf.trim()) cutAt = b.buf.length;
        if (cutAt < 0) return;
        const raw = b.buf.slice(0, cutAt); b.buf = b.buf.slice(cutAt);
        if (raw.trim()) this.add(b, raw);
        this.first = false;
        if (!b.buf) return;
      }
    }
    add(b, raw) {
      const seg = { reply: this, bubble: b, text: raw, shown: 0, silent: !speaking() };
      b.segs.push(seg); S.segs.push(seg); S.queue.push(seg); S.onState(true);
      if (!seg.silent) fetchAudio(seg); pump();
    }
    render() {
      for (const b of this.bubbles) {
        const txt = b.segs.map(s => s.text.slice(0, s.shown)).join('');
        if (txt.trim() && b.el.textContent !== txt.trimStart()) { b.el.textContent = txt.trimStart(); b.el.dispatchEvent(new Event('reveal', { bubbles: true })) }
        b.el.classList.toggle('speaking', b.segs.some(s => s.shown < s.text.length));
      }
    }
    flush() { for (const b of this.bubbles) { if (b.buf.trim()) b.segs.push({ text: b.buf, shown: b.buf.length }); b.buf = ''; b.segs.forEach(s => s.shown = s.text.length) } this.render() }
  }

  // Stop talking now: silence the audio, cancel pending TTS, show every reply's full text.
  function stop() {
    S.aborts.forEach(a => a.abort()); S.aborts.clear();
    S.sources.forEach(s => { try { s.stop() } catch (_) {} }); S.sources.clear();
    const replies = new Set(S.segs.map(s => s.reply)); S.segs = []; S.queue = []; S.nextAt = 0;
    replies.forEach(r => r.flush()); S.onState(false);
  }

  window.Speech = {
    init(o) { Object.assign(S, o) },
    reply: mk => new Reply(mk),
    stop,
    get on() { return S.tts && !S.muted },
    get available() { return S.tts },
    setMuted(m) { S.muted = m; localStorage.setItem('mandati.muted', m ? '1' : '0'); if (m) stop(); else ctx() },
  };
})();
