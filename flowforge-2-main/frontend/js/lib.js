// Tiny DOM helper + API client + UI utilities. Everything is built with createElement/textContent, so
// user data can never be interpreted as HTML (no XSS by construction).
const SVG_NS = 'http://www.w3.org/2000/svg';

function make(el, attrs, kids) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'class') el.setAttribute('class', v);
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'selected') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  const add = (c) => {
    if (c == null || c === false) return;
    if (Array.isArray(c)) c.forEach(add);
    else el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  };
  add(kids);
  return el;
}
export const h = (tag, attrs, ...kids) => make(document.createElement(tag), attrs, kids);
export const s = (tag, attrs, ...kids) => make(document.createElementNS(SVG_NS, tag), attrs, kids);
export const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };

// ---------- API
export const auth = {
  get token() { return localStorage.getItem('ff_token'); },
  set token(v) { v ? localStorage.setItem('ff_token', v) : localStorage.removeItem('ff_token'); },
};
export async function api(method, path, body) {
  const res = await fetch('/api' + path, {
    method,
    headers: { 'Content-Type': 'application/json', ...(auth.token ? { Authorization: 'Bearer ' + auth.token } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.status === 401 && !path.startsWith('/auth/')) {
    auth.token = null;
    location.hash = '#/login';
    location.reload();
  }
  if (!res.ok) throw new Error((data && data.error) || res.statusText || 'Request failed');
  return data;
}

// ---------- toasts / modal
export function toast(msg, kind = 'info', ms = 3500) {
  const t = h('div', { class: 'toast ' + kind }, msg);
  document.getElementById('toasts').append(t);
  setTimeout(() => t.remove(), ms);
}

export function modal({ title, body, buttons = [], wide = false }) {
  const close = () => { back.remove(); document.removeEventListener('keydown', onKey); };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  const back = h('div', { class: 'modal-back', onmousedown: (e) => { if (e.target === back) close(); } },
    h('div', { class: 'modal' + (wide ? ' wide' : '') },
      h('div', { class: 'modal-head' }, h('b', {}, title), h('button', { class: 'icon-btn', onclick: close, title: 'Close' }, '✕')),
      h('div', { class: 'modal-body' }, body),
      buttons.length ? h('div', { class: 'modal-foot' }, buttons.map((b) =>
        h('button', { class: 'btn ' + (b.kind || ''), onclick: () => b.onClick(close) }, b.label))) : null));
  document.body.append(back);
  document.addEventListener('keydown', onKey);
  return close;
}

export const confirmBox = (msg, okLabel = 'Delete') => new Promise((resolve) => {
  let done = false;
  const finish = (v, close) => { if (!done) { done = true; resolve(v); close && close(); } };
  const close = modal({
    title: 'Are you sure?', body: h('p', {}, msg),
    buttons: [{ label: 'Cancel', onClick: (c) => finish(false, c) }, { label: okLabel, kind: 'danger', onClick: (c) => finish(true, c) }],
  });
  const obs = new MutationObserver(() => { if (!document.querySelector('.modal-back')) { finish(false); obs.disconnect(); } });
  obs.observe(document.body, { childList: true });
});

// ---------- formatting
export const fmtTime = (t) => t ? new Date(t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'medium' }) : '—';
export function ago(t) {
  if (!t) return 'never';
  const d = Date.now() / 1000 - t;
  if (d < 60) return 'just now';
  if (d < 3600) return Math.floor(d / 60) + ' min ago';
  if (d < 86400) return Math.floor(d / 3600) + ' h ago';
  return Math.floor(d / 86400) + ' d ago';
}
export const dur = (a, b) => (a && b) ? ((b - a) < 1 ? Math.round((b - a) * 1000) + ' ms' : (b - a).toFixed(1) + ' s') : '—';
export const statusBadge = (st) => h('span', { class: 'badge ' + st }, st);

export async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast('Copied', 'ok', 1200); }
  catch {
    const ta = h('textarea', { value: text, style: { position: 'fixed', opacity: 0 } });
    document.body.append(ta); ta.select(); document.execCommand('copy'); ta.remove(); toast('Copied', 'ok', 1200);
  }
}

export function download(filename, text, type = 'application/json') {
  const a = h('a', { href: URL.createObjectURL(new Blob([text], { type })), download: filename });
  document.body.append(a); a.click(); a.remove();
}

export const state = { meta: null, user: null };
export const deepCopy = (v) => JSON.parse(JSON.stringify(v));

// Collapsible JSON viewer. onPick(pathArray) is called when a value is clicked.
export function jsonTree(value, onPick, path = []) {
  const label = (k) => h('span', { class: 'jk' }, String(k));
  if (value !== null && typeof value === 'object') {
    const keys = Array.isArray(value) ? value.map((_, i) => i) : Object.keys(value);
    if (!keys.length) return h('span', { class: 'jv' }, Array.isArray(value) ? '[]' : '{}');
    return h('details', { open: path.length < 2 },
      h('summary', {}, path.length ? label(path[path.length - 1]) : null, h('span', { class: 'jmeta' }, Array.isArray(value) ? ` [${keys.length}]` : ` {${keys.length}}`)),
      h('div', { class: 'jchild' }, keys.map((k) => h('div', {}, jsonTree(value[k], onPick, [...path, k])))));
  }
  const txt = typeof value === 'string' ? JSON.stringify(value.length > 300 ? value.slice(0, 300) + '…' : value) : String(value);
  return h('span', { class: 'jleaf', title: 'Click to copy an expression for this value', onclick: () => onPick && onPick(path) },
    path.length ? [label(path[path.length - 1]), ': '] : null, h('span', { class: 'jv ' + typeof value }, txt));
}
