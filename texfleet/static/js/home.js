// Dashboard: every machine, its projects, their papers, git state and the tmux sessions in them.

import { Api, hub } from './api.js';
import { h, clear, fill, relTime, tildify, store, toast, askText, copyText, contextMenu, confirmBox } from './util.js';

export function projectHash(machine, project, paper) {
  let s = `#/m/${encodeURIComponent(machine)}/p${project.split('/').map(encodeURIComponent).join('/')}`;
  if (paper) s += `?paper=${encodeURIComponent(paper)}`;
  return s;
}

export function rememberRecent(machine, project, name) {
  const rec = store.get('recent', []).filter((r) => !(r.machine === machine && r.project === project));
  rec.unshift({ machine, project, name, ts: Date.now() / 1000 });
  store.set('recent', rec.slice(0, 12));
}

export class Home {
  constructor(view, app) {
    this.view = view;
    this.app = app;
    this.filter = store.get('home.filter', '');
    this.data = {};      // machine -> {projects, tmux, info, error}
    this.timer = null;
  }

  async mount() {
    this.app.setCrumbs([]);
    this.app.setActions([
      h('button', { class: 'btn', title: 'Rescan all machines', onclick: () => this.load(true) }, '↻ Rescan'),
    ]);
    this.filterInput = h('input', { type: 'search', class: 'home-filter', placeholder: 'Filter projects…', value: this.filter,
      oninput: () => { this.filter = this.filterInput.value; store.set('home.filter', this.filter); this.render(); } });
    this.recentEl = h('div', { class: 'recent' });
    this.machinesEl = h('div', { class: 'machines' });
    fill(this.view, h('div', { class: 'home' },
      h('div', { class: 'home-head' }, this.filterInput),
      this.recentEl, this.machinesEl));
    document.title = 'texfleet';
    await this.load(false);
    this.timer = setInterval(() => { if (document.visibilityState === 'visible') this.load(false, true); }, 30000);
  }

  unmount() { clearInterval(this.timer); }

  async load(refresh, quiet) {
    let ms;
    try { ms = await hub.machines(); } catch (e) { if (!quiet) toast(e.message, 'error'); return; }
    this.machines = ms.machines;
    if (!quiet) this.render();
    await Promise.all(this.machines.map(async (m) => {
      const api = new Api(m.name);
      const d = this.data[m.name] || (this.data[m.name] = {});
      if (!quiet) { d.loading = true; this.render(); }
      try {
        const [info, pj] = await Promise.all([api.get('/info'), api.get('/projects', refresh ? { refresh: '1' } : null)]);
        Object.assign(d, { info, projects: pj.projects, tmux: pj.tmux, error: null });
        m.status = 'online';
      } catch (e) {
        d.error = e.message; m.status = 'error';
      }
      d.loading = false;
      this.render();
    }));
  }

  render() {
    this.renderRecent();
    clear(this.machinesEl);
    for (const m of this.machines || []) this.machinesEl.append(this.renderMachine(m));
  }

  renderRecent() {
    const rec = store.get('recent', []);
    clear(this.recentEl);
    if (!rec.length) return;
    this.recentEl.append(h('span', { class: 'label' }, 'Recent'),
      ...rec.slice(0, 8).map((r) => h('a', { class: 'chip', href: projectHash(r.machine, r.project), title: `${r.machine}:${r.project}` },
        h('span', { class: 'chip-machine' }, r.machine), r.name)));
  }

  renderMachine(m) {
    const d = this.data[m.name] || {};
    const home = d.info && d.info.home;
    const headMore = h('span', { class: 'machine-more' });
    const head = h('div', { class: 'machine-head' },
      h('h2', null, m.name),
      h('span', { class: `badge ${m.status}` }, d.loading && !d.projects ? 'connecting…' : m.status),
      d.info ? h('span', { class: 'dim' }, `${d.info.platform} · ${d.info.roots.map((r) => tildify(r, home)).join(', ')}`) : null,
      d.info && !d.info.tools.latexmk ? h('span', { class: 'warn-text', title: 'Papers can be edited here but not compiled' }, 'no latexmk') : null,
      h('span', { class: 'spacer' }),
      headMore,
      h('button', { class: 'btn small', onclick: () => this.addProject(m.name) }, '+ Add folder'));
    const sec = h('section', { class: 'machine' }, head);
    if (d.error) {
      const isMissing = /not installed/.test(d.error);
      sec.append(h('div', { class: 'machine-error' }, h('pre', null, d.error),
        h('div', null,
          h('button', { class: 'btn', onclick: () => this.reconnect(m.name) }, 'Retry'),
          m.kind === 'ssh' ? h('button', { class: isMissing ? 'btn primary' : 'btn', onclick: () => this.deploy(m.name) },
            isMissing ? `Install texfleet on ${m.name}` : 'Reinstall texfleet') : null)));
      return sec;
    }
    if (!d.projects) { sec.append(h('div', { class: 'dim pad' }, 'Loading…')); return sec; }
    const f = this.filter.trim().toLowerCase();
    let projects = d.projects.filter((p) => !f || p.name.toLowerCase().includes(f) || p.path.toLowerCase().includes(f) ||
      p.papers.some((x) => x.rel.toLowerCase().includes(f)));
    // Activity: the newest file in the project, or when it was last opened here, whichever is later.
    const opened = new Map(store.get('recent', []).filter((r) => r.machine === m.name).map((r) => [r.project, r.ts]));
    const active = (p) => Math.max(p.modified || 0, opened.get(p.path) || 0);
    const tex = (p) => p.papers.some((x) => !x.minor);
    projects.sort((a, b) => (b.pinned - a.pinned) || (tex(b) - tex(a)) || (active(b) - active(a)));
    if (!projects.length) {
      sec.append(h('div', { class: 'dim pad' }, f ? 'No matching projects.' : 'No projects found under the roots. Use “+ Add folder”.'));
      return sec;
    }
    // Without a filter, show the pinned projects and the most recently active ones with a paper (or added by
    // hand); the rest, folders without LaTeX included, behind a button.
    const limit = Math.max(0, +this.app.settings.homeLimit || 0);
    const expanded = store.get('home.expanded', {});
    let shown = projects, more = null;
    if (!f) {
      const keep = new Set(projects.filter((p) => p.pinned).map((p) => p.path));
      const room = limit ? Math.max(0, limit - keep.size) : Infinity;
      [...projects].filter((p) => !p.pinned && (tex(p) || p.added)).sort((a, b) => active(b) - active(a))
        .slice(0, room).forEach((p) => keep.add(p.path));
      if (!expanded[m.name]) shown = projects.filter((p) => keep.has(p.path));
      const hidden = projects.filter((p) => !keep.has(p.path));
      const rest = hidden.length, plain = hidden.filter((p) => !tex(p)).length;
      if (rest > 0) {
        const toggle = () => {
          const e = store.get('home.expanded', {});
          if (e[m.name]) delete e[m.name]; else e[m.name] = true;
          store.set('home.expanded', e);
          this.render();
        };
        const button = () => h('button', { class: 'btn small home-more', onclick: toggle,
          title: expanded[m.name] ? '' : hidden.map((p) => p.name).join(', ') },
          expanded[m.name] ? 'Show fewer ▴' : `Show ${rest} more${plain ? ` (${plain} without LaTeX)` : ''} ▾`);
        more = button();
        headMore.append(button());   // also in the header, so a long list can be folded without scrolling
      }
    }
    const grid = h('div', { class: 'cards' });
    for (const p of shown) grid.append(this.renderCard(m, p, d));
    sec.append(shown.length ? grid : h('div', { class: 'dim' }, 'No LaTeX projects here.'));
    if (more) sec.append(h('div', { class: 'home-more-row' }, more));
    return sec;
  }

  applySettings() { this.render(); }

  renderCard(m, p, d) {
    const home = d.info && d.info.home;
    const panes = (d.tmux || []).filter((t) => t.path === p.path || t.path.startsWith(p.path + '/'));
    const sessions = [...new Map(panes.map((t) => [t.session, t])).values()];
    const papers = p.papers.filter((x) => !x.minor);
    const open = (paper) => { location.hash = projectHash(m.name, p.path, paper); };
    const card = h('div', { class: 'card' + (p.pinned ? ' pinned' : ''), tabindex: '0',
      onclick: (e) => { if (!e.target.closest('button, a')) open(papers[0] && papers[0].rel); },
      onkeydown: (e) => { if (e.key === 'Enter') open(papers[0] && papers[0].rel); },
      oncontextmenu: (e) => { e.preventDefault(); this.cardMenu(e, m, p); } },
      h('div', { class: 'card-top' },
        h('span', { class: 'card-name' }, p.name),
        h('button', { class: 'star' + (p.pinned ? ' on' : ''), title: p.pinned ? 'Unpin' : 'Pin to top',
          onclick: () => this.pin(m.name, p) }, p.pinned ? '★' : '☆')),
      h('div', { class: 'card-path dim', title: p.path }, tildify(p.path, home)),
      h('div', { class: 'card-meta' },
        p.git ? h('span', { class: 'git' + (p.git.dirty ? ' dirty' : '') }, `⎇ ${p.git.branch}`,
          p.git.dirty ? ` ●${p.git.dirty}` : '', p.git.ahead ? ` ↑${p.git.ahead}` : '', p.git.behind ? ` ↓${p.git.behind}` : '') : null,
        h('span', { class: 'dim' }, relTime(p.modified))),
      papers.length ? h('div', { class: 'card-papers' }, papers.slice(0, 4).map((x) =>
        h('a', { class: 'paper-chip', href: projectHash(m.name, p.path, x.rel), title: `${x.rel} (${x.class})` }, x.rel)),
        papers.length > 4 ? h('span', { class: 'dim' }, `+${papers.length - 4}`) : null)
        : h('div', { class: 'card-papers dim' }, 'no LaTeX documents'),
      sessions.length ? h('div', { class: 'card-tmux' }, sessions.map((t) =>
        h('button', { class: 'tmux-chip' + (t.attached ? ' attached' : ''),
          title: `tmux session “${t.session}” running ${t.command} in ${t.path}\nClick to copy an attach command`,
          onclick: () => copyText(this.attachCmd(m, d, t.session)) }, '▣ ', t.session, h('span', { class: 'dim' }, ` ${t.command}`)))) : null);
    return card;
  }

  attachCmd(m, d, session) {
    const host = m.self ? (d.info && d.info.hostname) : (m.ssh || m.name);
    return `ssh -t ${host} tmux attach -t ${JSON.stringify(session)}`;
  }

  cardMenu(e, m, p) {
    contextMenu(e.clientX, e.clientY, [
      { label: p.pinned ? 'Unpin' : 'Pin to top', run: () => this.pin(m.name, p) },
      { label: 'Copy path', run: () => copyText(p.path) },
      '-',
      { label: 'Hide from dashboard', danger: true, run: async () => {
        if (!(await confirmBox('Hide project?', `${p.path} will no longer be listed. Add it back with “+ Add folder”.`, 'Hide'))) return;
        await new Api(m.name).post('/projects/hide', { path: p.path });
        this.load(true);
      } },
    ]);
  }

  async pin(machine, p) {
    try {
      await new Api(machine).post('/projects/pin', { path: p.path, on: !p.pinned });
      p.pinned = !p.pinned;
      this.render();
    } catch (e) { toast(e.message, 'error'); }
  }

  async addProject(machine) {
    const d = this.data[machine] || {};
    const base = d.info ? (d.info.roots[0] + '/') : '~/';
    const path = await askText(`Add a project folder on ${machine}`, base, { ok: 'Add' });
    if (!path) return;
    try {
      await new Api(machine).post('/projects/add', { path });
      toast(`Added ${path}`);
      this.load(true);
    } catch (e) { toast(e.message, 'error'); }
  }

  async reconnect(name) {
    const d = this.data[name] || (this.data[name] = {});
    d.error = null; d.loading = true; this.render();
    try { await hub.connect(name); } catch (e) { /* shown by load */ }
    this.load(false);
  }

  async deploy(name) {
    const t = toast(`Installing texfleet on ${name}…`, 'info', 60000);
    try {
      await hub.deploy(name);
      t.remove();
      toast(`texfleet installed on ${name}`, 'ok');
      this.data[name] = {};
      this.load(false);
    } catch (e) { t.remove(); toast(`Install failed: ${e.message}`, 'error', 8000); }
  }
}
