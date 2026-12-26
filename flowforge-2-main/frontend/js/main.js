import { h, clear, api, auth, state, toast, confirmBox } from './lib.js';
import { renderLogin, renderDashboard, renderWorkflows, renderTemplates, renderExecutions, renderExecutionDetail, renderCredentials } from './pages.js';
import { renderEditor } from './editor.js';

const app = document.getElementById('app');
const NAV = [['#/dashboard', '📊', 'Dashboard'], ['#/workflows', '🧩', 'Workflows'], ['#/templates', '📚', 'Templates'], ['#/executions', '🕘', 'Executions'], ['#/credentials', '🔑', 'Credentials']];
const ROUTES = [
  [/^#\/dashboard$/, renderDashboard], [/^#\/workflows$/, renderWorkflows], [/^#\/templates$/, renderTemplates],
  [/^#\/executions$/, renderExecutions], [/^#\/executions\/(\w+)$/, renderExecutionDetail], [/^#\/credentials$/, renderCredentials],
  [/^#\/editor\/(\w+)$/, renderEditor, true],
];
let content, shell, cleanup = null, ctl = {}, currentHash = '', suppress = false, rendering = 0;

function setTheme(t) { t ? document.documentElement.dataset.theme = t : delete document.documentElement.dataset.theme; t ? localStorage.setItem('ff_theme', t) : localStorage.removeItem('ff_theme'); }
setTheme(localStorage.getItem('ff_theme'));

function buildShell() {
  content = h('main', { class: 'content' });
  const nav = h('nav', {}, NAV.map(([href, icon, label]) => h('a', { href, 'data-href': href }, h('span', {}, icon), label)));
  const dark = () => (document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')) === 'dark';
  shell = h('div', { class: 'shell' }, h('aside', { class: 'sidebar' }, h('div', { class: 'logo' }, h('span', { class: 'logo-mark' }, 'F'), 'FlowForge'), nav, h('div', { class: 'spacer' }),
    h('button', { class: 'nav-btn', onclick: () => setTheme(dark() ? 'light' : 'dark') }, '🌓 Theme'),
    h('div', { class: 'user' }, h('small', { class: 'muted' }, state.user.email), h('button', { class: 'nav-btn', onclick: () => { auth.token = null; location.hash = '#/login'; location.reload(); } }, '↩ Sign out'))), content);
  clear(app).append(shell);
}

async function route() {
  const rawHash = location.hash || '#/dashboard';
  const [hash, qs] = rawHash.split('?');
  if (qs) {  // e.g. #/credentials?oauth=ok after Google redirects back
    const q = new URLSearchParams(qs);
    if (q.get('oauth') === 'ok') toast('Connected ✓ You can now use the credential in your nodes.', 'ok', 5000);
    if (q.get('oauth') === 'error') toast('Connection failed: ' + (q.get('msg') || 'unknown error'), 'bad', 9000);
    history.replaceState(null, '', location.pathname + hash);
  }
  if (suppress) { suppress = false; return; }
  if (ctl.isDirty && ctl.isDirty() && !confirm('You have unsaved changes in this workflow. Leave without saving?')) { suppress = true; location.hash = currentHash; return; }
  currentHash = hash;
  const token = ++rendering;
  if (cleanup) { try { cleanup(); } catch { /* ignore */ } cleanup = null; }
  ctl = {};
  const found = ROUTES.map(([rx, fn, full]) => [rx.exec(hash), fn, full]).find(([m]) => m);
  if (!found) { location.hash = '#/dashboard'; return; }
  const [m, fn, full] = found;
  shell.classList.toggle('editor-mode', !!full);
  shell.querySelectorAll('nav a').forEach((a) => a.classList.toggle('on', hash.startsWith(a.dataset.href)));
  clear(content);
  try {
    const holder = h('div', { class: full ? 'full' : '' }); content.append(holder);
    const result = await fn(holder, m[1], ctl);
    if (token !== rendering) { if (typeof result === 'function') result(); return; }
    cleanup = typeof result === 'function' ? result : null;
  } catch (e) { clear(content).append(h('div', { class: 'page' }, h('div', { class: 'errbox' }, 'Could not load this page: ' + e.message))); }
}

async function boot() {
  if (!auth.token) { renderLogin(app, async () => { await start(); }); return; }
  try { state.user = (await api('GET', '/auth/me')).user; } catch { auth.token = null; renderLogin(app, async () => { await start(); }); return; }
  await start(true);
}
async function start(already) {
  if (!already) state.user = (await api('GET', '/auth/me')).user;
  state.meta = await api('GET', '/meta');
  buildShell();
  window.addEventListener('hashchange', route);
  if (!location.hash || location.hash === '#/login') location.hash = '#/dashboard'; else route();
}
boot();
