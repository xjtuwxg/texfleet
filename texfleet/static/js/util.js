// Small DOM and formatting helpers shared by the UI.

export const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
export const modKey = isMac ? '⌘' : 'Ctrl';

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (v === true) el.setAttribute(k, '');
      else el.setAttribute(k, v);
    }
  }
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

// Replace an element's children; null/false entries are skipped and arrays flattened.
export function fill(el, ...kids) {
  clear(el);
  for (const c of kids.flat(Infinity)) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}

export function toast(msg, kind = 'info', ms = 3500) {
  const host = document.getElementById('toasts');
  const el = h('div', { class: `toast ${kind}` }, msg);
  host.append(el);
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 300); }, ms);
  return el;
}

export function relTime(ts) {
  if (!ts) return '';
  const s = Date.now() / 1000 - ts;
  if (s < 45) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  if (s < 86400 * 30) return `${Math.round(s / 86400)}d ago`;
  return new Date(ts * 1000).toLocaleDateString();
}

export function fmtSize(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function debounce(fn, ms) {
  let t = null;
  const d = (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  d.cancel = () => clearTimeout(t);
  return d;
}

export const basename = (p) => p.replace(/\/+$/, '').split('/').pop();
export const dirname = (p) => { const i = p.replace(/\/+$/, '').lastIndexOf('/'); return i <= 0 ? '/' : p.slice(0, i); };
export const joinPath = (a, b) => (a.endsWith('/') ? a + b : `${a}/${b}`);
export function relPath(path, base) {
  if (path === base) return '';
  return path.startsWith(base + '/') ? path.slice(base.length + 1) : path;
}
export function tildify(p, home) {
  return home && (p === home || p.startsWith(home + '/')) ? '~' + p.slice(home.length) : p;
}
export const ext = (p) => { const b = basename(p); const i = b.lastIndexOf('.'); return i > 0 ? b.slice(i + 1).toLowerCase() : ''; };

export const store = {
  get(k, d) { try { const v = localStorage.getItem('texfleet.' + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem('texfleet.' + k, JSON.stringify(v)); } catch (e) { /* quota */ } },
};

// ---------------------------------------------------------------- modal dialogs

export function modal(content, { onClose, wide } = {}) {
  const box = h('div', { class: 'modal' + (wide ? ' wide' : '') }, content);
  const back = h('div', { class: 'modal-back' }, box);
  const close = () => { back.remove(); document.removeEventListener('keydown', esc, true); onClose && onClose(); };
  const esc = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } };
  back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
  document.addEventListener('keydown', esc, true);
  document.body.append(back);
  return { el: box, close };
}

export function askText(title, value = '', { placeholder = '', ok = 'OK', select } = {}) {
  return new Promise((resolve) => {
    let done = false;
    const input = h('input', { type: 'text', value, placeholder, spellcheck: 'false' });
    const finish = (v) => { if (!done) { done = true; m.close(); resolve(v); } };
    const form = h('form', { class: 'dialog', onsubmit: (e) => { e.preventDefault(); finish(input.value.trim()); } },
      h('h3', null, title), input,
      h('div', { class: 'dialog-buttons' },
        h('button', { type: 'button', onclick: () => finish(null) }, 'Cancel'),
        h('button', { type: 'submit', class: 'primary' }, ok)));
    const m = modal(form, { onClose: () => { if (!done) { done = true; resolve(null); } } });
    setTimeout(() => {
      input.focus();
      if (select) input.setSelectionRange(select[0], select[1]); else input.select();
    }, 0);
  });
}

export function confirmBox(title, text, ok = 'OK', danger = false) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; m.close(); resolve(v); } };
    const okBtn = h('button', { class: danger ? 'danger' : 'primary', onclick: () => finish(true) }, ok);
    const m = modal(h('div', { class: 'dialog' }, h('h3', null, title), text ? h('p', null, text) : null,
      h('div', { class: 'dialog-buttons' }, h('button', { onclick: () => finish(false) }, 'Cancel'), okBtn)),
      { onClose: () => { if (!done) { done = true; resolve(false); } } });
    setTimeout(() => okBtn.focus(), 0);
  });
}

export function contextMenu(x, y, items) {
  document.querySelectorAll('.ctx-menu').forEach((m) => m.remove());
  const menu = h('div', { class: 'ctx-menu' }, items.filter(Boolean).map((it) => it === '-' ? h('hr') :
    h('button', { class: it.danger ? 'danger' : '', onclick: () => { menu.remove(); it.run(); } }, it.label)));
  document.body.append(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.min(x, innerWidth - r.width - 4)}px`;
  menu.style.top = `${Math.min(y, innerHeight - r.height - 4)}px`;
  const off = (e) => { if (!menu.contains(e.target)) { menu.remove(); document.removeEventListener('mousedown', off, true); } };
  setTimeout(() => document.addEventListener('mousedown', off, true), 0);
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast('Copied'); } catch (e) {
    // http:// origins other than localhost have no clipboard API.
    const ta = h('textarea', null, text); document.body.append(ta); ta.select();
    try { document.execCommand('copy'); toast('Copied'); } catch (e2) { toast('Copy failed', 'error'); }
    ta.remove();
  }
}

// ---------------------------------------------------------------- fuzzy matching

export function fuzzyScore(query, text) {
  // Subsequence match; rewards consecutive runs, word starts and the basename.
  query = query.toLowerCase();
  const t = text.toLowerCase();
  const baseStart = t.lastIndexOf('/') + 1;
  let qi = 0, score = 0, run = 0, prev = -2;
  const hits = [];
  for (let i = 0; i < t.length && qi < query.length; i++) {
    if (t[i] === query[qi]) {
      run = prev === i - 1 ? run + 1 : 1;
      score += 1 + run * 2;
      if (i === 0 || '/_-. '.includes(t[i - 1])) score += 4;
      if (i >= baseStart) score += 2;
      hits.push(i); prev = i; qi++;
    }
  }
  if (qi < query.length) return null;
  return { score: score - t.length * 0.02, hits };
}

export function highlightHits(text, hits) {
  const set = new Set(hits);
  const out = [];
  let buf = '', inHit = false;
  for (let i = 0; i < text.length; i++) {
    const hit = set.has(i);
    if (hit !== inHit) { if (buf) out.push(inHit ? h('b', null, buf) : buf); buf = ''; inHit = hit; }
    buf += text[i];
  }
  if (buf) out.push(inHit ? h('b', null, buf) : buf);
  return out;
}

// ---------------------------------------------------------------- diffs

export function seqDiff(A, B) {
  // Myers diff of two arrays; returns [{op:' '|'-'|'+', text}]. Falls back to a block replace if huge.
  let s = 0;
  while (s < A.length && s < B.length && A[s] === B[s]) s++;
  let ea = A.length, eb = B.length;
  while (ea > s && eb > s && A[ea - 1] === B[eb - 1]) { ea--; eb--; }
  const a2 = A.slice(s, ea), b2 = B.slice(s, eb);
  const head = A.slice(0, s).map((t) => ({ op: ' ', text: t }));
  const tail = A.slice(ea).map((t) => ({ op: ' ', text: t }));
  const N = a2.length, M = b2.length, MAX = N + M;
  let mid;
  if (N * M > 4e6) {
    mid = a2.map((t) => ({ op: '-', text: t })).concat(b2.map((t) => ({ op: '+', text: t })));
  } else {
    const v = new Int32Array(2 * MAX + 2), trace = [];
    let done = false;
    for (let d = 0; d <= MAX && !done; d++) {
      trace.push(v.slice());
      for (let k = -d; k <= d; k += 2) {
        let x = (k === -d || (k !== d && v[MAX + k - 1] < v[MAX + k + 1])) ? v[MAX + k + 1] : v[MAX + k - 1] + 1;
        let y = x - k;
        while (x < N && y < M && a2[x] === b2[y]) { x++; y++; }
        v[MAX + k] = x;
        if (x >= N && y >= M) { done = true; break; }
      }
    }
    mid = [];
    let x = N, y = M;
    for (let d = trace.length - 1; d >= 0 && (x > 0 || y > 0); d--) {
      const vv = trace[d], k = x - y;
      const pk = (k === -d || (k !== d && vv[MAX + k - 1] < vv[MAX + k + 1])) ? k + 1 : k - 1;
      const px = vv[MAX + pk], py = px - pk;
      while (x > px && y > py) { mid.push({ op: ' ', text: a2[--x] }); y--; }
      if (d > 0) { if (x === px) mid.push({ op: '+', text: b2[--y] }); else mid.push({ op: '-', text: a2[--x] }); }
    }
    mid.reverse();
  }
  return head.concat(mid, tail);
}

export const lineDiff = (a, b) => seqDiff(a.split('\n'), b.split('\n'));

// Word-level diff for prose: words, whitespace runs and punctuation are separate tokens.
// Adjacent pieces with the same op are merged.
export function wordDiff(a, b) {
  const tok = (s) => s.match(/\s+|\\[a-zA-Z@]+\*?|[\p{L}\p{N}_'’-]+|[^\s]/gu) || [];
  const segs = [];
  for (const p of seqDiff(tok(a), tok(b))) {
    const last = segs[segs.length - 1];
    if (last && last.op === p.op) last.text += p.text; else segs.push({ ...p });
  }
  // Group nearby changes into one "old phrase → new phrase" pair: unchanged whitespace between two
  // changes is folded into both sides, so the result reads as phrases, not interleaved fragments.
  const out = [];
  let del = '', ins = '';
  const flush = () => { if (del) out.push({ op: '-', text: del }); if (ins) out.push({ op: '+', text: ins }); del = ins = ''; };
  segs.forEach((p, i) => {
    if (p.op === '-') del += p.text;
    else if (p.op === '+') ins += p.text;
    else if ((del || ins) && !p.text.trim() && segs[i + 1] && segs[i + 1].op !== ' ') { del += p.text; ins += p.text; }
    else { flush(); out.push(p); }
  });
  flush();
  return out;
}
