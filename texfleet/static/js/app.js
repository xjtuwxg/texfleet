// texfleet UI entry point: routing between the dashboard and project workspaces, settings, login.

import { hub, setUnauthorizedHandler } from './api.js';
import { Home } from './home.js';
import { Workspace } from './workspace.js';
import { h, clear, fill, store, modal, toast } from './util.js';

const DEFAULTS = {
  theme: 'auto', autosave: true, buildOnSave: true, autoBuild: true, vim: false, wrap: true, spellcheck: true,
  hideAux: true, fontSize: 14, aiButton: true, homeLimit: 8,
};

class App {
  constructor() {
    this.view = document.getElementById('view');
    this.crumbs = document.getElementById('crumbs');
    this.actions = document.getElementById('topbar-actions');
    this.settings = { ...DEFAULTS, ...store.get('settings', {}) };
    this.current = null;
    this.applyTheme();
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => this.applyTheme());
    document.getElementById('settings-btn').addEventListener('click', (e) => this.settingsMenu(e.currentTarget));
    setUnauthorizedHandler(() => this.login());
    window.addEventListener('hashchange', () => this.route());
  }

  async start() {
    try { await hub.machines(); } catch (e) { if (e.status === 401) return; }
    this.route();
  }

  parse() {
    const [path, query] = location.hash.replace(/^#/, '').split('?');
    const params = new URLSearchParams(query || '');
    const m = path.match(/^\/m\/([^/]+)\/p(\/.*)$/);
    if (m) {
      const project = m[2].split('/').map(decodeURIComponent).join('/').replace(/\/+$/, '') || '/';
      return { view: 'project', machine: decodeURIComponent(m[1]), project, paper: params.get('paper') };
    }
    return { view: 'home' };
  }

  async route() {
    const r = this.parse();
    const cur = this.current;
    if (cur instanceof Workspace && r.view === 'project' && cur.machine === r.machine && cur.project === r.project) {
      if (r.paper) { const p = cur.papers.find((x) => x.rel === r.paper); if (p && p.main !== cur.paper) cur.setPaper(p.main, { openMain: true }); }
      return;
    }
    if (cur) {
      if (cur instanceof Workspace && cur.tabs.some((t) => cur.isDirty(t))) await cur.saveAll(true);
      cur.unmount();
    }
    this.setActions([]);
    this.current = r.view === 'project' ? new Workspace(this.view, this, r.machine, r.project, { paper: r.paper }) : new Home(this.view, this);
    document.body.dataset.view = r.view;
    await this.current.mount();
  }

  setCrumbs(items) {
    clear(this.crumbs);
    items.forEach((it, i) => {
      if (i) this.crumbs.append(h('span', { class: 'sep' }, '›'));
      this.crumbs.append(it.href ? h('a', { href: it.href, title: it.title || '' }, it.label) : h('span', { title: it.title || '' }, it.label));
    });
  }

  setActions(nodes) { fill(this.actions, ...nodes); }

  saveSettings() {
    store.set('settings', this.settings);
    this.applyTheme();
    if (this.current && this.current.applySettings) this.current.applySettings();
    if (this.current && this.current.tree) this.current.tree.render();
  }

  applyTheme() {
    let t = this.settings.theme;
    if (t === 'auto') t = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    document.documentElement.dataset.theme = t;
  }

  settingsMenu(anchor) {
    const s = this.settings;
    const box = (key, label, hint) => h('label', { class: 'set-row', title: hint || '' },
      h('input', { type: 'checkbox', checked: !!s[key], onchange: (e) => { s[key] = e.target.checked; this.saveSettings(); } }), label);
    const theme = h('select', { onchange: (e) => { s.theme = e.target.value; this.saveSettings(); } },
      ['auto', 'light', 'dark'].map((t) => h('option', { value: t, selected: s.theme === t }, t)));
    const font = h('input', { type: 'number', min: 10, max: 24, value: s.fontSize, style: { width: '4em' },
      onchange: (e) => { s.fontSize = Math.max(10, Math.min(24, +e.target.value || 14)); this.saveSettings(); } });
    const limit = h('input', { type: 'number', min: 0, max: 200, value: s.homeLimit, style: { width: '4em' },
      onchange: (e) => { s.homeLimit = Math.max(0, Math.min(200, Math.round(+e.target.value) || 0)); this.saveSettings(); } });
    modal(h('div', { class: 'dialog settings' },
      h('h3', null, 'Settings'),
      box('autosave', 'Autosave while typing', 'Saves about a second after you stop typing'),
      box('buildOnSave', 'Build when saving with ⌘S / Ctrl-S'),
      box('autoBuild', 'Rebuild when paper files change on disk', 'e.g. when an AI agent or another editor changes a section'),
      box('wrap', 'Wrap long lines'),
      box('spellcheck', 'Spell check (LaTeX, Markdown)'),
      box('vim', 'Vim key bindings'),
      box('hideAux', 'Hide LaTeX auxiliary files (.aux, .log, …)'),
      box('aiButton', 'Show the ✦ AI button when text is selected', 'Revise with the agent CLI on the paper\'s machine; ⌘/Ctrl-K works either way'),
      h('div', { class: 'set-row', title: 'Pinned projects are always shown; 0 shows every project' }, 'Projects shown per machine ', limit),
      h('div', { class: 'set-row' }, 'Editor font size ', font),
      h('div', { class: 'set-row' }, 'Theme ', theme),
      h('p', { class: 'dim small' }, 'Shortcuts: ⌘/Ctrl-S save (and build) · ⌘/Ctrl-Enter build · ⌘/Ctrl-P go to file · ⌘/Ctrl-Shift-F search · ⌘/Ctrl-J show cursor in PDF · ⌘/Ctrl-K revise selection with AI · ⌘/Ctrl-/ comment · ⌘/Ctrl-B/I bold/emph · double-click PDF → source')));
  }

  login() {
    if (this.loggingIn) return;
    this.loggingIn = true;
    const input = h('input', { type: 'password', placeholder: 'access token', autocomplete: 'current-password' });
    const err = h('div', { class: 'err' });
    const form = h('form', { class: 'dialog', onsubmit: async (e) => {
      e.preventDefault();
      try {
        await hub.auth(input.value.trim());
        location.reload();
      } catch (ex) { err.textContent = ex.message; }
    } },
    h('h3', null, 'texfleet: sign in'),
    h('p', null, 'Paste the access token. On the server, ', h('code', null, 'texfleet url'), ' prints a link that signs you in, and ',
      h('code', null, 'cat ~/.config/texfleet/token'), ' shows the token.'),
    input, err, h('div', { class: 'dialog-buttons' }, h('button', { type: 'submit', class: 'primary' }, 'Sign in')));
    clear(this.view);
    modal(form, { onClose: () => { this.loggingIn = false; } });
    setTimeout(() => input.focus(), 0);
  }
}

const app = new App();
window.texfleet = app;
app.start().catch((e) => toast(e.message, 'error'));
