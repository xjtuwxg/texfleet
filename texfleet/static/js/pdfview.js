// PDF viewer on pdf.js: lazily rendered pages, flicker-free reloads, text selection,
// internal links, pinch/ctrl-wheel zoom and hooks for SyncTeX (double-click, highlight).

import * as pdfjsLib from '../vendor/pdfjs/pdf.min.mjs';
import { h, clear, fill } from './util.js';

pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/pdf.worker.min.mjs';

export class PDFView {
  constructor(container, { onInverseSearch, onStatus } = {}) {
    this.container = container;
    this.onInverseSearch = onInverseSearch;
    this.onStatus = onStatus || (() => {});
    this.doc = null;
    this.sizes = [];         // [{w, h}] at scale 1 (PDF points)
    this.pages = [];         // [{div, canvas, rendered: scale|null, rendering}]
    this.scale = 1;
    this.fit = 'width';      // 'width' | 'page' | null (manual)
    this.loadSeq = 0;
    this.scroller = h('div', { class: 'pdf-scroll' });
    this.pagesEl = h('div', { class: 'pdf-pages' });
    this.scroller.append(this.pagesEl);
    fill(container, this.scroller);
    this.observer = new IntersectionObserver((ents) => {
      for (const e of ents) {
        const n = +e.target.dataset.n;
        if (this.pages[n]) this.pages[n].visible = e.isIntersecting;
        if (e.isIntersecting) this.renderPage(n);
      }
    }, { root: this.scroller, rootMargin: '600px 0px' });
    this.scroller.addEventListener('scroll', () => this.onStatus(this.status()), { passive: true });
    this.scroller.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });
    this.scroller.addEventListener('dblclick', (e) => this.onDblClick(e));
    // Safari pinch gestures.
    this.scroller.addEventListener('gesturestart', (e) => { e.preventDefault(); this.gestureBase = this.scale; });
    this.scroller.addEventListener('gesturechange', (e) => { e.preventDefault(); this.zoomTo(this.gestureBase * e.scale, e.clientX, e.clientY); });
    new ResizeObserver(() => { if (this.fit && this.doc) this.applyFit(); }).observe(this.scroller);
  }

  status() {
    return { page: this.currentPage(), pages: this.sizes.length, scale: this.scale, fit: this.fit };
  }

  async load(source) {
    const seq = ++this.loadSeq;
    const anchor = this.doc ? this.anchor() : null;
    let doc;
    try {
      const data = source instanceof ArrayBuffer ? source : await (await fetch(source, { credentials: 'same-origin' })).arrayBuffer();
      doc = await pdfjsLib.getDocument({ data, isEvalSupported: false }).promise;
    } catch (e) {
      if (seq === this.loadSeq) this.showMessage(`Could not load PDF: ${e.message || e}`);
      return false;
    }
    if (seq !== this.loadSeq) { doc.destroy(); return false; }
    const sizes = [];
    for (let i = 1; i <= doc.numPages; i++) {
      const p = await doc.getPage(i);
      const vp = p.getViewport({ scale: 1 });
      sizes.push({ w: vp.width, h: vp.height });
    }
    if (seq !== this.loadSeq) { doc.destroy(); return false; }
    const old = this.doc;
    this.doc = doc;
    this.sizes = sizes;
    this.layout(true);
    if (this.fit) this.applyFit(false);
    if (anchor) this.restore(anchor);
    // Render what is visible now so old canvases are swapped without a blank frame.
    this.pages.forEach((p, n) => { if (this.isNearView(n)) this.renderPage(n); });
    if (old) setTimeout(() => old.destroy(), 2000);
    this.onStatus(this.status());
    return true;
  }

  showMessage(msg) {
    this.message && this.message.remove();
    this.message = h('div', { class: 'pdf-message' }, msg);
    this.container.append(this.message);
  }

  clearMessage() { this.message && this.message.remove(); this.message = null; }

  layout(keepCanvases) {
    // Reuse page divs (and their old canvases) when reloading; add or drop as page count changes.
    const n = this.sizes.length;
    while (this.pages.length > n) {
      const p = this.pages.pop();
      this.observer.unobserve(p.div);
      p.div.remove();
    }
    for (let i = 0; i < n; i++) {
      let p = this.pages[i];
      if (!p) {
        const div = h('div', { class: 'pdf-page', dataset: { n: String(i) } });
        p = this.pages[i] = { div, canvas: null, rendered: null, gen: 0 };
        this.pagesEl.append(div);
        this.observer.observe(div);
      }
      p.rendered = null;    // stale: will re-render
      p.gen++;
      if (!keepCanvases && p.canvas) { p.canvas.remove(); p.canvas = null; }
    }
    this.sizePages();
    this.clearMessage();
  }

  sizePages() {
    this.sizes.forEach((s, i) => {
      const d = this.pages[i].div;
      d.style.width = `${Math.floor(s.w * this.scale)}px`;
      d.style.height = `${Math.floor(s.h * this.scale)}px`;
      d.style.setProperty('--scale-factor', this.scale);
    });
  }

  applyFit(keep = true) {
    if (!this.sizes.length) return;
    const maxW = Math.max(...this.sizes.map((s) => s.w));
    const avail = this.scroller.clientWidth - 24;
    let s = avail / maxW;
    if (this.fit === 'page') {
      const maxH = Math.max(...this.sizes.map((x) => x.h));
      s = Math.min(s, (this.scroller.clientHeight - 16) / maxH);
    }
    s = Math.max(0.25, Math.min(5, s));
    if (Math.abs(s - this.scale) > 0.002) this.setScale(s, keep, true);
  }

  setScale(s, keep = true, fromFit = false, cx, cy) {
    s = Math.max(0.25, Math.min(6, s));
    if (!fromFit) this.fit = null;
    const a = keep ? this.anchor(cx, cy) : null;
    this.scale = s;
    this.sizePages();
    this.pages.forEach((p) => { p.rendered = null; p.gen++; });
    if (a) this.restore(a);
    clearTimeout(this.rerenderTimer);
    this.rerenderTimer = setTimeout(() => this.pages.forEach((p, n) => { if (this.isNearView(n)) this.renderPage(n); }), 120);
    this.onStatus(this.status());
  }

  zoomTo(s, clientX, clientY) {
    const r = this.scroller.getBoundingClientRect();
    this.setScale(s, true, false, clientX != null ? clientX - r.left : undefined, clientY != null ? clientY - r.top : undefined);
  }

  zoomBy(f) { this.setScale(this.scale * f); }
  setFit(mode) { this.fit = mode; this.applyFit(); this.onStatus(this.status()); }

  onWheel(e) {
    if (!e.ctrlKey && !e.metaKey) return;   // trackpad pinch arrives as ctrl+wheel
    e.preventDefault();
    const f = Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0025));
    this.zoomTo(this.scale * f, e.clientX, e.clientY);
  }

  // Position memory: which page, and where in it, sits at a point of the viewport.
  anchor(vx, vy) {
    const sc = this.scroller;
    if (vx == null) { vx = sc.clientWidth / 2; vy = 0; }
    const y = sc.scrollTop + vy, x = sc.scrollLeft + vx;
    for (let i = 0; i < this.pages.length; i++) {
      const d = this.pages[i].div;
      if (d.offsetTop + d.offsetHeight >= y) {
        return { page: i, fy: (y - d.offsetTop) / this.scale, fx: (x - d.offsetLeft) / this.scale, vx, vy };
      }
    }
    return { page: 0, fy: 0, fx: 0, vx, vy };
  }

  restore(a) {
    const p = this.pages[Math.min(a.page, this.pages.length - 1)];
    if (!p) return;
    this.scroller.scrollTop = p.div.offsetTop + a.fy * this.scale - a.vy;
    this.scroller.scrollLeft = p.div.offsetLeft + a.fx * this.scale - a.vx;
  }

  isNearView(n) {
    const d = this.pages[n].div, sc = this.scroller;
    return d.offsetTop + d.offsetHeight > sc.scrollTop - 600 && d.offsetTop < sc.scrollTop + sc.clientHeight + 600;
  }

  currentPage() {
    const mid = this.scroller.scrollTop + this.scroller.clientHeight / 3;
    for (let i = 0; i < this.pages.length; i++) {
      const d = this.pages[i].div;
      if (d.offsetTop + d.offsetHeight > mid) return i + 1;
    }
    return this.pages.length;
  }

  async renderPage(n) {
    const p = this.pages[n];
    if (!p || !this.doc || p.rendered === this.scale || p.rendering === p.gen) return;
    const gen = p.gen, doc = this.doc, scale = this.scale;
    p.rendering = gen;
    try {
      const page = await doc.getPage(n + 1);
      const vp = page.getViewport({ scale });
      const dpr = window.devicePixelRatio || 1;
      const canvas = h('canvas', { class: 'pdf-canvas' });
      canvas.width = Math.floor(vp.width * dpr);
      canvas.height = Math.floor(vp.height * dpr);
      await page.render({ canvasContext: canvas.getContext('2d'), viewport: vp,
        transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null }).promise;
      if (p.gen !== gen || doc !== this.doc) return;
      // Swap in the new canvas, text layer and links in one go.
      const text = h('div', { class: 'textLayer' });
      const links = h('div', { class: 'pdf-links' });
      const tl = new pdfjsLib.TextLayer({ textContentSource: page.streamTextContent(), container: text, viewport: vp });
      await tl.render().catch(() => {});
      if (p.gen !== gen || doc !== this.doc) return;
      await this.addLinks(page, vp, links).catch(() => {});
      if (p.gen !== gen || doc !== this.doc) return;
      p.div.querySelectorAll('.pdf-canvas, .textLayer, .pdf-links').forEach((el) => el.remove());
      p.div.prepend(canvas, text, links);
      p.canvas = canvas;
      p.rendered = scale;
    } catch (e) {
      if (e && e.name !== 'RenderingCancelledException') console.warn('render page', n + 1, e);
    } finally {
      if (p.rendering === gen) p.rendering = null;
    }
  }

  async addLinks(page, vp, host) {
    const annots = await page.getAnnotations({ intent: 'display' });
    for (const a of annots) {
      if (a.subtype !== 'Link') continue;
      const [x1, y1, x2, y2] = vp.convertToViewportRectangle(a.rect);
      const el = h('a', { class: 'pdf-link', style: {
        left: `${Math.min(x1, x2)}px`, top: `${Math.min(y1, y2)}px`,
        width: `${Math.abs(x2 - x1)}px`, height: `${Math.abs(y2 - y1)}px` } });
      if (a.url) {
        el.href = a.url; el.target = '_blank'; el.rel = 'noopener noreferrer'; el.title = a.url;
      } else if (a.dest) {
        el.href = '#';
        el.addEventListener('click', (e) => { e.preventDefault(); this.goToDest(a.dest); });
      } else continue;
      host.append(el);
    }
  }

  async goToDest(dest) {
    try {
      const explicit = typeof dest === 'string' ? await this.doc.getDestination(dest) : dest;
      if (!explicit) return;
      const idx = await this.doc.getPageIndex(explicit[0]);
      let top = null;
      if (explicit[1] && explicit[1].name === 'XYZ') top = explicit[3];
      else if (explicit[1] && (explicit[1].name === 'FitH' || explicit[1].name === 'FitBH')) top = explicit[2];
      const ph = this.sizes[idx].h;
      const y = top == null ? 0 : (ph - top);
      this.scrollToPoint(idx + 1, y, 40);
    } catch (e) { console.warn('dest', e); }
  }

  scrollToPoint(page, y, margin = 80) {
    const p = this.pages[page - 1];
    if (!p) return;
    this.scroller.scrollTop = p.div.offsetTop + y * this.scale - margin;
  }

  // SyncTeX forward search result: boxes {page, h, v, W, H} in PDF points, origin top-left.
  highlight(boxes) {
    this.pagesEl.querySelectorAll('.pdf-hl').forEach((e) => e.remove());
    if (!boxes || !boxes.length) return;
    const first = boxes[0];
    const onPage = boxes.filter((b) => b.page === first.page);
    const p = this.pages[first.page - 1];
    if (!p) return;
    let top = Infinity;
    for (const b of onPage) {
      const w = b.W > 1 ? b.W : 40, hh = b.H > 1 ? b.H : 10;
      const x = b.W > 1 ? b.h : b.x - 4, yTop = (b.W > 1 ? b.v : b.y) - hh;
      top = Math.min(top, yTop);
      const el = h('div', { class: 'pdf-hl', style: {
        left: `${(x - 2) * this.scale}px`, top: `${(yTop - 2) * this.scale}px`,
        width: `${(w + 4) * this.scale}px`, height: `${(hh + 4) * this.scale}px` } });
      p.div.append(el);
      setTimeout(() => el.classList.add('fade'), 1600);
      setTimeout(() => el.remove(), 3200);
    }
    const sc = this.scroller;
    const absTop = p.div.offsetTop + top * this.scale;
    if (absTop < sc.scrollTop + 40 || absTop > sc.scrollTop + sc.clientHeight - 80) {
      sc.scrollTop = absTop - sc.clientHeight / 3;
    }
  }

  onDblClick(e) {
    const pageEl = e.target.closest('.pdf-page');
    if (!pageEl || !this.onInverseSearch) return;
    const r = pageEl.getBoundingClientRect();
    const x = (e.clientX - r.left) / this.scale, y = (e.clientY - r.top) / this.scale;
    window.getSelection && window.getSelection().removeAllRanges();
    this.onInverseSearch(+pageEl.dataset.n + 1, x, y);
  }

  destroy() {
    this.observer.disconnect();
    this.loadSeq++;
    if (this.doc) this.doc.destroy();
    this.doc = null;
  }
}
