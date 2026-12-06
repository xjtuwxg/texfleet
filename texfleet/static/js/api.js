// HTTP client. Each machine's API lives under /m/<name>/api; the hub API under /hub.

export class ApiError extends Error {
  constructor(status, message, data) { super(message); this.status = status; this.data = data; }
}

let onUnauthorized = null;
export function setUnauthorizedHandler(fn) { onUnauthorized = fn; }

async function request(method, url, body, opts = {}) {
  const init = { method, headers: { 'X-Texfleet': '1' }, credentials: 'same-origin' };
  if (body !== undefined) {
    if (body instanceof Blob || body instanceof ArrayBuffer) init.body = body;
    else { init.body = JSON.stringify(body); init.headers['Content-Type'] = 'application/json'; }
  }
  if (opts.signal) init.signal = opts.signal;
  const r = await fetch(url, init);
  const ct = r.headers.get('Content-Type') || '';
  const data = ct.includes('application/json') ? await r.json() : await r.text();
  if (r.status === 401 && url !== '/auth') {
    onUnauthorized && onUnauthorized();
    throw new ApiError(401, 'unauthorized');
  }
  if (!r.ok) throw new ApiError(r.status, (data && data.error) || `HTTP ${r.status}`, data);
  return data;
}

function qs(params) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) if (v != null) p.set(k, v);
  const s = p.toString();
  return s ? `?${s}` : '';
}

export class Api {
  constructor(machine) {
    this.machine = machine;
    this.base = `/m/${encodeURIComponent(machine)}/api`;
  }
  get(path, params, opts) { return request('GET', this.base + path + qs(params), undefined, opts); }
  post(path, body, params) { return request('POST', this.base + path + qs(params), body); }
  rawUrl(path, extra) { return `${this.base}/raw${qs({ path, ...(extra || {}) })}`; }
}

export const hub = {
  machines: () => request('GET', '/hub/machines'),
  connect: (name) => request('POST', `/hub/connect/${encodeURIComponent(name)}`, {}),
  deploy: (name) => request('POST', `/hub/deploy/${encodeURIComponent(name)}`, {}),
  auth: (token) => request('POST', '/auth', { token }),
};
