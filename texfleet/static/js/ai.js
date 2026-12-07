// AI: revise LaTeX with the agent CLIs (Claude Code, Codex, opencode) installed on the paper's machine.
//
//   select text → ✦ button or ⌘K → preset or instruction → proposal shown as a diff under the passage
//   AI tab (bottom panel) → the paper session, what it has seen (context), and the activity feed
//
// Two modes: "quick" sends the passage with a little surrounding text; "session" resumes one long
// conversation per paper that has read the whole paper (see texfleet/agents.py).

import { h, clear, fill, toast, relTime, basename, relPath, store, confirmBox, copyText, wordDiff, modKey } from './util.js';

const PRESETS = [
  { label: 'Polish', instruction: 'Polish the writing: improve clarity and flow and fix grammar. Keep the meaning and all technical content.' },
  { label: 'Fix grammar', instruction: 'Fix grammar, spelling and punctuation only. Change as little as possible.', quick: true },
  { label: 'Concise', instruction: 'Make it more concise without losing information.' },
  { label: 'Academic', instruction: 'Make the tone more formal and precise, as expected at a top-tier venue.' },
  { label: 'Clarify', instruction: 'Make the argument clearer and easier to follow for a reviewer.' },
];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const fmtTok = (n) => (!n ? '0' : n >= 1e6 ? `${+(n / 1e6).toFixed(1)}M` : n >= 1000 ? `${Math.round(n / 1000)}k` : String(n));

export class AI {
  constructor(ws) {
    this.ws = ws;
    this.api = ws.api;
    this.enabled = false;
    this.agents = [];
    this.agent = store.get(`ai.agent.${ws.machine}`, null);
    this.mode = store.get('ai.mode', 'session');
    this.session = null;
    this.proposals = new Set();
    this.entries = [];
    this.el = h('div', { class: 'ai-panel' });
    this.sideEl = h('div', { class: 'ai-side' });
    this.feedEl = h('div', { class: 'ai-feed' });
    this.composer = this.buildComposer();
    this.el.append(h('div', { class: 'ai-wrap' }, this.sideEl, h('div', { class: 'ai-main' }, this.feedEl, this.composer)));
  }

  get ready() { return this.enabled && !!this.agent; }
  agentName(id = this.agent) { const a = this.agents.find((x) => x.id === id); return a ? a.name : id; }

  async init(refresh = false) {
    try {
      const r = await this.api.get('/ai/agents', refresh ? { refresh: '1' } : null);
      this.enabled = r.enabled;
      this.agents = r.agents;
    } catch (e) { this.enabled = false; this.agents = []; }
    const avail = this.agents.filter((a) => a.available);
    if (!avail.some((a) => a.id === this.agent)) this.agent = avail.length ? avail[0].id : null;
    this.renderSide();
    this.renderFeed();
    await this.refreshSession();
  }

  dispose() {
    this.disposed = true;
    this.hideButton();
    this.closePopover();
  }

  // ================================================================ session & context

  inPaper(path) { return !!(this.ws.paper && this.ws.paperFiles && this.ws.paperFiles.includes(path)); }

  async refreshSession() {
    if (!this.ready || !this.ws.paper) { this.session = null; this.renderSide(); return; }
    try { this.session = await this.api.get('/ai/session', { main: this.ws.paper, agent: this.agent }); } catch (e) { this.session = null; }
    this.renderSide();
    this.ws.decorateOutline && this.ws.decorateOutline();
  }

  setAgent(id) {
    this.agent = id;
    store.set(`ai.agent.${this.ws.machine}`, id);
    this.refreshSession();
  }

  setMode(m) { this.mode = m; store.set('ai.mode', m); this.renderSide(); }

  renderSide() {
    const el = this.sideEl;
    if (!this.enabled && !this.agents.length) {
      fill(el, h('div', { class: 'dim pad-s' }, 'AI is not available on this machine (disabled in its config, or texfleet is older there).'));
      return;
    }
    const avail = this.agents.filter((a) => a.available);
    if (!avail.length) {
      fill(el, h('div', { class: 'ai-empty' },
        h('p', null, h('b', null, `No AI agent found on ${this.ws.machine}.`)),
        h('p', { class: 'dim' }, 'texfleet runs the agent CLI you already use and are signed in to, on the machine where the paper lives: ',
          h('code', null, 'claude'), ', ', h('code', null, 'codex'), ' or ', h('code', null, 'opencode'), '. Install one there, then:'),
        h('button', { class: 'btn small', onclick: () => this.init(true) }, '↻ Look again')));
      return;
    }
    const sel = h('select', { class: 'ai-agent', title: 'Agent CLI on this machine', onchange: (e) => this.setAgent(e.target.value) },
      avail.map((a) => h('option', { value: a.id, selected: a.id === this.agent, title: `${a.path} ${a.version}` }, a.name)));
    const modeSel = h('div', { class: 'seg', title: 'Quick: one-off, with the passage and nearby text. Paper session: one conversation that has read the whole paper.' },
      [['session', 'Paper session'], ['quick', 'Quick']].map(([m, l]) =>
        h('button', { class: this.mode === m ? 'on' : '', onclick: () => this.setMode(m) }, l)));
    fill(el, h('div', { class: 'ai-row' }, sel, modeSel), this.renderContext());
  }

  renderContext() {
    const s = this.session, ws = this.ws;
    if (!ws.paper) return h('div', { class: 'dim small' }, 'No LaTeX document: only quick requests.');
    if (!s) return h('div', { class: 'dim small' }, 'Loading session…');
    const files = s.files || [];
    const total = files.reduce((n, f) => n + (f.chars || 0), 0);
    const notesBtn = h('button', { class: 'btn small', title: 'Standing notes sent at the start of every session (venue, terminology, style)',
      onclick: () => this.openNotes() }, s.notes_exists ? 'Notes' : '+ Notes');
    const status = { current: ['●', 'seen, up to date'], changed: ['◐', 'changed since: sent on the next turn'],
      new: ['○', 'new file: sent on the next turn'], none: ['○', 'not sent yet'], missing: ['×', 'missing'] };
    const fileRows = files.map((f) => {
      const [dot, tip] = status[f.status] || ['○', ''];
      return h('div', { class: `ai-file st-${f.status}`, title: `${tip} · ${fmtTok(f.chars / 3.6)} tokens`, onclick: () => ws.open(f.path) },
        h('span', { class: 'dot' }, dot), relPath(f.path, ws.project));
    });
    if (!s.exists) {
      return h('div', { class: 'ai-ctx' },
        h('div', { class: 'ai-ctx-head' }, h('b', null, 'No session yet')),
        h('div', { class: 'dim small' }, `The first session request sends the whole paper (${files.length} files, ≈${fmtTok(total / 3.6)} tokens)`,
          s.notes_exists ? ' and your notes.' : '.'),
        this.filesDetails(`Paper files (${files.length})`, fileRows),
        h('div', { class: 'ai-row' }, notesBtn));
    }
    const win = s.context_window || 0, used = s.context_tokens || 0;
    const pct = win ? Math.min(100, Math.round((100 * used) / win)) : 0;
    const stale = files.filter((f) => f.status !== 'current').length;
    const limits = s.limits && Object.keys(s.limits).length ? h('div', { class: 'dim small' },
      Object.entries(s.limits).map(([k, v]) => `${k.replace('_', '-').replace('five-hour', '5-hour').replace('seven-day', 'weekly')} ${v}%`).join(' · '), ' of your plan used') : null;
    return h('div', { class: 'ai-ctx' },
      h('div', { class: 'ai-ctx-head' }, h('b', null, `${this.agentName(s.agent)} session`),
        h('span', { class: 'dim small' }, ` · ${s.turns} turn${s.turns === 1 ? '' : 's'} · ${relTime(s.updated)}`), s.busy ? h('span', { class: 'ai-busy' }, ' working…') : null),
      h('div', { class: 'ai-meter', title: win ? `${used.toLocaleString()} of ${win.toLocaleString()} tokens in the agent's context after the last turn` : 'Tokens in the agent\'s context after the last turn (estimate)' },
        h('div', { class: 'ai-meter-bar' }, h('div', { style: { width: `${Math.max(1, pct)}%` } })),
        h('span', { class: 'small' }, win ? `${fmtTok(used)} / ${fmtTok(win)}` : `≈${fmtTok(used)} tokens`)),
      s.compacted ? h('div', { class: 'warn-text' }, 'The agent compacted this conversation: it now remembers older turns only as a summary.') : null,
      limits,
      this.filesDetails(stale ? `Context: ${files.length - stale} of ${files.length} paper files up to date, ${stale} sent on the next turn` : `Context: all ${files.length} paper files, up to date`, fileRows, !!stale),
      h('div', { class: 'ai-row' },
        h('button', { class: 'btn small', title: 'Forget this session; the next request starts a new one with the whole paper', onclick: () => this.resetSession() }, 'New session'),
        s.resume_command ? h('button', { class: 'btn small', title: s.resume_command, onclick: () => copyText(s.resume_command) }, 'Copy terminal command') : null,
        notesBtn));
  }

  filesDetails(summary, rows, warn = false) {
    const d = h('details', { class: 'ai-files-details', open: store.get('ai.filesOpen', false) },
      h('summary', { class: warn ? 'warn-text' : 'dim small' }, summary), h('div', { class: 'ai-files' }, rows));
    d.addEventListener('toggle', () => store.set('ai.filesOpen', d.open));
    return d;
  }

  async resetSession() {
    if (!(await confirmBox('Start a new session?', 'The next request sends the whole paper again. The old conversation stays in the agent\'s history.', 'New session'))) return;
    await this.api.post('/ai/session/reset', { main: this.ws.paper, agent: this.agent }).catch((e) => toast(e.message, 'error'));
    this.refreshSession();
  }

  async openNotes() {
    try {
      const r = await this.api.post('/ai/notes', { main: this.ws.paper });
      await this.ws.open(r.path);
      this.refreshSession();
    } catch (e) { toast(e.message, 'error'); }
  }

  // Per outline item: whether its file is in the session and how often it was revised there.
  outlineInfo(items) {
    const s = this.session;
    if (!s || !s.exists) return null;
    const st = new Map((s.files || []).map((f) => [f.path, f.status]));
    const counts = new Array(items.length).fill(0);
    for (const e of s.history || []) {
      if (!e.file || !e.line_from) continue;
      let idx = -1;
      items.forEach((it, i) => { if (it.file === e.file && it.line <= e.line_from) idx = i; });
      if (idx >= 0) counts[idx]++;
    }
    return items.map((it, i) => ({ status: st.get(it.file) || 'none', revised: counts[i] }));
  }

  // ================================================================ running jobs

  async run(req, onUpdate) {
    const body = { agent: this.agent, main: this.ws.paper || '', project: this.ws.project, ...req };
    if (body.mode === 'quick' && !this.inPaper(body.file)) body.main = '';
    let job = await this.api.post('/ai/run', body);
    job.events = job.events || [];
    onUpdate(job);
    if (body.mode === 'session') this.markBusy(true);
    try {
      while (job.state === 'running' && !this.disposed) {
        await sleep(700);
        let d;
        try { d = await this.api.get('/ai/job', { id: job.id, since: job.events.length }); } catch (e) {
          if (e.status === 404) { job = { ...job, state: 'error', error: e.message }; break; }
          continue;
        }
        const events = job.events.concat(d.events);
        job = { ...d, events };
        onUpdate(job);
      }
    } finally {
      if (body.mode === 'session') this.refreshSession();
    }
    return job;
  }

  markBusy(on) { if (this.session) { this.session.busy = on; this.renderSide(); } }

  stop(job) { if (job && job.id) this.api.post('/ai/stop', { id: job.id }).catch(() => {}); }

  modeFor(path, preset) {
    if (preset && preset.quick) return 'quick';
    if (this.mode === 'session' && !this.inPaper(path)) return 'quick';
    return this.mode;
  }

  // ================================================================ selection button & popover

  onSelection() {
    clearTimeout(this.selTimer);
    this.hideButton();
    if (!this.ready || !this.ws.s.aiButton) return;
    this.selTimer = setTimeout(() => {
      const cm = this.ws.cm, t = this.ws.active;
      if (!t || t.kind !== 'text' || !cm.somethingSelected() || cm.getSelection().trim().length < 2) return;
      const to = cm.getCursor('to');
      this.btn = h('button', { class: 'ai-fab', title: `Revise with AI (${modKey}K)`, onmousedown: (e) => e.preventDefault(),
        onclick: () => this.openPopover() }, '✦ AI');
      cm.addWidget(to, this.btn, false);
    }, 250);
  }

  hideButton() { if (this.btn) { this.btn.remove(); this.btn = null; } }

  closePopover() {
    if (this.pop) { this.pop.remove(); this.pop = null; document.removeEventListener('mousedown', this.popOff, true); }
  }

  openPopover() {
    const ws = this.ws, cm = ws.cm, t = ws.active;
    if (!t || t.kind !== 'text') return;
    if (!this.ready) { ws.showBottom('ai'); return; }
    this.hideButton();
    this.closePopover();
    if (!cm.somethingSelected()) {
      const [a, b] = paragraphAt(t.doc, cm.getCursor().line);
      if (!a) { toast('Select the text to revise', 'warn'); return; }
      cm.setSelection(a, b);
    }
    const input = h('input', { type: 'text', class: 'ai-instr', placeholder: 'Instruction, or a question to ask…', spellcheck: 'false' });
    const go = (preset, action = 'edit') => {
      const instruction = preset ? preset.instruction : input.value.trim();
      if (!instruction) { input.focus(); return; }
      this.closePopover();
      if (action === 'ask') this.ask(instruction);
      else this.revise(instruction, preset ? preset.label : instruction, this.modeFor(t.path, preset));
    };
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); go(null, e.shiftKey ? 'ask' : 'edit'); }
      if (e.key === 'Escape') { e.preventDefault(); this.closePopover(); cm.focus(); }
    });
    const modeNote = this.modeFor(t.path) === 'session' ? `${this.agentName()} · paper session` : `${this.agentName()} · quick`;
    this.pop = h('div', { class: 'ai-pop' },
      h('div', { class: 'ai-presets' }, PRESETS.map((p) => h('button', { class: 'btn small', title: p.instruction + (p.quick ? ' (always quick)' : ''), onclick: () => go(p) }, p.label))),
      h('div', { class: 'ai-row' }, input,
        h('button', { class: 'btn small primary', title: 'Revise the selection (Enter)', onclick: () => go(null) }, 'Revise'),
        h('button', { class: 'btn small', title: 'Ask about the selection (Shift-Enter)', onclick: () => go(null, 'ask') }, 'Ask')),
      h('div', { class: 'dim small' }, modeNote, ' · change in the AI tab · Esc closes'));
    document.body.append(this.pop);
    const c = cm.cursorCoords(cm.getCursor('to'), 'window');
    const r = this.pop.getBoundingClientRect();
    this.pop.style.left = `${Math.max(8, Math.min(c.left - 20, innerWidth - r.width - 8))}px`;
    this.pop.style.top = `${c.bottom + 8 + r.height > innerHeight ? Math.max(8, c.top - r.height - 8) : c.bottom + 8}px`;
    this.popOff = (e) => { if (this.pop && !this.pop.contains(e.target)) this.closePopover(); };
    setTimeout(() => { document.addEventListener('mousedown', this.popOff, true); input.focus(); }, 0);
  }

  // ================================================================ revise (inline proposal)

  async revise(instruction, label, mode, range) {
    const ws = this.ws, t = ws.active;
    if (!t || t.kind !== 'text') return;
    const doc = t.doc;
    let from = range ? range.from : doc.getCursor('from'), to = range ? range.to : doc.getCursor('to');
    if (to.ch === 0 && to.line > from.line) to = { line: to.line - 1, ch: doc.getLine(to.line - 1).length };
    const original = doc.getRange(from, to);
    if (!original.trim()) { toast('Select the text to revise', 'warn'); return; }
    await ws.saveAll(true);
    if (ws.active === t) ws.cm.setCursor(to);
    const prop = new Proposal(this, t, from, to, original, { instruction, label, mode });
    const before = doc.getRange({ line: Math.max(0, from.line - 40), ch: 0 }, from);
    const after = doc.getRange(to, { line: Math.min(doc.lineCount() - 1, to.line + 12) });
    const entry = this.addEntry({ label, instruction, mode, kind: 'edit', file: t.path, line: from.line + 1, prop });
    try {
      const job = await this.run({ mode, action: 'edit', instruction, label, file: t.path, selection: original,
        line_from: from.line + 1, line_to: to.line + 1, before, after }, (j) => { prop.update(j); entry.update(j); });
      prop.finish(job);
    } catch (e) {
      prop.fail(e.message);
      entry.update({ state: 'error', error: e.message, events: [] });
    }
  }

  // ================================================================ ask & tasks (activity feed)

  async ask(question, { withSelection = true } = {}) {
    const ws = this.ws, t = ws.active, cm = ws.cm;
    const req = { mode: this.mode, action: 'ask', instruction: question, label: question };
    if (withSelection && t && t.kind === 'text' && cm.somethingSelected()) {
      const from = cm.getCursor('from'), to = cm.getCursor('to');
      Object.assign(req, { file: t.path, selection: cm.getSelection(), line_from: from.line + 1, line_to: to.line + 1 });
      req.mode = this.modeFor(t.path);
    } else if (!ws.paper) req.mode = 'quick';
    await this.runFeed(req);
  }

  async task(instruction, extra = {}) {
    if (!this.ready) { toast('No AI agent available', 'warn'); return; }
    const req = { mode: this.mode, action: 'task', instruction, label: extra.label || instruction, ...extra };
    if (req.mode === 'session' && !this.ws.paper) req.mode = 'quick';
    await this.ws.saveAll(true);
    await this.runFeed(req);
  }

  fixIssue(issue) {
    const where = issue.file ? `${relPath(issue.file, this.ws.project)}${issue.line ? `:${issue.line}` : ''}` : '';
    this.task(`Fix this LaTeX ${issue.severity === 'error' ? 'error' : 'warning'}${where ? ` at ${where}` : ''}: ${issue.message}`,
      { label: `Fix: ${issue.message.slice(0, 80)}`, file: issue.file || '', line_from: issue.line || null, line_to: issue.line || null,
        log: issue.raw || '', mode: this.inPaper(issue.file) ? this.mode : 'quick' });
  }

  async runFeed(req) {
    this.ws.showBottom('ai');
    const entry = this.addEntry({ ...req, kind: req.action });
    try {
      const job = await this.run(req, (j) => entry.update(j));
      if (req.action === 'task') {
        this.ws.poll();
        this.ws.tree.refresh(true);
        this.ws.refreshGit(true);
      }
      return job;
    } catch (e) {
      entry.update({ state: 'error', error: e.message, events: [] });
      return null;
    }
  }

  addEntry(info) {
    const ws = this.ws;
    const status = h('span', { class: 'ai-status' });
    const stopBtn = h('button', { class: 'icon-btn', title: 'Stop' }, '■');
    const body = h('div', { class: 'ai-entry-body' });
    const foot = h('div', { class: 'ai-entry-foot' });
    const where = info.file ? h('a', { class: 'dim small', href: '#', onclick: (e) => { e.preventDefault(); ws.open(info.file, { line: info.line || info.line_from || 1 }); } },
      relPath(info.file, ws.project) + (info.line || info.line_from ? `:${info.line || info.line_from}` : '')) : null;
    const kindLabel = { edit: 'Revise', ask: 'Ask', task: 'Edit files' }[info.kind] || info.kind;
    const el = h('div', { class: `ai-entry ${info.kind}` },
      h('div', { class: 'ai-entry-head' }, h('span', { class: 'ai-kind' }, kindLabel),
        h('span', { class: 'ai-label', title: info.instruction || '' }, info.label || info.instruction || ''), status, stopBtn),
      h('div', { class: 'ai-entry-meta dim small' }, where, where ? ' · ' : '', `${this.agentName()} · ${info.mode === 'session' ? 'paper session' : 'quick'}`),
      body, foot);
    let job = null;
    stopBtn.onclick = () => this.stop(job);
    const entry = {
      el,
      update: (j) => {
        job = j;
        const running = j.state === 'running';
        stopBtn.classList.toggle('hidden', !running);
        status.className = `ai-status ${j.state}`;
        status.textContent = running ? `${Math.round(Date.now() / 1000 - (j.started || Date.now() / 1000))}s` : { done: '✓', error: '✗', stopped: 'stopped' }[j.state] || '';
        if (info.kind === 'edit') {
          const last = (j.events || []).filter((e) => e.k === 'tool').pop();
          fill(body, running ? h('div', { class: 'dim small' }, last ? last.text : 'working…') :
            j.error ? h('div', { class: 'err small' }, j.error) :
            h('div', { class: 'dim small' }, 'Proposal shown in the editor below the passage.'));
          return;
        }
        fill(body, (j.events || []).filter((e) => e.k !== 'info' || e.text.startsWith('The agent')).map((e) =>
          e.k === 'text' ? h('div', { class: 'ai-text' }, e.text) :
          e.k === 'tool' ? h('div', { class: 'ai-tool' }, '› ', e.text) :
          e.k === 'error' ? h('div', { class: 'err small' }, e.text) : h('div', { class: 'dim small' }, e.text)));
        if (!running && j.touched && j.touched.length) {
          fill(foot, h('span', { class: 'dim small' }, 'Changed: '), j.touched.map((p) => h('span', { class: 'ai-touched' },
            h('a', { href: '#', onclick: (e) => { e.preventDefault(); ws.open(p); } }, relPath(p, ws.project)),
            ws.info.git ? h('button', { class: 'btn small', title: 'Diff vs HEAD', onclick: () => ws.openDiff(p) }, 'diff') : null)));
        }
        if (this.feedEl.lastChild === el) this.feedEl.scrollTop = this.feedEl.scrollHeight;
      },
    };
    this.entries.push(entry);
    if (this.entries.length > 40) this.entries.shift().el.remove();
    this.renderFeed();
    this.feedEl.scrollTop = this.feedEl.scrollHeight;
    return entry;
  }

  renderFeed() {
    if (!this.entries.length) {
      fill(this.feedEl, h('div', { class: 'ai-hint dim' },
        h('p', null, 'Select text in the editor and press ', h('kbd', null, `${modKey}K`), ' (or the ✦ button) to revise it. The proposal appears as a diff under the passage.'),
        h('p', null, h('b', null, 'Paper session'), ': one conversation per paper that has read the whole paper and is told about every file that changes. ',
          h('b', null, 'Quick'), ': one-off, with only the passage and nearby text.'),
        h('p', null, 'Below: ask about the paper, or let the agent edit files (it can also fix build errors from the Problems tab).')));
      return;
    }
    fill(this.feedEl, this.entries.map((e) => e.el));
  }

  buildComposer() {
    const ta = h('textarea', { rows: 2, placeholder: 'Ask about the paper, or describe a change to make…', spellcheck: 'false' });
    const send = (action) => {
      const v = ta.value.trim();
      if (!v || !this.ready) return;
      ta.value = '';
      if (action === 'task') this.task(v); else this.ask(v, { withSelection: false });
    };
    ta.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); e.stopPropagation(); send('ask'); }
    });
    return h('div', { class: 'ai-composer' }, ta, h('div', { class: 'ai-composer-btns' },
      h('button', { class: 'btn small primary', title: `Ask (${modKey}↵). The agent does not change files.`, onclick: () => send('ask') }, 'Ask'),
      h('button', { class: 'btn small', title: 'Let the agent edit the paper\'s files; texfleet reloads and rebuilds', onclick: () => send('task') }, 'Edit files')));
  }
}

// ================================================================ inline proposal widget

class Proposal {
  constructor(ai, tab, from, to, original, opts) {
    this.ai = ai;
    this.tab = tab;
    this.doc = tab.doc;
    this.original = original;
    this.opts = opts;
    this.marker = this.doc.markText(from, to, { className: 'cm-ai-target', clearWhenEmpty: false });
    this.node = h('div', { class: 'ai-prop' });
    this.widget = this.doc.addLineWidget(to.line, this.node, { coverGutter: false, noHScroll: true });
    ai.proposals.add(this);
    this.update({ state: 'running', events: [], started: Date.now() / 1000 });
  }

  head(extra) {
    const custom = this.opts.label === this.opts.instruction;
    return h('div', { class: 'ai-prop-head' }, h('span', { class: 'ai-kind' }, '✦ ', custom ? 'Revise' : this.opts.label),
      custom ? h('span', { class: 'ai-label', title: this.opts.instruction }, this.opts.instruction) : null,
      h('span', { class: 'dim small nowrap' }, `${this.ai.agentName()} · ${this.opts.mode === 'session' ? 'paper session' : 'quick'}`),
      h('span', { class: 'spacer' }), extra);
  }

  update(job) {
    if (job.state !== 'running' || this.done) return;
    this.job = job;
    const last = (job.events || []).filter((e) => e.k === 'tool').pop();
    const secs = Math.round(Date.now() / 1000 - (job.started || Date.now() / 1000));
    fill(this.node, this.head(h('button', { class: 'btn small', onclick: () => { this.ai.stop(this.job); this.dispose(); } }, 'Stop')),
      h('div', { class: 'ai-working' }, h('span', { class: 'spinner' }), ` working… ${secs}s`, last ? h('span', { class: 'dim' }, ` · ${last.text}`) : null));
    this.widget.changed();
  }

  fail(msg) {
    this.done = true;
    fill(this.node, this.head(null), h('div', { class: 'err small' }, msg),
      h('div', { class: 'ai-prop-actions' }, h('button', { class: 'btn small', onclick: () => this.retry() }, 'Retry'),
        h('button', { class: 'btn small', onclick: () => this.dispose() }, 'Dismiss')));
    this.widget.changed();
  }

  finish(job) {
    if (this.disposed) return;
    if (job.state === 'stopped') { this.dispose(); return; }
    if (job.state !== 'done' || job.replacement == null) { this.fail(job.error || 'The agent gave no revision.'); return; }
    this.done = true;
    this.replacement = job.replacement;
    const same = job.replacement.trim() === this.original.trim();
    const diff = h('div', { class: 'ai-diff' }, same ? h('span', { class: 'dim' }, 'No changes suggested.') :
      wordDiff(this.original, job.replacement).map((p) => p.op === ' ' ? p.text : h(p.op === '+' ? 'ins' : 'del', null, p.text)));
    this.editor = null;
    const editBtn = h('button', { class: 'btn small', title: 'Edit the proposal before accepting it', onclick: () => {
      if (this.editor) return;
      this.editor = h('textarea', { class: 'ai-edit', spellcheck: 'false' });
      this.editor.value = this.replacement;
      this.editor.rows = Math.min(16, this.replacement.split('\n').length + 1);
      diff.replaceWith(this.editor);
      this.editor.focus();
      this.widget.changed();
    } }, 'Edit');
    fill(this.node, this.head(null), diff,
      job.remarks ? h('div', { class: 'ai-remarks' }, job.remarks) : null,
      h('div', { class: 'ai-prop-actions' },
        same ? null : h('button', { class: 'btn small primary', onclick: () => this.accept() }, 'Accept'),
        h('button', { class: 'btn small', onclick: () => this.dispose() }, same ? 'Dismiss' : 'Reject'),
        same ? null : editBtn,
        h('button', { class: 'btn small', title: 'Ask again', onclick: () => this.retry() }, 'Retry'),
        h('button', { class: 'btn small', onclick: () => copyText(this.editor ? this.editor.value : this.replacement) }, 'Copy')));
    this.widget.changed();
  }

  async accept() {
    const r = this.marker.find();
    if (!r) { toast('The original passage is gone; copy the proposal instead', 'warn'); return; }
    const text = this.editor ? this.editor.value : this.replacement;
    if (this.doc.getRange(r.from, r.to) !== this.original &&
      !(await confirmBox('Replace anyway?', 'The passage changed since you asked the AI. Replace it with the proposal?', 'Replace', true))) return;
    this.doc.replaceRange(text, r.from, r.to, '+ai');
    const ws = this.ai.ws;
    this.dispose();
    if (ws.active === this.tab) ws.flashLines(this.doc, r.from.line, r.from.line + text.split('\n').length - 1);
  }

  retry() {
    const r = this.marker.find();
    this.dispose();
    if (!r) return;
    const ws = this.ai.ws;
    if (ws.active !== this.tab) ws.activate(this.tab);
    this.ai.revise(this.opts.instruction, this.opts.label, this.opts.mode, r);
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    this.widget.clear();
    this.marker.clear();
    this.ai.proposals.delete(this);
  }
}

// The paragraph around a line: up to blank lines or sectioning commands.
function paragraphAt(doc, line) {
  const stop = (l) => { const t = doc.getLine(l); return !t.trim() || /^\s*(\\(part|chapter|(sub)*section|paragraph|begin|end)\b|%)/.test(t); };
  if (stop(line)) return [null, null];
  let a = line, b = line;
  while (a > 0 && !stop(a - 1)) a--;
  while (b < doc.lineCount() - 1 && !stop(b + 1)) b++;
  return [{ line: a, ch: 0 }, { line: b, ch: doc.getLine(b).length }];
}
