// Project workspace: file tree | editor tabs | PDF, with build, problems, outline, search and git.

import { Api } from './api.js';
import { PDFView } from './pdfview.js';
import { AI } from './ai.js';
import { rememberRecent } from './home.js';
import {
  h, clear, fill, toast, relTime, fmtSize, debounce, basename, dirname, joinPath, relPath, tildify, ext,
  store, modal, askText, confirmBox, contextMenu, copyText, fuzzyScore, highlightHits, lineDiff, modKey,
} from './util.js';

const AUX_RE = /\.(aux|log|fls|fdb_latexmk|synctex\.gz|synctex|out|bbl|blg|toc|lof|lot|nav|snm|vrb|bcf|run\.xml|xdv|dvi|idx|ilg|ind|brf|cut|spl|soc|loc|thm|ptc|glo|gls|glg|ist|acn|acr|alg)$|^(__latexmk.*|.*\.synctex\(busy\))$/;
const IMAGE_EXT = new Set(['png', 'jpg', 'jpeg', 'gif', 'svg', 'webp', 'bmp', 'ico']);
const MODES = {
  tex: 'stex', sty: 'stex', cls: 'stex', bib: 'stex', bbl: 'stex', ltx: 'stex', dtx: 'stex', tikz: 'stex', bst: 'stex',
  py: 'python', js: 'javascript', mjs: 'javascript', ts: 'text/typescript', json: 'application/json',
  jsonl: 'application/json', md: 'markdown', markdown: 'markdown', yaml: 'yaml', yml: 'yaml', toml: 'toml',
  sh: 'shell', bash: 'shell', zsh: 'shell', c: 'text/x-csrc', h: 'text/x-csrc', cc: 'text/x-c++src',
  cpp: 'text/x-c++src', hpp: 'text/x-c++src', java: 'text/x-java', go: 'go', rs: 'rust', diff: 'diff',
  patch: 'diff', css: 'css', html: 'htmlmixed', xml: 'xml', svg: 'xml',
};
const PROSE = new Set(['tex', 'md', 'markdown', 'txt', 'bib']);

function modeFor(path) {
  const b = basename(path);
  if (b === 'Makefile' || b === 'makefile' || b === 'latexmkrc' || b === '.latexmkrc') return 'shell';
  return MODES[ext(path)] || null;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class Workspace {
  constructor(view, app, machine, project, opts = {}) {
    this.view = view;
    this.app = app;
    this.machine = machine;
    this.project = project;
    this.opts = opts;
    this.api = new Api(machine);
    this.key = `${machine}:${project}`;
    this.tabs = [];
    this.active = null;
    this.paper = null;
    this.papers = [];
    this.issues = [];
    this.build = { id: 0, running: false, logLen: 0, log: '', pdfVersion: null };
    this.loadedPdfVersion = null;
    this.gitFiles = new Map();
    this.timers = [];
    this.disposed = false;
  }

  get s() { return this.app.settings; }

  // ================================================================ lifecycle

  async mount() {
    let info;
    try {
      info = await this.api.get('/project', { path: this.project });
    } catch (e) {
      fill(this.view, h('div', { class: 'home pad' }, h('h2', null, 'Cannot open project'), h('pre', null, e.message),
        h('a', { href: '#/' }, '← back to all projects')));
      return;
    }
    this.info = info;
    this.machineInfo = await this.api.get('/info').catch(() => ({}));
    this.home = this.machineInfo.home;
    this.papers = info.papers;
    rememberRecent(this.machine, this.project, info.name);
    document.title = `${info.name} · texfleet`;
    this.buildDom();
    this.app.setCrumbs([
      { label: this.machine, href: '#/' },
      { label: info.name, title: this.project },
    ]);
    this.buildTopbar();
    const wanted = this.opts.paper && this.papers.find((p) => p.rel === this.opts.paper);
    const last = store.get(`paper.${this.key}`);
    const pick = wanted || this.papers.find((p) => p.rel === last) || this.papers[0];
    this.tree.refresh();
    await this.setPaper(pick ? pick.main : null, { openMain: !store.get(`tabs.${this.key}`) });
    await this.restoreTabs();
    this.ai.init();
    this.refreshGit();
    this.timers.push(setInterval(() => this.poll(), 2500));
    this.timers.push(setInterval(() => { if (this.visible()) { this.tree.refresh(true); this.refreshGit(true); } }, 15000));
    this.onKey = (e) => this.keydown(e);
    document.addEventListener('keydown', this.onKey, true);
    this.onUnload = (e) => { if (this.tabs.some((t) => this.isDirty(t))) { e.preventDefault(); e.returnValue = ''; } };
    window.addEventListener('beforeunload', this.onUnload);
    this.onVis = () => { if (document.visibilityState === 'hidden') this.saveAll(true); else this.poll(); };
    document.addEventListener('visibilitychange', this.onVis);
  }

  unmount() {
    this.disposed = true;
    this.saveAll(true);
    this.ai && this.ai.dispose();
    this.timers.forEach(clearInterval);
    document.removeEventListener('keydown', this.onKey, true);
    window.removeEventListener('beforeunload', this.onUnload);
    document.removeEventListener('visibilitychange', this.onVis);
    this.pdf && this.pdf.destroy();
  }

  visible() { return document.visibilityState === 'visible' && !this.disposed; }

  // ================================================================ DOM

  buildDom() {
    const sideW = store.get('layout.side', 260), pdfW = store.get('layout.pdf', 46);
    this.sidePanes = {};
    this.sideTabs = h('div', { class: 'side-tabs' });
    for (const [id, label] of [['files', 'Files'], ['outline', 'Outline'], ['search', 'Search'], ['git', 'Git']]) {
      this.sideTabs.append(h('button', { dataset: { pane: id }, onclick: () => this.showPane(id) }, label));
      this.sidePanes[id] = h('div', { class: 'side-pane', dataset: { pane: id } });
    }
    this.side = h('aside', { class: 'ws-side' }, this.sideTabs, h('div', { class: 'side-body' }, Object.values(this.sidePanes)));
    this.tabbar = h('div', { class: 'tabbar' });
    this.banner = h('div', { class: 'banner-host' });
    this.editorHost = h('div', { class: 'editor-host' });
    this.viewerHost = h('div', { class: 'viewer-host hidden' });
    this.ai = new AI(this);
    this.emptyHost = h('div', { class: 'empty-host' }, h('div', null,
      h('p', null, 'Open a file from the tree, or press ', h('kbd', null, `${modKey}P`), ' to find one.'),
      h('p', { class: 'dim' }, h('kbd', null, `${modKey}S`), ' save & build · ', h('kbd', null, `${modKey}↵`), ' build · ',
        h('kbd', null, `${modKey}J`), ' show in PDF · ', h('kbd', null, `${modKey}K`), ' revise with AI · double-click the PDF to jump to source')));
    this.bottom = this.buildBottom();
    this.center = h('main', { class: 'ws-center' }, this.tabbar, this.banner,
      h('div', { class: 'editor-area' }, this.editorHost, this.viewerHost, this.emptyHost), this.bottom);
    this.pdfPane = this.buildPdfPane();
    const g1 = h('div', { class: 'gutter', title: 'Drag to resize' });
    const g2 = h('div', { class: 'gutter', title: 'Drag to resize' });
    this.root = h('div', { class: 'ws' }, this.side, g1, this.center, g2, this.pdfPane);
    this.root.style.setProperty('--side-w', `${sideW}px`);
    this.root.style.setProperty('--pdf-w', `${pdfW}%`);
    this.applyLayout();
    fill(this.view, this.root);
    this.dragGutter(g1, (x) => {
      const w = Math.max(160, Math.min(600, x - this.root.getBoundingClientRect().left));
      this.root.style.setProperty('--side-w', `${w}px`); store.set('layout.side', w);
    });
    this.dragGutter(g2, (x) => {
      const r = this.root.getBoundingClientRect();
      const pct = Math.max(20, Math.min(75, ((r.right - x) / r.width) * 100));
      this.root.style.setProperty('--pdf-w', `${pct}%`); store.set('layout.pdf', pct);
    });
    this.createEditor();
    this.tree = new Tree(this, this.sidePanes.files);
    this.buildSearchPane();
    this.showPane(store.get('layout.pane', 'files'));
  }

  applyLayout() {
    this.root.classList.toggle('no-side', !!store.get('layout.hideSide', false));
    this.root.classList.toggle('no-pdf', !!store.get('layout.hidePdf', false));
  }

  toggleLayout(which) {
    const k = which === 'side' ? 'layout.hideSide' : 'layout.hidePdf';
    store.set(k, !store.get(k, false));
    this.applyLayout();
    this.cm.refresh();
  }

  dragGutter(g, onMove) {
    g.addEventListener('mousedown', (e) => {
      e.preventDefault();
      document.body.classList.add('dragging');
      const move = (ev) => onMove(ev.clientX);
      const up = () => {
        document.body.classList.remove('dragging');
        document.removeEventListener('mousemove', move); document.removeEventListener('mouseup', up);
        this.cm.refresh();
      };
      document.addEventListener('mousemove', move); document.addEventListener('mouseup', up);
    });
  }

  showPane(id) {
    store.set('layout.pane', id);
    this.sideTabs.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.dataset.pane === id));
    Object.entries(this.sidePanes).forEach(([k, el]) => el.classList.toggle('hidden', k !== id));
    if (id === 'outline') this.refreshOutline();
    if (id === 'git') this.refreshGit();
    if (id === 'search') setTimeout(() => this.searchInput.focus(), 0);
  }

  buildTopbar() {
    this.paperSelect = h('select', { class: 'paper-select', title: 'LaTeX document to build and preview',
      onchange: () => this.setPaper(this.paperSelect.value || null, { openMain: true }) });
    const major = this.papers.filter((p) => !p.minor), minor = this.papers.filter((p) => p.minor);
    if (!this.papers.length) this.paperSelect.append(h('option', { value: '' }, 'no LaTeX document'));
    major.forEach((p) => this.paperSelect.append(h('option', { value: p.main }, p.rel)));
    if (minor.length) this.paperSelect.append(h('optgroup', { label: 'figures / standalone' }, minor.map((p) => h('option', { value: p.main }, p.rel))));
    this.buildBtn = h('button', { class: 'btn primary build-btn', title: `Build (${modKey}↵). Shift-click: force a full rebuild`,
      onclick: (e) => this.build.running ? this.stopBuild() : this.runBuild(e.shiftKey) }, '▶ Build');
    this.buildStatus = h('button', { class: 'build-status', title: 'Show problems', onclick: () => this.showBottom('problems') });
    this.app.setActions([
      this.paperSelect, this.buildBtn, this.buildStatus,
      h('button', { class: 'icon-btn', title: 'Toggle file panel', onclick: () => this.toggleLayout('side') }, '◧'),
      h('button', { class: 'icon-btn', title: 'Toggle PDF panel', onclick: () => this.toggleLayout('pdf') }, '◨'),
    ]);
  }

  // ================================================================ editor

  createEditor() {
    const s = this.s;
    const wrap = (cmd) => (cm) => {
      const sel = cm.getSelection();
      cm.replaceSelection(`\\${cmd}{${sel}}`, sel ? 'around' : 'end');
      if (!sel) { const c = cm.getCursor(); cm.setCursor({ line: c.line, ch: c.ch - 1 }); }
    };
    const mod = navigator.platform.includes('Mac') ? 'Cmd' : 'Ctrl';
    this.cm = CodeMirror(this.editorHost, {
      value: '', lineNumbers: true, lineWrapping: s.wrap, matchBrackets: true, styleActiveLine: true,
      inputStyle: 'contenteditable', spellcheck: false, keyMap: 'default', indentUnit: 2, tabSize: 4,
      gutters: ['CodeMirror-linenumbers', 'cm-issues'], autoCloseBrackets: false,
      highlightSelectionMatches: { minChars: 3, annotateScrollbar: true },
      extraKeys: {
        [`${mod}-/`]: 'toggleComment',
        [`${mod}-B`]: (cm) => this.isTex() ? wrap('textbf')(cm) : CodeMirror.Pass,
        [`${mod}-I`]: (cm) => this.isTex() ? wrap('emph')(cm) : CodeMirror.Pass,
        Tab: (cm) => cm.somethingSelected() ? cm.indentSelection('add') : cm.replaceSelection(cm.getOption('indentWithTabs') ? '\t' : ' '.repeat(cm.getOption('indentUnit'))),
        'Shift-Tab': (cm) => cm.indentSelection('subtract'),
      },
    });
    this.cm.on('cursorActivity', () => this.ai.onSelection());
    this.applySettings();
  }

  isTex() { return this.active && ['tex', 'sty', 'cls', 'bib', 'tikz'].includes(ext(this.active.path)); }

  async applySettings() {
    const s = this.s;
    if (!this.cm) return;
    if (s.vim && !CodeMirror.Vim) await loadScript('/static/vendor/codemirror/vim.js').catch(() => toast('Could not load vim mode', 'error'));
    this.cm.setOption('keyMap', s.vim && CodeMirror.Vim ? 'vim' : 'default');
    this.cm.setOption('lineWrapping', !!s.wrap);
    this.cm.setOption('spellcheck', !!s.spellcheck && !!this.active && PROSE.has(ext(this.active.path)));
    this.editorHost.style.setProperty('--editor-font-size', `${s.fontSize || 14}px`);
    this.cm.refresh();
    this.tree && this.tree.render();
  }

  isDirty(t) { return t.kind === 'text' && t.doc && !t.doc.isClean(t.savedGen); }

  tabByPath(p) { return this.tabs.find((t) => t.path === p); }

  async open(path, { line, col, select, background } = {}) {
    let tab = this.tabByPath(path);
    if (!tab) {
      tab = await this.loadTab(path);
      if (!tab) return null;
      const i = this.active ? this.tabs.indexOf(this.active) + 1 : this.tabs.length;
      this.tabs.splice(i, 0, tab);
    }
    if (!background) this.activate(tab);
    if (line && tab.kind === 'text') this.gotoLine(line, col, select);
    this.persistTabs();
    return tab;
  }

  async loadTab(path) {
    const e = ext(path);
    const name = basename(path);
    if (IMAGE_EXT.has(e)) return { path, name, kind: 'image' };
    if (e === 'pdf') return { path, name, kind: 'pdf' };
    let r;
    try { r = await this.api.get('/file', { path }); } catch (err) {
      if (err.status !== 404) toast(`${name}: ${err.message}`, 'error');
      return null;
    }
    if (r.binary) return { path, name, kind: 'binary', size: r.size };
    const doc = CodeMirror.Doc(r.content, modeFor(path));
    const tab = { path, name, kind: 'text', doc, version: r.version, encoding: r.encoding, savedGen: doc.changeGeneration(),
      csv: e === 'csv' || e === 'tsv', table: (e === 'csv' || e === 'tsv') };
    tab.autosave = debounce(() => { if (this.s.autosave) this.save(tab, { auto: true }); }, 1200);
    doc.on('change', (d, ch) => {
      if (ch.origin === '+external') return;
      this.renderTabs();
      tab.autosave();
    });
    return tab;
  }

  activate(tab) {
    if (this.active && this.active.kind === 'text') this.active.scroll = this.cm.getScrollInfo();
    this.active = tab;
    const text = tab && tab.kind === 'text' && !tab.table;
    this.editorHost.classList.toggle('hidden', !text);
    this.viewerHost.classList.toggle('hidden', !tab || text);
    this.emptyHost.classList.toggle('hidden', !!tab);
    if (text) {
      this.cm.swapDoc(tab.doc);
      this.cm.setOption('readOnly', !!tab.readonly);
      this.cm.setOption('spellcheck', !!this.s.spellcheck && PROSE.has(ext(tab.path)));
      this.cm.refresh();
      this.markIssues();
      setTimeout(() => this.cm.focus(), 0);
    } else if (tab) {
      fill(this.viewerHost, this.renderViewer(tab));
    }
    this.renderTabs();
    this.renderBanner();
    this.tree && this.tree.highlight(tab && tab.path);
    this.persistTabs();
  }

  renderViewer(tab) {
    const api = this.api;
    if (tab.kind === 'image') {
      return h('div', { class: 'image-view' }, h('img', { src: api.rawUrl(tab.path, { v: Date.now() }), alt: tab.name }));
    }
    if (tab.kind === 'pdf') return h('iframe', { class: 'pdf-frame', src: api.rawUrl(tab.path, { v: Date.now() }) });
    if (tab.kind === 'binary') {
      return h('div', { class: 'pad' }, h('p', null, `${tab.name} is a binary file (${fmtSize(tab.size)}).`),
        h('a', { class: 'btn', href: api.rawUrl(tab.path, { download: '1' }) }, 'Download'));
    }
    if (tab.kind === 'diff') return this.renderDiff(tab);
    if (tab.table) return this.renderTable(tab);
    return h('div');
  }

  renderTable(tab) {
    const text = tab.doc.getValue();
    const sep = ext(tab.path) === 'tsv' ? '\t' : (text.split('\n', 1)[0].includes('\t') && !text.split('\n', 1)[0].includes(',') ? '\t' : ',');
    const rows = parseCsv(text, sep, 3000);
    const head = rows.shift() || [];
    const table = h('table', { class: 'csv' },
      h('thead', null, h('tr', null, h('th', null, '#'), head.map((c) => h('th', null, c)))),
      h('tbody', null, rows.map((r, i) => h('tr', null, h('td', { class: 'dim' }, i + 1),
        r.map((c) => h('td', { class: /^-?[\d.,eE+%]+$/.test(c) ? 'num' : '' }, c))))));
    return h('div', { class: 'table-view' },
      h('div', { class: 'viewer-bar' }, h('span', { class: 'dim' }, `${rows.length}${rows.length >= 2999 ? '+' : ''} rows × ${head.length} columns`),
        h('button', { class: 'btn small', onclick: () => { tab.table = false; this.activate(tab); } }, 'Edit as text')),
      h('div', { class: 'table-scroll' }, table));
  }

  renderDiff(tab) {
    const lines = tab.diff.split('\n');
    let newLine = 0;
    const rows = lines.map((l) => {
      const m = l.match(/^@@ -\d+(?:,\d+)? \+(\d+)/);
      let cls = 'ctx', ln = null;
      if (m) { newLine = +m[1]; cls = 'hunk'; } else if (l.startsWith('+++') || l.startsWith('---') || l.startsWith('diff ') || l.startsWith('index ')) cls = 'meta';
      else if (l.startsWith('+')) { cls = 'add'; ln = newLine++; } else if (l.startsWith('-')) cls = 'del';
      else { ln = newLine++; }
      return h('div', { class: `dl ${cls}`, title: ln ? `line ${ln}: click to open` : null,
        onclick: ln ? () => this.open(tab.file, { line: ln }) : null }, l || ' ');
    });
    return h('div', { class: 'diff-view' },
      h('div', { class: 'viewer-bar' }, h('span', null, `Changes in ${relPath(tab.file, this.project)} vs HEAD`),
        h('button', { class: 'btn small', onclick: () => this.open(tab.file) }, 'Open file')),
      h('div', { class: 'diff-body' }, tab.diff.trim() ? rows : h('div', { class: 'dim pad' }, 'No changes.')));
  }

  renderTabs() {
    clear(this.tabbar);
    for (const t of this.tabs) {
      const dirty = this.isDirty(t);
      const el = h('div', { class: 'tab' + (t === this.active ? ' active' : '') + (t.conflict ? ' conflict' : ''),
        title: t.path, draggable: 'true',
        onmousedown: (e) => { if (e.button === 1) { e.preventDefault(); this.closeTab(t); } },
        onclick: (e) => { if (!e.target.closest('.tab-x')) this.activate(t); },
        oncontextmenu: (e) => { e.preventDefault(); this.tabMenu(e, t); } },
        h('span', { class: 'tab-name' }, t.kind === 'diff' ? `Δ ${t.name}` : t.name),
        h('button', { class: 'tab-x' + (dirty ? ' dirty' : ''), title: dirty ? 'Unsaved changes' : 'Close',
          onclick: () => this.closeTab(t) }, dirty ? '●' : '×'));
      el.addEventListener('dragstart', (e) => { this.dragTab = t; e.dataTransfer.effectAllowed = 'move'; });
      el.addEventListener('dragover', (e) => { if (this.dragTab) e.preventDefault(); });
      el.addEventListener('drop', (e) => {
        e.preventDefault();
        if (!this.dragTab || this.dragTab === t) return;
        this.tabs.splice(this.tabs.indexOf(this.dragTab), 1);
        this.tabs.splice(this.tabs.indexOf(t), 0, this.dragTab);
        this.dragTab = null; this.renderTabs(); this.persistTabs();
      });
      this.tabbar.append(el);
    }
    const act = this.tabbar.querySelector('.tab.active');
    act && act.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  tabMenu(e, t) {
    contextMenu(e.clientX, e.clientY, [
      { label: 'Close', run: () => this.closeTab(t) },
      { label: 'Close others', run: () => this.tabs.filter((x) => x !== t).forEach((x) => this.closeTab(x)) },
      '-',
      { label: 'Copy path', run: () => copyText(t.path) },
      { label: 'Reveal in file tree', run: () => { this.showPane('files'); this.tree.reveal(t.path); } },
      t.kind === 'text' ? { label: 'Diff vs HEAD', run: () => this.openDiff(t.path) } : null,
    ]);
  }

  async closeTab(t) {
    if (this.isDirty(t)) {
      const ok = await this.save(t);
      if (!ok && !(await confirmBox('Discard changes?', `${t.name} could not be saved. Close it anyway and lose your changes?`, 'Discard', true))) return;
    }
    const i = this.tabs.indexOf(t);
    if (i < 0) return;
    this.tabs.splice(i, 1);
    if (this.active === t) this.activate(this.tabs[Math.min(i, this.tabs.length - 1)] || null);
    else this.renderTabs();
    this.persistTabs();
  }

  persistTabs() {
    store.set(`tabs.${this.key}`, {
      open: this.tabs.filter((t) => t.kind !== 'diff').map((t) => t.path),
      active: this.active ? this.active.path : null,
    });
  }

  async restoreTabs() {
    const saved = store.get(`tabs.${this.key}`);
    if (!saved || !saved.open) return;
    for (const p of saved.open.slice(0, 15)) if (!this.tabByPath(p)) await this.open(p, { background: true });
    const act = saved.active && this.tabByPath(saved.active);
    if (act) this.activate(act); else if (this.tabs.length && !this.active) this.activate(this.tabs[0]);
    this.renderTabs();
  }

  gotoLine(line, col = 0, select = 0) {
    const doc = this.cm.getDoc();
    const l = Math.max(0, Math.min(doc.lineCount() - 1, line - 1));
    const from = { line: l, ch: col || 0 };
    if (select) doc.setSelection(from, { line: l, ch: (col || 0) + select }); else doc.setCursor(from);
    const top = this.cm.charCoords(from, 'local').top;
    this.cm.scrollTo(null, top - this.cm.getScrollInfo().clientHeight / 3);
    this.flashLines(doc, l, l);
    setTimeout(() => this.cm.focus(), 0);
  }

  flashLines(doc, a, b) {
    const hs = [];
    for (let i = a; i <= b && i < doc.lineCount(); i++) hs.push(doc.addLineClass(i, 'background', 'cm-flash'));
    setTimeout(() => hs.forEach((x) => doc.removeLineClass(x, 'background', 'cm-flash')), 1800);
  }

  // ================================================================ saving & external changes

  async save(tab, { auto = false, force = false } = {}) {
    if (!tab || tab.kind !== 'text') return true;
    if (!this.isDirty(tab) && !force) return true;
    if (tab.conflict && !force) { this.renderBanner(); return false; }
    if (tab.saving) { await tab.saving; return this.save(tab, { auto, force }); }
    const gen = tab.doc.changeGeneration();
    const content = tab.doc.getValue();
    this.lastSaveAt = Date.now();
    let done;
    tab.saving = new Promise((r) => { done = r; });
    try {
      const r = await this.api.post('/file', { path: tab.path, content, base: tab.version, force, encoding: tab.encoding });
      tab.version = r.version;
      tab.savedGen = gen;
      tab.conflict = false;
      tab.deleted = false;
      if (this.paperVersions && tab.path in this.paperVersions) { this.paperVersions[tab.path] = r.version; this.aiContextChanged(); }
      return true;
    } catch (e) {
      if (e.status === 409) {
        tab.conflict = true;
        if (!auto) toast(`${tab.name} changed on disk; resolve the conflict first`, 'warn');
      } else toast(`Save failed: ${e.message}`, 'error');
      return false;
    } finally {
      tab.saving = null;
      this.lastSaveAt = Date.now();
      done();
      this.renderTabs();
      this.renderBanner();
    }
  }

  async saveAll(quiet) {
    const res = await Promise.all(this.tabs.filter((t) => this.isDirty(t)).map((t) => this.save(t, { auto: quiet })));
    return res.every(Boolean);
  }

  async poll() {
    if (!this.visible() || this.polling) return;
    this.polling = true;
    try {
      const textTabs = this.tabs.filter((t) => t.kind === 'text');
      const paths = textTabs.map((t) => t.path);
      if (this.pdfPath) paths.push(this.pdfPath);
      for (const f of this.paperFiles || []) if (!paths.includes(f)) paths.push(f);
      if (!paths.length) return;
      const st = await this.api.post('/stat', { paths });
      this.checkPaperFiles(st);
      for (const t of textTabs) {
        const s = st[t.path];
        if (t.saving) continue;
        if (s === null) {
          if (!t.deleted) { t.deleted = true; this.renderBanner(); }
          continue;
        }
        if (t.deleted) { t.deleted = false; this.renderBanner(); }
        if (s && s.version !== t.version) {
          if (!this.isDirty(t)) await this.reloadFromDisk(t);
          else if (!t.conflict) { t.conflict = true; this.renderTabs(); this.renderBanner(); }
        }
      }
      const ps = this.pdfPath && st[this.pdfPath];
      if (ps && ps.version !== this.loadedPdfVersion && !this.build.running && !this.pdfLoading) {
        // Someone else rebuilt the PDF (a terminal, an agent, `make`): reload it and its problems.
        await this.loadPdf(ps.version);
        this.refreshBuildStatus();
      }
    } catch (e) { /* offline: try again next tick */ } finally { this.polling = false; }
  }

  // Rebuild when a file of the paper changes on disk without us saving it (e.g. an agent edited it).
  checkPaperFiles(st) {
    if (!this.paperFiles) return;
    let changed = null;
    for (const f of this.paperFiles) {
      const v = st[f] ? st[f].version : null;
      if (f in this.paperVersions && this.paperVersions[f] !== v && v) changed = f;
      this.paperVersions[f] = v;
    }
    if (changed) this.aiContextChanged();
    const ownSave = this.tabs.some((t) => t.saving) || Date.now() - (this.lastSaveAt || 0) < 3000;
    if (changed && !ownSave && this.s.autoBuild && this.paper) {
      clearTimeout(this.autoBuildTimer);
      this.autoBuildTimer = setTimeout(() => {
        if (this.disposed || this.build.running) return;
        toast(`${basename(changed)} changed on disk: rebuilding`, 'info', 2500);
        this.runBuild();
      }, 2000);
    }
  }

  async loadPaperFiles() {
    if (!this.paper) { this.paperFiles = null; return; }
    try {
      const d = await this.api.get('/outline', { main: this.paper });
      this.paperFiles = d.files;
      this.paperVersions = {};
      this.outlineData = d;
    } catch (e) { this.paperFiles = null; }
    this.ai.refreshSession();
  }

  // The AI session's view of which paper files it has seen is shown in the AI tab and the outline.
  aiContextChanged() {
    clearTimeout(this.aiCtxTimer);
    this.aiCtxTimer = setTimeout(() => this.ai.refreshSession(), 1500);
  }

  async reloadFromDisk(tab, { flash = true } = {}) {
    let r;
    try { r = await this.api.get('/file', { path: tab.path }); } catch (e) { return; }
    if (r.binary) return;
    const doc = tab.doc;
    const old = doc.getValue(), neu = r.content;
    if (old !== neu) {
      // Apply only the changed middle so the cursor, scroll and undo history survive.
      let a = 0;
      while (a < old.length && a < neu.length && old[a] === neu[a]) a++;
      let b = 0;
      while (b < old.length - a && b < neu.length - a && old[old.length - 1 - b] === neu[neu.length - 1 - b]) b++;
      const from = doc.posFromIndex(a), to = doc.posFromIndex(old.length - b);
      const mid = neu.slice(a, neu.length - b);
      doc.replaceRange(mid, from, to, '+external');
      if (flash && tab === this.active) this.flashLines(doc, from.line, from.line + mid.split('\n').length - 1);
      if (tab.table && tab === this.active) this.activate(tab);
    }
    tab.version = r.version;
    tab.savedGen = doc.changeGeneration();
    tab.conflict = false;
    this.renderTabs();
    this.renderBanner();
  }

  renderBanner() {
    clear(this.banner);
    const t = this.active;
    if (!t) return;
    if (t.deleted) {
      this.banner.append(h('div', { class: 'banner warn' }, `${t.name} was deleted or moved on disk.`,
        h('button', { class: 'btn small', onclick: () => this.save(t, { force: true }) }, 'Save my copy'),
        h('button', { class: 'btn small', onclick: () => { t.doc.markClean(); t.savedGen = t.doc.changeGeneration(); this.closeTab(t); } }, 'Close')));
    } else if (t.conflict) {
      this.banner.append(h('div', { class: 'banner warn' },
        h('span', null, h('b', null, t.name), ' changed on disk while you had unsaved edits.'),
        h('button', { class: 'btn small', onclick: () => this.showConflict(t) }, 'Compare'),
        h('button', { class: 'btn small', onclick: () => this.reloadFromDisk(t) }, 'Use disk version'),
        h('button', { class: 'btn small danger', onclick: () => this.save(t, { force: true }) }, 'Overwrite with mine')));
    }
  }

  async showConflict(t) {
    const r = await this.api.get('/file', { path: t.path });
    const d = lineDiff(r.content, t.doc.getValue());
    const body = h('div', { class: 'diff-body' }, d.filter((x, i) => x.op !== ' ' || d.slice(Math.max(0, i - 2), i + 3).some((y) => y.op !== ' '))
      .map((x) => h('div', { class: `dl ${x.op === '+' ? 'add' : x.op === '-' ? 'del' : 'ctx'}` }, `${x.op} ${x.text}`)));
    const m = modal(h('div', { class: 'dialog' }, h('h3', null, `${t.name}: disk (−) vs your edits (+)`), body,
      h('div', { class: 'dialog-buttons' },
        h('button', { onclick: () => { m.close(); this.reloadFromDisk(t); } }, 'Use disk version'),
        h('button', { class: 'danger', onclick: () => { m.close(); this.save(t, { force: true }); } }, 'Overwrite with mine'))), { wide: true });
  }

  // ================================================================ papers, build, PDF

  async setPaper(main, { openMain } = {}) {
    this.paper = main;
    if (this.paperSelect) this.paperSelect.value = main || '';
    const p = this.papers.find((x) => x.main === main);
    if (p) store.set(`paper.${this.key}`, p.rel);
    const url = new URL(location.href);
    const base = location.hash.split('?')[0];
    history.replaceState(null, '', url.pathname + base + (p ? `?paper=${encodeURIComponent(p.rel)}` : ''));
    this.pdfPath = main ? main.replace(/\.tex$/, '.pdf') : null;
    this.loadedPdfVersion = null;
    this.issues = [];
    this.renderProblems();
    this.buildBtn.disabled = !main;
    if (!main) {
      this.pdf.showMessage('No LaTeX document (\\documentclass) found in this project.');
      return;
    }
    if (openMain) await this.open(main);
    this.loadPaperFiles();
    await this.refreshBuildStatus(true);
    this.outlineData = null;
    if (!this.sidePanes.outline.classList.contains('hidden')) this.refreshOutline();
  }

  async refreshBuildStatus(initial) {
    if (!this.paper) return;
    let st;
    try { st = await this.api.get('/build', { main: this.paper, since: 0 }); } catch (e) { toast(e.message, 'error'); return; }
    this.build.id = st.id;
    this.build.log = st.log || '';
    this.build.logLen = st.log_len;
    this.issues = st.issues;
    this.renderProblems();
    this.renderLog();
    this.setStatus(st);
    if (st.state === 'running') this.followBuild();
    else if (initial || st.pdf_version !== this.loadedPdfVersion) {
      if (st.pdf_version) await this.loadPdf(st.pdf_version);
      else this.pdf.showMessage('Not built yet. Press ▶ Build.');
    }
  }

  async runBuild(force = false) {
    if (!this.paper) return;
    await this.saveAll();
    try {
      await this.api.post('/build', { main: this.paper, force });
    } catch (e) { toast(`Build: ${e.message}`, 'error'); return; }
    this.followBuild();
  }

  async stopBuild() {
    await this.api.post('/build/stop', { main: this.paper }).catch(() => {});
  }

  async followBuild() {
    if (this.build.following) return;
    this.build.following = true;
    this.build.running = true;
    this.buildBtn.textContent = '■ Stop';
    this.buildBtn.classList.add('running');
    let st = null;
    const main = this.paper;
    let since = 0, id = null;
    this.build.log = '';
    try {
      for (;;) {
        st = await this.api.get('/build', { main, since });
        if (this.disposed || this.paper !== main) return;
        if (id !== null && st.id !== id) { since = 0; this.build.log = ''; id = st.id; continue; }
        id = st.id;
        this.build.log += st.log;
        since = st.log_len;
        this.renderLog();
        this.setStatus(st);
        if (st.state !== 'running') break;
        await sleep(400);
      }
    } catch (e) {
      toast(`Build status: ${e.message}`, 'error');
    } finally {
      this.build.following = false;
      this.build.running = false;
      this.buildBtn.textContent = '▶ Build';
      this.buildBtn.classList.remove('running');
    }
    if (!st || this.disposed) return;
    this.issues = st.issues;
    this.renderProblems();
    this.markIssues();
    const errs = this.issues.filter((i) => i.severity === 'error').length;
    if (errs) this.showBottom('problems');
    if (st.pdf_version && st.pdf_version !== this.loadedPdfVersion) await this.loadPdf(st.pdf_version);
    if (!this.sidePanes.outline.classList.contains('hidden')) this.refreshOutline();
    const known = this.paperVersions || {};
    await this.loadPaperFiles();
    if (this.paperFiles) for (const f of this.paperFiles) if (f in known) this.paperVersions[f] = known[f];
  }

  setStatus(st) {
    const b = this.buildStatus;
    const errs = (st.issues || []).filter((i) => i.severity === 'error').length;
    const warns = (st.issues || []).filter((i) => i.severity === 'warning').length;
    b.className = 'build-status';
    if (st.state === 'running') {
      b.classList.add('running');
      b.textContent = `building… ${Math.max(0, Date.now() / 1000 - st.started).toFixed(0)}s`;
    } else if (st.state === 'done') {
      b.classList.add(st.ok ? 'ok' : 'fail');
      const dur = (st.finished - st.started).toFixed(1);
      b.textContent = st.ok ? `✓ ${dur}s` : (errs ? `✗ ${errs} error${errs > 1 ? 's' : ''}` : `✗ exit ${st.returncode}`);
      if (warns) b.textContent += ` · ${warns} warning${warns > 1 ? 's' : ''}`;
    } else {
      b.textContent = errs ? `✗ ${errs} error${errs > 1 ? 's' : ''} (last log)` : (warns ? `${warns} warning${warns > 1 ? 's' : ''}` : '');
      if (errs) b.classList.add('fail');
    }
  }

  buildPdfPane() {
    this.pageLabel = h('span', { class: 'page-label' }, '–');
    this.zoomLabel = h('button', { class: 'zoom-label', title: 'Fit width', onclick: () => this.pdf.setFit('width') }, '');
    const bar = h('div', { class: 'pdf-toolbar' },
      this.pageLabel,
      h('span', { class: 'spacer' }),
      h('button', { class: 'icon-btn', title: 'Zoom out', onclick: () => this.pdf.zoomBy(1 / 1.15) }, '−'),
      this.zoomLabel,
      h('button', { class: 'icon-btn', title: 'Zoom in', onclick: () => this.pdf.zoomBy(1.15) }, '+'),
      h('button', { class: 'icon-btn', title: 'Fit page', onclick: () => this.pdf.setFit('page') }, '⤢'),
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn small', title: `Show the cursor position in the PDF (${modKey}J)`, onclick: () => this.syncToPdf() }, '→ PDF'),
      h('button', { class: 'icon-btn', title: 'Reload PDF', onclick: () => this.loadPdf(this.loadedPdfVersion || 'r') }, '↻'),
      h('button', { class: 'icon-btn', title: 'Open the PDF in a new browser tab', onclick: () => this.pdfPath && window.open(this.api.rawUrl(this.pdfPath, { v: Date.now() }), '_blank') }, '⧉'));
    const host = h('div', { class: 'pdf-host' });
    this.pdf = new PDFView(host, {
      onInverseSearch: (page, x, y) => this.syncFromPdf(page, x, y),
      onStatus: (s) => {
        this.pageLabel.textContent = s.pages ? `${s.page} / ${s.pages}` : '–';
        this.zoomLabel.textContent = `${Math.round(s.scale * 100)}%`;
      },
    });
    return h('section', { class: 'ws-pdf' }, bar, host);
  }

  async loadPdf(version) {
    if (!this.pdfPath) return;
    this.pdfLoading = true;
    try {
      const ok = await this.pdf.load(this.api.rawUrl(this.pdfPath, { v: version }));
      if (ok) this.loadedPdfVersion = version;
    } finally { this.pdfLoading = false; }
  }

  async syncToPdf() {
    const t = this.active;
    if (!this.paper || !t || t.kind !== 'text') return;
    const c = this.cm.getCursor();
    try {
      const r = await this.api.get('/synctex/view', { main: this.paper, file: t.path, line: c.line + 1, col: c.ch });
      if (!r.boxes.length) toast('No PDF position for this line (is it part of the selected paper, and built?)', 'warn');
      this.pdf.highlight(r.boxes);
    } catch (e) { toast(e.message, 'error'); }
  }

  async syncFromPdf(page, x, y) {
    if (!this.paper) return;
    try {
      const r = await this.api.get('/synctex/edit', { main: this.paper, page, x: x.toFixed(2), y: y.toFixed(2) });
      await this.open(r.file, { line: r.line });
    } catch (e) { toast(e.message, 'warn'); }
  }

  // ================================================================ bottom panel

  buildBottom() {
    this.problemsTab = h('button', { dataset: { tab: 'problems' }, onclick: () => this.toggleBottom('problems') }, 'Problems');
    this.logTab = h('button', { dataset: { tab: 'log' }, onclick: () => this.toggleBottom('log') }, 'Build log');
    this.aiTab = h('button', { dataset: { tab: 'ai' }, onclick: () => this.toggleBottom('ai') }, '✦ AI');
    this.showBadboxes = store.get('problems.badbox', false);
    this.showWarnings = store.get('problems.warn', true);
    const filt = h('span', { class: 'bottom-filters' },
      h('label', null, h('input', { type: 'checkbox', checked: this.showWarnings, onchange: (e) => { this.showWarnings = e.target.checked; store.set('problems.warn', this.showWarnings); this.renderProblems(); this.markIssues(); } }), 'warnings'),
      h('label', null, h('input', { type: 'checkbox', checked: this.showBadboxes, onchange: (e) => { this.showBadboxes = e.target.checked; store.set('problems.badbox', this.showBadboxes); this.renderProblems(); this.markIssues(); } }), 'bad boxes'));
    this.problemsEl = h('div', { class: 'problems' });
    this.logEl = h('pre', { class: 'build-log' });
    this.bottomBody = h('div', { class: 'bottom-body' }, this.problemsEl, this.logEl, this.ai.el);
    const handle = h('div', { class: 'bottom-handle' });
    const el = h('div', { class: 'bottom collapsed' }, handle,
      h('div', { class: 'bottom-tabs' }, this.problemsTab, this.logTab, this.aiTab, h('span', { class: 'spacer' }), this.bottomFilters = filt,
        h('button', { class: 'icon-btn', title: 'Collapse', onclick: () => this.bottomEl.classList.add('collapsed') }, '▾')),
      this.bottomBody);
    this.bottomEl = el;
    el.style.setProperty('--bottom-h', `${store.get('layout.bottom', 200)}px`);
    handle.addEventListener('mousedown', (e) => {
      e.preventDefault();
      const startY = e.clientY, startH = this.bottomBody.offsetHeight;
      document.body.classList.add('dragging-v');
      const move = (ev) => { const hh = Math.max(60, Math.min(innerHeight * 0.7, startH + startY - ev.clientY)); el.style.setProperty('--bottom-h', `${hh}px`); store.set('layout.bottom', hh); };
      const up = () => { document.body.classList.remove('dragging-v'); document.removeEventListener('mousemove', move); document.removeEventListener('mouseup', up); this.cm.refresh(); };
      document.addEventListener('mousemove', move); document.addEventListener('mouseup', up);
    });
    this.bottomTab = 'problems';
    return el;
  }

  toggleBottom(tab) {
    if (!this.bottomEl.classList.contains('collapsed') && this.bottomTab === tab) this.bottomEl.classList.add('collapsed');
    else this.showBottom(tab);
  }

  showBottom(tab) {
    this.bottomTab = tab;
    this.bottomEl.classList.remove('collapsed');
    this.problemsTab.classList.toggle('active', tab === 'problems');
    this.logTab.classList.toggle('active', tab === 'log');
    this.aiTab.classList.toggle('active', tab === 'ai');
    this.problemsEl.classList.toggle('hidden', tab !== 'problems');
    this.logEl.classList.toggle('hidden', tab !== 'log');
    this.ai.el.classList.toggle('hidden', tab !== 'ai');
    this.bottomFilters.classList.toggle('hidden', tab !== 'problems');
    if (tab === 'ai') this.ai.refreshSession();
    if (tab === 'log') this.logEl.scrollTop = this.logEl.scrollHeight;
    this.cm.refresh();
  }

  visibleIssues() {
    return this.issues.filter((i) => i.severity === 'error' || (i.severity === 'warning' && this.showWarnings) || (i.severity === 'badbox' && this.showBadboxes));
  }

  renderProblems() {
    const counts = { error: 0, warning: 0, badbox: 0 };
    this.issues.forEach((i) => { counts[i.severity] = (counts[i.severity] || 0) + 1; });
    fill(this.problemsTab, 'Problems', counts.error ? h('span', { class: 'count err' }, counts.error) : null,
      counts.warning ? h('span', { class: 'count warn' }, counts.warning) : null);
    clear(this.problemsEl);
    const list = this.visibleIssues();
    if (!list.length) { this.problemsEl.append(h('div', { class: 'dim pad' }, this.issues.length ? 'Only hidden kinds of problems (see the filters).' : 'No problems.')); return; }
    for (const i of list) {
      const inProject = i.file && i.file.startsWith(this.project + '/');
      const where = i.file ? `${inProject ? relPath(i.file, this.project) : basename(i.file)}${i.line ? `:${i.line}` : ''}` : '';
      this.problemsEl.append(h('div', { class: `problem ${i.severity}` + (inProject ? ' link' : ''), title: i.raw || i.message,
        onclick: inProject ? () => this.open(i.file, { line: i.line || 1 }) : null },
        h('span', { class: 'sev' }, i.severity === 'error' ? '✗' : i.severity === 'warning' ? '!' : '▭'),
        h('span', { class: 'msg' }, i.message), h('span', { class: 'where dim' }, where),
        this.ai.ready && i.severity !== 'badbox' ? h('button', { class: 'btn small ai-fix', title: 'Let the AI agent fix this in the files',
          onclick: (e) => { e.stopPropagation(); this.ai.fixIssue(i); } }, '✦ Fix') : null));
    }
  }

  renderLog() {
    const atBottom = this.logEl.scrollTop + this.logEl.clientHeight >= this.logEl.scrollHeight - 30;
    this.logEl.textContent = this.build.log;
    if (atBottom) this.logEl.scrollTop = this.logEl.scrollHeight;
  }

  markIssues() {
    const t = this.active;
    if (!t || t.kind !== 'text' || !this.cm) return;
    this.cm.clearGutter('cm-issues');
    (t.issueLines || []).forEach((hd) => t.doc.removeLineClass(hd, 'background'));
    t.issueLines = [];
    for (const i of this.visibleIssues()) {
      if (i.file !== t.path || !i.line) continue;
      const marker = h('span', { class: `gutter-issue ${i.severity}`, title: i.message }, i.severity === 'error' ? '●' : '▲');
      this.cm.setGutterMarker(i.line - 1, 'cm-issues', marker);
      if (i.severity === 'error') t.issueLines.push(t.doc.addLineClass(i.line - 1, 'background', 'cm-error-line'));
    }
  }

  // ================================================================ outline

  async refreshOutline() {
    const pane = this.sidePanes.outline;
    if (!this.paper) { fill(pane, h('div', { class: 'dim pad' }, 'No LaTeX document.')); return; }
    let d;
    try { d = await this.api.get('/outline', { main: this.paper }); } catch (e) { fill(pane, h('div', { class: 'pad err' }, e.message)); return; }
    const words = h('span', { class: 'dim' }, '');
    fill(pane, 
      h('div', { class: 'pane-head' }, h('b', null, basename(this.paper)), words,
        h('button', { class: 'icon-btn', title: 'Refresh', onclick: () => this.refreshOutline() }, '↻')),
      h('div', { class: 'outline' }, this.outlineEls = d.items.map((it) => h('div', { class: `ol-item lvl${it.level} ${it.kind}`,
        title: `${relPath(it.file, this.project)}:${it.line}`, onclick: () => this.open(it.file, { line: it.line }) },
        h('span', { class: 'ol-title' }, it.title || it.kind),
        it.kind !== 'bibliography' ? h('button', { class: 'ol-ai', title: 'Review this section with AI, paragraph by paragraph',
          onclick: (e) => { e.stopPropagation(); this.ai.reviewMenu(it, e.currentTarget); } }, '✦') : null))),
      d.todos.length ? h('details', { class: 'todos', open: true }, h('summary', null, `TODOs (${d.todos.length})`),
        d.todos.map((t) => h('div', { class: 'todo', onclick: () => this.open(t.file, { line: t.line }), title: `${relPath(t.file, this.project)}:${t.line}` },
          h('span', { class: 'todo-kind' }, t.kind), ' ', t.text || h('span', { class: 'dim' }, relPath(t.file, this.project) + ':' + t.line)))) : null,
      h('details', { class: 'paper-files' }, h('summary', null, `Files in this paper (${d.files.length})`),
        d.files.map((f) => h('div', { class: 'todo', onclick: () => this.open(f) }, relPath(f, this.project)))));
    this.api.get('/wordcount', { main: this.paper }).then((r) => { words.textContent = `~${r.words.toLocaleString()} words`; }).catch(() => {});
    this.outlineItems = d.items;
    this.decorateOutline();
  }

  // Mark sections whose file the AI paper session has seen (and how often it revised them there).
  decorateOutline() {
    if (!this.outlineEls || !this.outlineItems) return;
    const info = this.ai.outlineInfo(this.outlineItems);
    const tips = { current: 'In the AI session, up to date', changed: 'Changed since the AI session saw it', new: 'Not yet seen by the AI session', none: 'Not yet seen by the AI session' };
    this.outlineEls.forEach((el, i) => {
      el.querySelectorAll('.ol-ctx, .ol-rev, .ol-pend').forEach((x) => x.remove());
      const x = info[i];
      const title = el.querySelector('.ol-title');
      if (x.status) el.prepend(h('span', { class: `ol-ctx st-${x.status}`, title: tips[x.status] || '' }));
      if (x.pending) title.after(h('span', { class: 'ol-pend', title: `${x.pending} AI suggestion${x.pending > 1 ? 's' : ''} waiting for you` }, x.pending));
      if (x.revised) title.after(h('span', { class: 'ol-rev', title: `Revised ${x.revised}× in this AI session` }, `✦${x.revised}`));
    });
  }

  // ================================================================ search

  buildSearchPane() {
    const pane = this.sidePanes.search;
    this.searchInput = h('input', { type: 'search', placeholder: 'Search project…', spellcheck: 'false',
      onkeydown: (e) => { if (e.key === 'Enter') this.runSearch(); } });
    this.searchRegex = h('input', { type: 'checkbox' });
    this.searchCase = h('input', { type: 'checkbox' });
    this.searchGlob = h('input', { type: 'text', placeholder: 'files, e.g. *.tex,*.bib', value: store.get('search.glob', ''),
      onkeydown: (e) => { if (e.key === 'Enter') this.runSearch(); } });
    this.searchResults = h('div', { class: 'search-results' });
    pane.append(h('div', { class: 'search-form' }, this.searchInput,
      h('div', { class: 'search-opts' }, h('label', null, this.searchRegex, '.*'), h('label', null, this.searchCase, 'Aa'), this.searchGlob)),
    this.searchResults);
  }

  async runSearch() {
    const q = this.searchInput.value;
    store.set('search.glob', this.searchGlob.value);
    fill(this.searchResults, h('div', { class: 'dim pad' }, 'Searching…'));
    let r;
    try {
      r = await this.api.get('/search', { path: this.project, q, regex: this.searchRegex.checked ? '1' : '0',
        case: this.searchCase.checked ? '1' : '0', glob: this.searchGlob.value });
    } catch (e) { fill(this.searchResults, h('div', { class: 'pad err' }, e.message)); return; }
    clear(this.searchResults);
    const byFile = new Map();
    r.results.forEach((x) => { if (!byFile.has(x.path)) byFile.set(x.path, []); byFile.get(x.path).push(x); });
    this.searchResults.append(h('div', { class: 'dim pad-s' }, `${r.results.length}${r.truncated ? '+' : ''} matches in ${byFile.size} files`));
    for (const [f, hits] of byFile) {
      this.searchResults.append(h('div', { class: 'sr-file', title: f }, f, h('span', { class: 'dim' }, ` ${hits.length}`)),
        ...hits.map((x) => {
          const pre = x.text.slice(Math.max(0, x.col - 30), x.col), hit = x.text.slice(x.col, x.col + x.len), post = x.text.slice(x.col + x.len, x.col + x.len + 80);
          return h('div', { class: 'sr-hit', onclick: () => this.open(joinPath(this.project, f), { line: x.line, col: x.col, select: x.len }) },
            h('span', { class: 'dim' }, `${x.line}: `), (x.col > 30 ? '…' : '') + pre.trimStart(), h('mark', null, hit), post);
        }));
    }
  }

  // ================================================================ git

  async refreshGit(quiet) {
    if (!this.info.git) {
      fill(this.sidePanes.git, h('div', { class: 'dim pad' }, 'Not a git repository.'));
      return;
    }
    let g;
    try { g = await this.api.get('/git', { path: this.project }); } catch (e) { if (!quiet) toast(e.message, 'error'); return; }
    this.gitFiles = new Map(g.files.map((f) => [joinPath(this.project, f.path), f]));
    this.tree.render();
    const pane = this.sidePanes.git;
    if (pane.classList.contains('hidden') && quiet) return;
    const label = (f) => (f.x === '?' ? 'U' : (f.y !== ' ' ? f.y : f.x));
    fill(pane, 
      h('div', { class: 'pane-head' }, h('b', null, `⎇ ${g.branch}`),
        g.ahead ? h('span', { class: 'dim' }, ` ↑${g.ahead}`) : null, g.behind ? h('span', { class: 'dim' }, ` ↓${g.behind}`) : null,
        h('button', { class: 'icon-btn', title: 'Refresh', onclick: () => this.refreshGit() }, '↻')),
      h('div', { class: 'git-section' }, h('div', { class: 'git-title' }, `Changes (${g.files.length})`),
        g.files.length ? g.files.map((f) => h('div', { class: 'git-file', title: 'Show diff vs HEAD',
          onclick: () => this.openDiff(joinPath(this.project, f.path)) },
        h('span', { class: `git-st st-${label(f)}` }, label(f)), ' ', f.path)) : h('div', { class: 'dim pad-s' }, 'Working tree clean.')),
      h('div', { class: 'git-section' }, h('div', { class: 'git-title' }, 'Recent commits'),
        g.commits.map((c) => h('div', { class: 'git-commit', title: `${c.hash} by ${c.author}` },
          h('span', { class: 'hash' }, c.hash), ' ', c.subject, h('span', { class: 'dim' }, ` · ${relTime(c.time)}`)))));
  }

  async openDiff(path) {
    let r;
    try { r = await this.api.get('/git/diff', { repo: this.project, path }); } catch (e) { toast(e.message, 'error'); return; }
    const key = `diff:${path}`;
    let tab = this.tabByPath(key);
    if (!tab) { tab = { path: key, file: path, name: basename(path), kind: 'diff' }; this.tabs.push(tab); }
    tab.diff = r.diff;
    this.activate(tab);
  }

  // ================================================================ quick open & keys

  async quickOpen() {
    if (!this.fileList || Date.now() - this.fileListAt > 30000) {
      try { this.fileList = (await this.api.get('/files', { path: this.project })).files; this.fileListAt = Date.now(); } catch (e) { toast(e.message, 'error'); return; }
    }
    const files = this.fileList.filter((f) => !(this.s.hideAux && AUX_RE.test(f)));
    const input = h('input', { type: 'text', placeholder: 'Go to file…', spellcheck: 'false' });
    const list = h('div', { class: 'qo-list' });
    let results = [], sel = 0;
    const recent = this.tabs.map((t) => relPath(t.path, this.project));
    const update = () => {
      const q = input.value.trim();
      if (!q) results = recent.concat(files.filter((f) => !recent.includes(f))).slice(0, 60).map((f) => ({ f, hits: [] }));
      else {
        results = [];
        for (const f of files) { const s = fuzzyScore(q, f); if (s) results.push({ f, ...s }); }
        results.sort((a, b) => b.score - a.score);
        results = results.slice(0, 60);
      }
      sel = 0; draw();
    };
    const draw = () => {
      clear(list);
      results.forEach((r, i) => list.append(h('div', { class: 'qo-item' + (i === sel ? ' sel' : ''), onclick: () => pick(i) },
        h('span', { class: 'qo-base' }, highlightHits(r.f, r.hits)))));
      const s = list.querySelector('.sel'); s && s.scrollIntoView({ block: 'nearest' });
    };
    const pick = (i) => { const r = results[i]; if (!r) return; m.close(); this.open(joinPath(this.project, r.f)); };
    input.addEventListener('input', update);
    input.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(results.length - 1, sel + 1); draw(); } else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(0, sel - 1); draw(); } else if (e.key === 'Enter') { e.preventDefault(); pick(sel); }
    });
    const m = modal(h('div', { class: 'quick-open' }, input, list));
    update();
    setTimeout(() => input.focus(), 0);
  }

  keydown(e) {
    const mod = e.metaKey || e.ctrlKey;
    if (!mod || document.querySelector('.modal-back')) return;
    const k = e.key.toLowerCase();
    if (k === 's' && !e.shiftKey) {
      e.preventDefault();
      (async () => {
        const t = this.active;
        const ok = t && t.kind === 'text' ? await this.save(t) : true;
        if (ok && this.s.buildOnSave && this.paper) this.runBuild();
      })();
    } else if (k === 'enter') {
      e.preventDefault(); this.runBuild(e.shiftKey);
    } else if (k === 'p' && !e.shiftKey) {
      e.preventDefault(); this.quickOpen();
    } else if (k === 'f' && e.shiftKey) {
      e.preventDefault();
      const sel = this.cm.getSelection();
      this.showPane('search');
      if (sel && !sel.includes('\n')) this.searchInput.value = sel;
    } else if (k === 'j' && !e.shiftKey) {
      e.preventDefault(); this.syncToPdf();
    } else if (k === 'k' && !e.shiftKey) {
      e.preventDefault(); this.ai.openPopover();
    }
  }

  // ================================================================ file operations (used by the tree)

  async newFile(dir, folder) {
    const name = await askText(folder ? `New folder in ${relPath(dir, this.project) || basename(dir)}` : `New file in ${relPath(dir, this.project) || basename(dir)}`, '', { placeholder: folder ? 'name' : 'name.tex', ok: 'Create' });
    if (!name) return;
    const path = joinPath(dir, name);
    try {
      await this.api.post(folder ? '/mkdir' : '/touch', { path });
      this.tree.expanded.add(dir);
      await this.tree.refresh();
      if (!folder) this.open(path);
    } catch (e) { toast(e.message, 'error'); }
  }

  async renamePath(path) {
    const name = basename(path);
    const dot = name.lastIndexOf('.');
    const to = await askText(`Rename ${name}`, name, { ok: 'Rename', select: [0, dot > 0 ? dot : name.length] });
    if (!to || to === name) return;
    const dst = joinPath(dirname(path), to);
    try {
      const t = this.tabByPath(path);
      if (t && this.isDirty(t)) await this.save(t);
      await this.api.post('/rename', { from: path, to: dst });
      if (t) { t.path = dst; t.name = basename(dst); this.renderTabs(); this.persistTabs(); }
      this.fileList = null;
      this.tree.refresh();
    } catch (e) { toast(e.message, 'error'); }
  }

  async deletePath(path) {
    if (!(await confirmBox(`Delete ${basename(path)}?`, `It will be moved to texfleet's trash folder (${tildify(path, this.home)}).`, 'Delete', true))) return;
    try {
      const r = await this.api.post('/delete', { path, project: this.project });
      const t = this.tabByPath(path);
      if (t) { t.savedGen = t.doc ? t.doc.changeGeneration() : 0; if (t.doc) t.doc.markClean(); await this.closeTab(t); }
      this.fileList = null;
      this.tree.refresh();
      toast(`Moved to ${tildify(r.trash, this.home)}`);
    } catch (e) { toast(e.message, 'error'); }
  }

  async upload(dir, fileList) {
    for (const f of fileList) {
      try {
        await this.api.post('/upload', f, { path: joinPath(dir, f.name) });
        toast(`Uploaded ${f.name}`, 'ok');
      } catch (e) { toast(`${f.name}: ${e.message}`, 'error'); }
    }
    this.tree.expanded.add(dir);
    this.fileList = null;
    this.tree.refresh();
  }
}

// ================================================================ file tree

class Tree {
  constructor(ws, host) {
    this.ws = ws;
    this.root = ws.project;
    this.key = `tree.${ws.key}`;
    this.expanded = new Set(store.get(this.key, [this.root]));
    this.expanded.add(this.root);
    this.entries = new Map();
    this.activePath = null;
    this.list = h('div', { class: 'tree', tabindex: '0' });
    host.append(h('div', { class: 'pane-head' }, h('b', { title: this.root }, basename(this.root)),
      h('span', { class: 'spacer' }),
      h('button', { class: 'icon-btn', title: 'New file', onclick: () => ws.newFile(this.root) }, '+'),
      h('button', { class: 'icon-btn', title: 'New folder', onclick: () => ws.newFile(this.root, true) }, '⊞'),
      h('button', { class: 'icon-btn', title: 'Collapse all', onclick: () => { this.expanded = new Set([this.root]); this.save(); this.render(); } }, '⊟'),
      h('button', { class: 'icon-btn', title: 'Refresh', onclick: () => this.refresh() }, '↻')), this.list);
    this.list.addEventListener('dragover', (e) => {
      if (!e.dataTransfer.types.includes('Files')) return;
      e.preventDefault();
      const row = e.target.closest('.tree-row');
      this.list.querySelectorAll('.drop').forEach((x) => x.classList.remove('drop'));
      (row && row.dataset.dir === '1' ? row : this.list).classList.add('drop');
    });
    this.list.addEventListener('dragleave', (e) => { if (e.target === this.list) this.list.classList.remove('drop'); });
    this.list.addEventListener('drop', (e) => {
      if (!e.dataTransfer.files.length) return;
      e.preventDefault();
      this.list.querySelectorAll('.drop').forEach((x) => x.classList.remove('drop'));
      this.list.classList.remove('drop');
      const row = e.target.closest('.tree-row');
      const dir = row ? (row.dataset.dir === '1' ? row.dataset.path : dirname(row.dataset.path)) : this.root;
      ws.upload(dir, [...e.dataTransfer.files]);
    });
    this.list.addEventListener('contextmenu', (e) => {
      if (e.target.closest('.tree-row')) return;
      e.preventDefault();
      contextMenu(e.clientX, e.clientY, [
        { label: 'New file…', run: () => ws.newFile(this.root) },
        { label: 'New folder…', run: () => ws.newFile(this.root, true) },
      ]);
    });
  }

  save() { store.set(this.key, [...this.expanded]); }

  async refresh(quiet) {
    const paths = [...this.expanded];
    let r;
    try { r = await this.ws.api.post('/ls', { paths }); } catch (e) { if (!quiet) toast(e.message, 'error'); return; }
    for (const p of paths) {
      if (r[p]) this.entries.set(p, r[p]); else { this.entries.delete(p); if (p !== this.root) this.expanded.delete(p); }
    }
    this.render();
  }

  render() {
    const scroll = this.list.scrollTop;
    clear(this.list);
    const hideAux = this.ws.s.hideAux;
    const walk = (dir, depth) => {
      const ents = this.entries.get(dir);
      if (!ents) return;
      for (const e of ents) {
        if (hideAux && !e.dir && AUX_RE.test(e.name)) continue;
        const path = joinPath(dir, e.name);
        const open = e.dir && this.expanded.has(path);
        const git = this.ws.gitFiles.get(path);
        const gitDirty = e.dir && [...this.ws.gitFiles.keys()].some((k) => k.startsWith(path + '/'));
        const isPaper = this.ws.papers.some((p) => p.main === path);
        const row = h('div', { class: 'tree-row' + (path === this.activePath ? ' active' : '') + (e.dir ? ' dir' : '') +
            (git ? ` git-${git.x === '?' ? 'U' : 'M'}` : '') + (gitDirty ? ' git-child' : '') + (e.name.startsWith('.') ? ' hidden-file' : ''),
          style: { paddingLeft: `${8 + depth * 14}px` }, dataset: { path, dir: e.dir ? '1' : '0' },
          title: e.dir ? path : `${path}\n${fmtSize(e.size)} · modified ${relTime(e.mtime)}`,
          onclick: () => this.click(path, e),
          oncontextmenu: (ev) => { ev.preventDefault(); this.menu(ev, path, e); } },
          h('span', { class: 'twisty' }, e.dir ? (open ? '▾' : '▸') : ''),
          h('span', { class: `ficon ${e.dir ? 'd' : ext(e.name)}` }),
          h('span', { class: 'fname' }, e.name),
          isPaper ? h('span', { class: 'paper-tag', title: 'LaTeX root document' }, 'main') : null,
          git ? h('span', { class: 'git-mark' }, git.x === '?' ? 'U' : 'M') : null);
        this.list.append(row);
        if (open) walk(path, depth + 1);
      }
    };
    walk(this.root, 0);
    this.list.scrollTop = scroll;
  }

  async click(path, e) {
    if (e.dir) {
      if (this.expanded.has(path)) this.expanded.delete(path);
      else {
        this.expanded.add(path);
        if (!this.entries.has(path)) {
          try { this.entries.set(path, (await this.ws.api.get('/ls', { path })).entries); } catch (err) { toast(err.message, 'error'); }
        }
      }
      this.save();
      this.render();
    } else {
      this.ws.open(path);
    }
  }

  menu(ev, path, e) {
    const ws = this.ws;
    const dir = e.dir ? path : dirname(path);
    const isTex = !e.dir && ext(path) === 'tex';
    contextMenu(ev.clientX, ev.clientY, [
      { label: 'New file…', run: () => ws.newFile(dir) },
      { label: 'New folder…', run: () => ws.newFile(dir, true) },
      '-',
      { label: 'Rename…', run: () => ws.renamePath(path) },
      { label: 'Copy path', run: () => copyText(path) },
      { label: 'Copy relative path', run: () => copyText(relPath(path, ws.project)) },
      isTex ? { label: 'Copy \\input{…} line', run: () => copyText(`\\input{${relPath(path, dirname(ws.paper || path)).replace(/\.tex$/, '')}}`) } : null,
      !e.dir ? { label: 'Download', run: () => { const a = h('a', { href: ws.api.rawUrl(path, { download: '1' }) }); a.click(); } } : null,
      !e.dir && ws.gitFiles.get(path) ? { label: 'Diff vs HEAD', run: () => ws.openDiff(path) } : null,
      '-',
      { label: 'Delete', danger: true, run: () => ws.deletePath(path) },
    ]);
  }

  highlight(path) {
    this.activePath = path;
    this.list.querySelectorAll('.tree-row.active').forEach((r) => r.classList.remove('active'));
    const row = [...this.list.querySelectorAll('.tree-row')].find((r) => r.dataset.path === path);
    if (row) { row.classList.add('active'); row.scrollIntoView({ block: 'nearest' }); }
  }

  async reveal(path) {
    let d = dirname(path);
    const need = [];
    while (d.length > this.root.length && d.startsWith(this.root)) { need.unshift(d); d = dirname(d); }
    need.forEach((x) => this.expanded.add(x));
    this.save();
    await this.refresh();
    this.highlight(path);
  }
}

// ================================================================ helpers

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const s = document.createElement('script');
    s.src = src; s.onload = resolve; s.onerror = reject;
    document.head.append(s);
  });
}

function parseCsv(text, sep, maxRows) {
  const rows = [];
  let row = [], field = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) {
      if (c === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else q = false; } else field += c;
    } else if (c === '"' && field === '') q = true;
    else if (c === sep) { row.push(field); field = ''; } else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(field); field = ''; rows.push(row); row = [];
      if (rows.length >= maxRows) return rows;
    } else field += c;
  }
  if (field || row.length) { row.push(field); rows.push(row); }
  return rows;
}
