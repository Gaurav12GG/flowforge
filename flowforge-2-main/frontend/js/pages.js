import { h, s, clear, api, toast, state, auth, confirmBox, fmtTime, ago, dur, statusBadge, jsonTree, copy, download, modal } from './lib.js';
import { openCredentialModal } from './cred.js';

const page = (title, actions, ...kids) => h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('h1', {}, title), h('div', { class: 'spacer' }), actions), ...kids);
const empty = (icon, title, text, action) => h('div', { class: 'empty' }, h('div', { class: 'big' }, icon), h('b', {}, title), h('p', {}, text), action);

// ------------------------------------------------------------------ login
export function renderLogin(root, onAuthed) {
  let mode = 'login';
  const email = h('input', { class: 'inp', type: 'email', placeholder: 'you@example.com', autocomplete: 'username' });
  const pass = h('input', { class: 'inp', type: 'password', placeholder: 'Password (8+ characters)', autocomplete: 'current-password' });
  const err = h('div', { class: 'errbox', style: { display: 'none' } });
  const title = h('h2', {}, 'Sign in'), btn = h('button', { class: 'btn primary wide', type: 'submit' }, 'Sign in');
  const sw = h('a', { href: '#', onclick: (e) => { e.preventDefault(); mode = mode === 'login' ? 'register' : 'login'; paint(); } });
  const paint = () => {
    title.textContent = mode === 'login' ? 'Sign in' : 'Create your account';
    btn.textContent = mode === 'login' ? 'Sign in' : 'Create account';
    sw.textContent = mode === 'login' ? 'New here? Create an account' : 'Already have an account? Sign in';
    pass.autocomplete = mode === 'login' ? 'current-password' : 'new-password';
    err.style.display = 'none';
  };
  const submit = async (e) => {
    e.preventDefault(); btn.disabled = true;
    try {
      const r = await api('POST', '/auth/' + mode, { email: email.value, password: pass.value });
      auth.token = r.token; onAuthed(r.user);
    } catch (x) { err.textContent = x.message; err.style.display = 'block'; }
    btn.disabled = false;
  };
  clear(root).append(h('div', { class: 'login-wrap' }, h('form', { class: 'login-card', onsubmit: submit },
    h('div', { class: 'logo big-logo' }, h('span', { class: 'logo-mark' }, 'F'), 'FlowForge'),
    h('p', { class: 'muted' }, 'Automate anything. Self-hosted.'), title, h('label', { class: 'field' }, h('span', { class: 'lbl' }, 'Email'), email),
    h('label', { class: 'field' }, h('span', { class: 'lbl' }, 'Password'), pass), err, btn, h('p', { class: 'center' }, sw))));
  paint();
}

// ------------------------------------------------------------------ dashboard
export async function renderDashboard(root) {
  const [st, wfs] = await Promise.all([api('GET', '/stats?days=7'), api('GET', '/workflows')]);
  const done = st.total.success + st.total.error, rate = done ? Math.round((st.total.success / done) * 100) : null;
  const card = (label, value, sub) => h('div', { class: 'stat' }, h('small', {}, label), h('b', {}, value), h('span', { class: 'muted' }, sub || ''));
  const W = 560, H = 160, max = Math.max(1, ...st.series.map((d) => d.success + d.error)), bw = W / st.series.length;
  const chart = s('svg', { viewBox: `0 0 ${W} ${H + 24}`, class: 'chart' }, st.series.map((d, i) => {
    const hs = (d.success / max) * H, he = (d.error / max) * H, x = i * bw + bw * 0.2, w = bw * 0.6;
    return s('g', {}, s('title', {}, `${d.day}: ${d.success} ok, ${d.error} failed`), s('rect', { x, y: H - hs, width: w, height: hs, class: 'bar-ok', rx: 3 }), s('rect', { x, y: H - hs - he, width: w, height: he, class: 'bar-err', rx: 3 }),
      s('text', { x: x + w / 2, y: H + 16, 'text-anchor': 'middle', class: 'axis' }, d.day.slice(5)));
  }));
  const steps = [['Add a credential', '#/credentials', 'Connect Telegram, email, an AI provider…'], ['Start from a template', '#/templates', 'Six ready-made workflows'], ['Build your own', '#/workflows', 'Drag nodes onto the canvas']];
  clear(root).append(page('Dashboard', h('a', { class: 'btn primary', href: '#/workflows' }, '＋ New workflow'),
    h('div', { class: 'stats' }, card('Workflows', `${st.workflows}`, `${st.active} active`), card('Runs (7 days)', `${done + st.total.running}`, `${st.total.error} failed`), card('Success rate', rate == null ? '—' : rate + '%', 'finished runs'), card('Avg duration', st.avgSeconds + ' s', 'per run')),
    h('div', { class: 'grid2' },
      h('div', { class: 'panel' }, h('h3', {}, 'Executions per day'), chart, h('div', { class: 'legend' }, h('span', { class: 'dot ok' }), ' Success ', h('span', { class: 'dot err' }), ' Failed')),
      h('div', { class: 'panel' }, h('h3', {}, 'Recent failures'), st.recentFailures.length ? st.recentFailures.map((f) => h('a', { class: 'row-link', href: '#/executions/' + f.id }, h('b', {}, f.workflowName), h('span', { class: 'bad-text' }, (f.error || '').slice(0, 90)), h('small', { class: 'muted' }, ago(f.started)))) : h('p', { class: 'muted' }, 'Nothing failed recently 🎉'))),
    wfs.workflows.length ? null : h('div', { class: 'panel' }, h('h3', {}, 'Get started'), h('div', { class: 'steps' }, steps.map(([t, href, d], i) => h('a', { class: 'step', href }, h('span', { class: 'num' }, i + 1), h('div', {}, h('b', {}, t), h('small', {}, d))))))));
}

// ------------------------------------------------------------------ workflows
export async function renderWorkflows(root) {
  const draw = async () => {
    const { workflows } = await api('GET', '/workflows');
    const file = h('input', { type: 'file', accept: '.json', style: { display: 'none' }, onchange: async (e) => {
      try {
        const d = JSON.parse(await e.target.files[0].text());
        if (!Array.isArray(d.nodes)) throw new Error('Not a FlowForge workflow file');
        const w = await api('POST', '/workflows', { name: d.name || 'Imported workflow', nodes: d.nodes, edges: d.edges || [] });
        location.hash = '#/editor/' + w.id;
      } catch (x) { toast('Import failed: ' + x.message, 'bad', 6000); }
    } });
    const create = async () => {
      const w = await api('POST', '/workflows', { name: 'My workflow', nodes: [{ id: 'n1', type: 'manual', name: 'Manual Trigger', position: { x: 80, y: 120 }, params: { sample: '{}' } }], edges: [] });
      location.hash = '#/editor/' + w.id;
    };
    const list = workflows.length ? h('div', { class: 'table' }, h('div', { class: 'tr th' }, h('span', {}, 'Name'), h('span', {}, 'Triggers'), h('span', {}, 'Last run'), h('span', {}, 'Updated'), h('span', {}, 'Active'), h('span', {})),
      workflows.map((w) => h('div', { class: 'tr' },
        h('a', { href: '#/editor/' + w.id, class: 'wf-name' }, w.name, h('small', { class: 'muted' }, ` ${w.nodeCount} nodes`)),
        h('span', {}, w.triggers.length ? w.triggers.map((t) => h('span', { class: 'chip' }, t)) : h('span', { class: 'muted' }, '—')),
        h('span', {}, w.lastStatus ? [statusBadge(w.lastStatus), ' ', h('small', { class: 'muted' }, ago(w.lastRun))] : h('span', { class: 'muted' }, 'never')),
        h('span', { class: 'muted' }, ago(w.updated)),
        h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: w.active, onchange: async (e) => { try { await api('POST', `/workflows/${w.id}/activate`, { active: e.target.checked }); toast(e.target.checked ? 'Activated' : 'Deactivated', 'ok', 1500); } catch (x) { e.target.checked = !e.target.checked; toast(x.message, 'bad', 7000); } } }), h('span', { class: 'slider' })),
        h('span', { class: 'actions' },
          h('button', { class: 'btn small', onclick: async () => { const c = await api('POST', `/workflows/${w.id}/duplicate`); toast('Duplicated', 'ok', 1500); location.hash = '#/editor/' + c.id; } }, 'Duplicate'),
          h('button', { class: 'btn small danger', onclick: async () => { if (await confirmBox(`Delete “${w.name}” and stop its triggers?`)) { await api('DELETE', '/workflows/' + w.id); draw(); } } }, 'Delete')))))
      : empty('🧩', 'No workflows yet', 'Create one from scratch or start from a template.', h('a', { class: 'btn primary', href: '#/templates' }, 'Browse templates'));
    clear(root).append(page('Workflows', [h('button', { class: 'btn', onclick: () => file.click() }, 'Import'), file, h('button', { class: 'btn primary', onclick: create }, '＋ New workflow')], list));
  };
  await draw();
}

// ------------------------------------------------------------------ templates
export async function renderTemplates(root) {
  const { templates } = await api('GET', '/templates');
  const use = async (t) => { const w = await api('POST', '/workflows', { name: t.name, nodes: t.nodes, edges: t.edges }); location.hash = '#/editor/' + w.id; };
  clear(root).append(page('Templates', null, h('div', { class: 'cards' }, templates.map((t) => h('div', { class: 'card' },
    h('div', { class: 'icons' }, [...new Set(t.nodes.map((n) => n.type))].slice(0, 6).map((ty) => { const d = state.meta.nodes.find((x) => x.type === ty); return h('span', { class: 'ico', title: d && d.label }, d ? d.icon : '❓'); })),
    h('b', {}, t.name), h('p', { class: 'muted' }, t.description),
    t.needs.length ? h('div', {}, h('small', { class: 'muted' }, 'Needs: '), t.needs.map((x) => h('span', { class: 'chip' }, x))) : h('small', { class: 'ok-text' }, '✓ No credentials needed'),
    h('button', { class: 'btn primary', onclick: () => use(t) }, 'Use template'))))));
}

// ------------------------------------------------------------------ executions
export async function renderExecutions(root, _p, ctl) {
  const f = { status: '', workflowId: '' };
  const { workflows } = await api('GET', '/workflows');
  const body = h('div', {});
  let timer;
  const draw = async () => {
    const q = new URLSearchParams(Object.entries(f).filter(([, v]) => v)).toString();
    const { executions } = await api('GET', '/executions?' + q);
    clear(body).append(executions.length ? h('div', { class: 'table ex' }, h('div', { class: 'tr th' }, h('span', {}, 'Status'), h('span', {}, 'Workflow'), h('span', {}, 'Mode'), h('span', {}, 'Started'), h('span', {}, 'Duration')),
      executions.map((e) => h('a', { class: 'tr', href: '#/executions/' + e.id }, statusBadge(e.status), h('span', { class: 'wf-name' }, e.workflowName, e.error ? h('small', { class: 'bad-text' }, ' ' + e.error.slice(0, 80)) : null), h('span', {}, h('span', { class: 'chip' }, e.mode), e.attempts > 0 ? h('span', { class: 'chip warn', title: 'A worker was lost and another one resumed it from its checkpoints' }, '↻ recovered') : null), h('span', { class: 'muted' }, fmtTime(e.started)), h('span', {}, dur(e.started, e.finished)))))
      : empty('📭', 'No executions', 'Run a workflow and it will show up here.'));
    clearTimeout(timer); if (executions.some((e) => ['running', 'queued'].includes(e.status))) timer = setTimeout(draw, 2000);
  };
  const sel = (key, opts) => h('select', { class: 'inp', onchange: (e) => { f[key] = e.target.value; draw(); } }, opts.map(([v, l]) => h('option', { value: v }, l)));
  clear(root).append(page('Executions', h('button', { class: 'btn danger', onclick: async () => { if (await confirmBox('Delete all finished executions?')) { await api('DELETE', '/executions'); draw(); } } }, 'Clear finished'),
    h('div', { class: 'filters' }, sel('status', [['', 'All statuses'], ['success', 'Success'], ['error', 'Failed'], ['running', 'Running'], ['queued', 'Queued'], ['waiting', 'Waiting'], ['canceled', 'Canceled']]), sel('workflowId', [['', 'All workflows'], ...workflows.map((w) => [w.id, w.name])])), body));
  await draw();
  return () => clearTimeout(timer);
}

// ---- node-level execution visualisation ------------------------------------------------------
const NW = 200, PG = 24;
const COLORS = { trigger: '#d9622b', core: '#51657a', ai: '#b5475f', app: '#2b8a7e' };
const nodeH = (d) => Math.max(64, 30 + Math.max(d.inputs, d.outputs.length) * PG);

function execGraph(ex, selected, onSelect) {
  const defs = Object.fromEntries(state.meta.nodes.map((d) => [d.type, d]));
  const ns = (ex.workflow.nodes || []).filter((n) => ex.data.runs[n.id]);          // only nodes that took part
  const all = ex.workflow.nodes || [];
  const def = (n) => defs[n.type] || { inputs: 1, outputs: ['Output'], icon: '❓', group: 'core', label: n.type };
  const view = ns.length ? ns : all;
  const x1 = Math.min(...view.map((n) => n.position.x)) - 30, y1 = Math.min(...view.map((n) => n.position.y)) - 30;
  const x2 = Math.max(...view.map((n) => n.position.x + NW)) + 30, y2 = Math.max(...view.map((n) => n.position.y + nodeH(def(n)))) + 30;
  const svg = s('svg', { class: 'exgraph', viewBox: `${x1} ${y1} ${x2 - x1} ${y2 - y1}`, preserveAspectRatio: 'xMidYMid meet' });
  const byId = Object.fromEntries(all.map((n) => [n.id, n]));
  const out = (n, i) => ({ x: n.position.x + NW, y: n.position.y + (nodeH(def(n)) * (i + 1)) / (def(n).outputs.length + 1) });
  const inn = (n, i) => ({ x: n.position.x, y: n.position.y + (nodeH(def(n)) * (i + 1)) / (def(n).inputs + 1) });
  for (const e of ex.workflow.edges || []) {
    const a = byId[e.source], b = byId[e.target], ra = ex.data.runs[e.source], rb = ex.data.runs[e.target];
    if (!a || !b || !ra || !rb) continue;
    const p = out(a, e.sourcePort || 0), q = inn(b, e.targetPort || 0), dx = Math.max(50, Math.abs(q.x - p.x) * 0.5);
    const cnt = (ra.outputCounts || [])[e.sourcePort || 0], live = cnt > 0 && ra.status === 'success';
    svg.append(s('path', { class: 'edge' + (live ? ' flow' : ''), d: `M${p.x},${p.y} C${p.x + dx},${p.y} ${q.x - dx},${q.y} ${q.x},${q.y}` }));
    if (cnt != null && ra.status !== 'skipped') svg.append(s('text', { class: 'edge-count', x: (p.x + q.x) / 2, y: (p.y + q.y) / 2 - 8, 'text-anchor': 'middle' }, `${cnt} item${cnt === 1 ? '' : 's'}`));
  }
  for (const n of view) {
    const d = def(n), H = nodeH(d), r = ex.data.runs[n.id] || { status: 'pending' };
    const g = s('g', { class: `node st-${r.status}${selected === n.id ? ' sel' : ''}`, transform: `translate(${n.position.x},${n.position.y})`, style: { cursor: 'pointer' }, onclick: () => onSelect(n.id) },
      s('rect', { class: 'n-body', width: NW, height: H, rx: 11 }), s('rect', { class: 'n-strip', width: 7, height: H - 16, x: 0, y: 8, rx: 3.5, fill: COLORS[d.group] }),
      s('text', { class: 'n-icon', x: 30, y: H / 2 + 8 }, d.icon), s('text', { class: 'n-name', x: 54, y: H / 2 - 3 }, (n.name || d.label).slice(0, 19)),
      s('text', { class: 'n-sub', x: 54, y: H / 2 + 14 }, r.ms != null ? `${r.ms} ms · ${r.inputCount} in` : r.status));
    for (let i = 0; i < d.inputs; i++) g.append(s('circle', { class: 'port in', r: 6, cx: 0, cy: (H * (i + 1)) / (d.inputs + 1) }));
    d.outputs.forEach((_, i) => g.append(s('circle', { class: 'port out', r: 6, cx: NW, cy: (H * (i + 1)) / (d.outputs.length + 1) })));
    const mark = { success: '✓', error: '✕', running: '…', waiting: '⏸', canceled: '■' }[r.status];
    if (mark) g.append(s('g', { class: 'badge-g ' + r.status, transform: `translate(${NW - 6},-6)` }, s('circle', { r: 10 }), s('text', { y: 4, 'text-anchor': 'middle' }, mark)));
    svg.append(g);
  }
  return svg;
}

function waterfall(ex, selected, onSelect) {
  const runs = (ex.data.order || []).map((id) => [id, ex.data.runs[id]]).filter(([, r]) => r && r.started);
  if (!runs.length) return null;
  const t0 = Math.min(...runs.map(([, r]) => r.started)), t1 = Math.max(...runs.map(([, r]) => r.started + (r.ms || 0) / 1000), t0 + 0.001);
  return h('div', { class: 'waterfall' }, runs.map(([id, r]) => {
    const left = ((r.started - t0) / (t1 - t0)) * 100, width = Math.max(0.8, (((r.ms || 0) / 1000) / (t1 - t0)) * 100);
    return h('div', { class: 'wf-row' + (selected === id ? ' sel' : ''), onclick: () => onSelect(id) },
      h('span', { class: 'wf-label' }, r.name), h('div', { class: 'wf-track' }, h('div', { class: 'wf-bar ' + r.status, style: { left: left + '%', width: width + '%' } })),
      h('span', { class: 'wf-ms' }, r.status === 'skipped' ? 'skipped' : r.ms != null ? r.ms + ' ms' : '…'));
  }));
}

function nodePanel(ex, id) {
  const r = id && ex.data.runs[id];
  if (!r) return h('p', { class: 'muted' }, 'Click a node to inspect its input and output.');
  return h('div', {}, h('div', { class: 'run-line' }, statusBadge(r.status), h('b', {}, ' ' + r.name), h('span', { class: 'muted' }, `  ${r.ms != null ? r.ms + ' ms' : ''} · ${r.inputCount} in → ${(r.outputCounts || []).join(' / ') || 0} out${r.attempts > 1 ? ' · ' + r.attempts + ' attempts' : ''}`)),
    r.note ? h('p', { class: 'muted' }, r.note) : null, r.error ? h('div', { class: 'errbox' }, r.error) : null,
    r.status === 'skipped' ? h('p', { class: 'muted' }, 'No items reached this node.') : h('div', { class: 'two' },
      h('div', {}, h('small', { class: 'muted' }, 'INPUT'), h('div', { class: 'jroot' }, jsonTree(r.input || [], null))),
      h('div', {}, h('small', { class: 'muted' }, 'OUTPUT'), (r.output || []).map((o, i) => h('div', { class: 'jroot' }, r.output.length > 1 ? h('small', { class: 'muted' }, 'port ' + (i + 1)) : null, jsonTree(o, null))))));
}

export async function renderExecutionDetail(root, id) {
  let timer, selected = null, first = true;
  const draw = async () => {
    const ex = await api('GET', '/executions/' + id), runs = ex.data.runs || {};
    if (first) { selected = (ex.data.order || []).find((n) => runs[n] && runs[n].status === 'error') || [...(ex.data.order || [])].reverse().find((n) => runs[n] && runs[n].status !== 'skipped') || null; first = false; }
    const pick = (nid) => { selected = nid; draw(); };
    const live = ['queued', 'running'].includes(ex.status);
    clear(root).append(page('Execution', [
      live ? h('button', { class: 'btn danger', onclick: async () => { await api('POST', `/executions/${id}/cancel`); draw(); } }, 'Stop') : null,
      !live ? h('button', { class: 'btn', onclick: async () => { const r = await api('POST', `/executions/${id}/retry`); location.hash = '#/executions/' + r.executionId; } }, '↻ Retry') : null,
      ex.workflowId ? h('a', { class: 'btn', href: '#/editor/' + ex.workflowId }, 'Open workflow') : null,
      h('button', { class: 'btn danger', onclick: async () => { if (await confirmBox('Delete this execution?')) { await api('DELETE', '/executions/' + id); location.hash = '#/executions'; } } }, 'Delete')],
    h('div', { class: 'panel' }, h('div', { class: 'run-line' }, statusBadge(ex.status), h('b', {}, ' ' + ex.workflowName), h('span', { class: 'muted' }, `  ${ex.mode} · ${fmtTime(ex.started)} · ${dur(ex.started, ex.finished)}`),
      ex.attempts > 0 ? h('span', { class: 'chip warn', title: 'A worker was lost; another worker resumed this execution from its last checkpoint' }, `↻ resumed after ${ex.attempts} worker loss${ex.attempts > 1 ? 'es' : ''}`) : null,
      ex.status === 'waiting' ? h('span', { class: 'chip' }, 'resumes ' + fmtTime(ex.resumeAt)) : null),
      ex.error ? h('div', { class: 'errbox' }, (ex.data.errorNode ? ex.data.errorNode + ': ' : '') + ex.error) : null),
    h('div', { class: 'exlayout' }, h('div', { class: 'panel exgraph-wrap' }, h('h3', {}, 'Data flow'), execGraph(ex, selected, pick)),
      h('div', { class: 'panel' }, h('h3', {}, 'Node inspector'), nodePanel(ex, selected))),
    waterfall(ex, selected, pick) ? h('div', { class: 'panel' }, h('h3', {}, 'Timeline'), waterfall(ex, selected, pick)) : null));
    clearTimeout(timer);
    if (live) timer = setTimeout(draw, 900);
  };
  await draw();
  return () => clearTimeout(timer);
}

// ------------------------------------------------------------------ credentials
export async function renderCredentials(root) {
  const draw = async () => {
    const { credentials } = await api('GET', '/credentials');
    const add = () => openCredentialModal({ onSaved: draw });
    clear(root).append(page('Credentials', h('button', { class: 'btn primary', onclick: add }, '＋ New credential'),
      h('p', { class: 'muted' }, 'API keys and logins used by your nodes. They are encrypted on the server and never shown again.'),
      credentials.length ? h('div', { class: 'table cred' }, h('div', { class: 'tr th' }, h('span', {}, 'Name'), h('span', {}, 'Type'), h('span', {}, 'Created'), h('span', {})),
        credentials.map((c) => h('div', { class: 'tr' }, h('b', {}, c.name), h('span', {}, h('span', { class: 'chip' }, c.typeLabel), c.broken ? h('span', { class: 'chip warn', title: 'Saved secrets can’t be read. Click Edit and re-enter them.' }, '⚠ re-enter key') : null, c.oauth ? h('span', { class: 'conn ' + (c.connected ? 'ok' : 'no') }, c.connected ? ' ✓ ' + (c.connectedEmail || 'connected') : ' ● not connected') : null), h('span', { class: 'muted' }, ago(c.created)),
          h('span', { class: 'actions' }, h('button', { class: 'btn small', onclick: () => openCredentialModal({ cred: c, onSaved: draw }) }, 'Edit'),
            h('button', { class: 'btn small danger', onclick: async () => { if (await confirmBox(`Delete credential “${c.name}”? Nodes using it will stop working.`)) { await api('DELETE', '/credentials/' + c.id); draw(); } } }, 'Delete')))))
        : empty('🔑', 'No credentials', 'Add the first one to use Telegram, email, AI and more.', h('button', { class: 'btn primary', onclick: add }, '＋ New credential'))));
  };
  await draw();
}
