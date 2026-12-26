import { h, s, clear, api, toast, state, deepCopy, copy, download, jsonTree, confirmBox, statusBadge, dur } from './lib.js';
import { openCredentialModal } from './cred.js';
import { mountForgeAI } from './forge-ai.js';

const NW = 200, PORT_GAP = 24;
const COLORS = { trigger: '#d9622b', core: '#51657a', ai: '#b5475f', app: '#2b8a7e' };
const GROUPS = [['trigger', 'Triggers'], ['core', 'Flow & data'], ['ai', 'AI'], ['app', 'Apps']];
const rid = () => Math.random().toString(36).slice(2, 8);
const nodeH = (d) => Math.max(64, 30 + Math.max(d.inputs, d.outputs.length) * PORT_GAP);
const trunc = (t, n) => (t.length > n ? t.slice(0, n - 1) + '…' : t);

function pathExpr(base, rest) {
  let out = base;
  for (const k of rest) out += typeof k === 'number' ? `[${k}]` : /^[A-Za-z_]\w*$/.test(k) ? `.${k}` : `["${k}"]`;
  return `{{ ${out} }}`;
}

export async function renderEditor(root, wid, ctl) {
  const DEFS = Object.fromEntries(state.meta.nodes.map((d) => [d.type, d]));
  const [wf, credRes, wfRes] = await Promise.all([api('GET', '/workflows/' + wid), api('GET', '/credentials'), api('GET', '/workflows')]);
  let creds = credRes.credentials;
  const allWorkflows = wfRes.workflows;
  const S = { nodes: wf.nodes, edges: wf.edges, name: wf.name, active: wf.active, sel: null, view: { x: 40, y: 40, k: 1 },
    dirty: false, run: null, runMeta: null, running: false, tab: 'params', history: [], future: [], lastEdit: 0 };
  let cleanup = [];

  // ---------------------------------------------------------------- helpers
  const nodeById = (id) => S.nodes.find((n) => n.id === id);
  const def = (n) => DEFS[n.type] || { type: n.type, label: n.type, group: 'core', icon: '❓', fields: [], inputs: 1, outputs: ['Output'], description: 'Unknown node type' };
  const runOf = (n) => S.run && S.run.runs && S.run.runs[n.id];
  const portY = (n, i, count) => n.position.y + (nodeH(def(n)) * (i + 1)) / (count + 1);
  const outPos = (n, i) => ({ x: n.position.x + NW, y: portY(n, i, def(n).outputs.length) });
  const inPos = (n, i) => ({ x: n.position.x, y: portY(n, i, def(n).inputs) });
  const val = (n, f) => (n.params && n.params[f.name] !== undefined ? n.params[f.name] : f.default);

  function snapshot() { return JSON.stringify({ nodes: S.nodes, edges: S.edges }); }
  function pushHistory() { S.history.push(snapshot()); if (S.history.length > 60) S.history.shift(); S.future = []; }
  function restore(str) { const d = JSON.parse(str); S.nodes = d.nodes; S.edges = d.edges; if (S.sel && S.sel.type === 'node' && !nodeById(S.sel.id)) S.sel = null; markDirty(); drawGraph(); renderInspector(); }
  function undo() { if (!S.history.length) return; S.future.push(snapshot()); restore(S.history.pop()); }
  function redo() { if (!S.future.length) return; S.history.push(snapshot()); restore(S.future.pop()); }
  function markDirty() { S.dirty = true; ui.dirty.style.visibility = 'visible'; }
  function editParam() { if (Date.now() - S.lastEdit > 900) pushHistory(); S.lastEdit = Date.now(); markDirty(); }

  function uniqueName(base) {
    const names = new Set(S.nodes.map((n) => n.name));
    if (!names.has(base)) return base;
    let i = 2; while (names.has(`${base} ${i}`)) i++;
    return `${base} ${i}`;
  }
  function wouldLoop(src, dst) {
    const seen = new Set(), stack = [dst];
    while (stack.length) {
      const c = stack.pop();
      if (c === src) return true;
      if (seen.has(c)) continue; seen.add(c);
      S.edges.filter((e) => e.source === c).forEach((e) => stack.push(e.target));
    }
    return false;
  }
  function connect(src, sp, dst, tp) {
    const sn = nodeById(src), tn = nodeById(dst);
    if (!sn || !tn || src === dst) return false;
    if (def(tn).inputs < 1) { toast('Triggers have no input to connect to', 'bad'); return false; }
    if (S.edges.some((e) => e.source === src && e.sourcePort === sp && e.target === dst && e.targetPort === tp)) return false;
    if (wouldLoop(src, dst)) { toast('That would create a loop. Connections must flow one way.', 'bad'); return false; }
    pushHistory();
    S.edges.push({ id: 'e' + rid(), source: src, sourcePort: sp, target: dst, targetPort: tp });
    markDirty(); drawEdges();
    return true;
  }

  function addNode(type, pos, opts = {}) {
    const d = DEFS[type];
    pushHistory();
    const params = {};
    d.fields.forEach((f) => { if (f.default !== null && f.default !== undefined) params[f.name] = deepCopy(f.default); });
    if (type === 'webhook') params.path = 'hook-' + rid();
    const n = { id: 'n' + rid() + rid(), type, name: uniqueName(d.label), position: { x: Math.round(pos.x), y: Math.round(pos.y) }, params, credentialId: null, settings: {} };
    S.nodes.push(n);
    if (opts.from) { const src = nodeById(opts.from); if (src && def(src).outputs.length) { const free = def(src).outputs.findIndex((_, i) => !S.edges.some((e) => e.source === src.id && e.sourcePort === i)); S.edges.push({ id: 'e' + rid(), source: src.id, sourcePort: free < 0 ? 0 : free, target: n.id, targetPort: 0 }); } }
    markDirty(); S.sel = { type: 'node', id: n.id }; S.tab = 'params';
    drawGraph(); renderInspector();
    return n;
  }
  function deleteSelection() {
    if (!S.sel) return;
    pushHistory();
    if (S.sel.type === 'node') { S.nodes = S.nodes.filter((n) => n.id !== S.sel.id); S.edges = S.edges.filter((e) => e.source !== S.sel.id && e.target !== S.sel.id); }
    else S.edges = S.edges.filter((e) => e.id !== S.sel.id);
    S.sel = null; markDirty(); drawGraph(); renderInspector();
  }
  function duplicateNode(n) {
    pushHistory();
    const c = deepCopy(n); c.id = 'n' + rid() + rid(); c.name = uniqueName(n.name); c.position = { x: n.position.x + 40, y: n.position.y + 50 };
    if (c.type === 'webhook') c.params.path = (c.params.path || 'hook') + '-' + rid();
    S.nodes.push(c); S.sel = { type: 'node', id: c.id }; markDirty(); drawGraph(); renderInspector();
  }
  function renameNode(n, newName) {
    newName = newName.trim();
    if (!newName || newName === n.name) return false;
    if (S.nodes.some((x) => x !== n && x.name === newName)) { toast('Another node already has this name', 'bad'); return false; }
    pushHistory();
    const old = n.name;
    const walk = (v) => typeof v === 'string' ? v.split(`$node["${old}"]`).join(`$node["${newName}"]`).split(`$node['${old}']`).join(`$node['${newName}']`)
      : Array.isArray(v) ? v.map(walk) : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, walk(x)])) : v;
    S.nodes.forEach((x) => { x.params = walk(x.params); });
    n.name = newName; markDirty(); drawGraph();
    return true;
  }

  // ---------------------------------------------------------------- layout
  const ui = {};
  ui.dirty = h('span', { class: 'dirty', title: 'Unsaved changes', style: { visibility: 'hidden' } }, '●');
  ui.name = h('input', { class: 'ed-name', value: S.name, oninput: (e) => { S.name = e.target.value; markDirty(); } });
  ui.save = h('button', { class: 'btn', onclick: () => save() }, 'Save');
  ui.active = h('label', { class: 'switch', title: 'Active workflows react to Webhook and Schedule triggers' }, h('input', { type: 'checkbox', checked: S.active, onchange: toggleActive }), h('span', { class: 'slider' }), h('span', { class: 'sw-lbl' }, 'Active'));
  ui.run = h('button', { class: 'btn primary', onclick: () => (S.running ? cancelRun() : runWorkflow()) }, '▶ Run');
  ui.status = h('div', { class: 'ed-status' });
  ui.palette = h('aside', { class: 'palette' });
  ui.inspector = h('aside', { class: 'inspector', style: { display: 'none' } });

  const svg = s('svg', { class: 'canvas', tabindex: '0' });
  const defs = s('defs', {}, s('pattern', { id: 'grid', width: 24, height: 24, patternUnits: 'userSpaceOnUse' }, s('circle', { cx: 1, cy: 1, r: 1, class: 'grid-dot' })));
  const gView = s('g', { class: 'viewport' });
  const bg = s('rect', { class: 'bg', x: -20000, y: -20000, width: 40000, height: 40000, fill: 'url(#grid)' });
  const gEdges = s('g', {}), gNodes = s('g', {});
  const tmp = s('path', { class: 'edge tmp', d: '' });
  gView.append(bg, gEdges, gNodes, tmp);
  svg.append(defs, gView);
  ui.canvasWrap = h('div', { class: 'canvas-wrap' }, svg,
    h('div', { class: 'zoom' }, h('button', { class: 'icon-btn', onclick: () => zoomBy(1.2), title: 'Zoom in' }, '+'), h('button', { class: 'icon-btn', onclick: () => zoomBy(1 / 1.2), title: 'Zoom out' }, '−'), h('button', { class: 'icon-btn', onclick: fit, title: 'Fit to screen' }, '⤢')),
    h('div', { class: 'hint' }, 'Drag from a ● output to an input to connect · Del removes · Ctrl+S saves · Ctrl+↵ runs'));

  const top = h('div', { class: 'ed-top' },
    h('a', { class: 'btn ghost', href: '#/workflows', title: 'Back to workflows' }, '← Workflows'),
    ui.name, ui.dirty, h('div', { class: 'spacer' }),
    h('button', { class: 'btn ghost narrow-only', onclick: () => ui.palette.classList.toggle('open') }, '＋ Nodes'),
    h('button', { class: 'icon-btn', title: 'Undo (Ctrl+Z)', onclick: undo }, '↶'), h('button', { class: 'icon-btn', title: 'Redo (Ctrl+Shift+Z)', onclick: redo }, '↷'),
    h('button', { class: 'btn ghost', onclick: exportWf }, 'Export'), ui.save, ui.active, ui.run);
  const el = h('div', { class: 'editor' }, top, h('div', { class: 'ed-main' }, ui.palette, ui.canvasWrap, ui.inspector), ui.status);
  root.append(el);

  // ---------------------------------------------------------------- palette
  function drawPalette(filter = '') {
    clear(ui.palette);
    const search = h('input', { class: 'inp', placeholder: 'Search nodes…', value: filter, oninput: (e) => drawPalette(e.target.value) });
    ui.palette.append(h('div', { class: 'pal-head' }, search));
    const f = filter.toLowerCase();
    for (const [g, title] of GROUPS) {
      const list = state.meta.nodes.filter((d) => d.group === g && (!f || (d.label + d.description).toLowerCase().includes(f)));
      if (!list.length) continue;
      ui.palette.append(h('div', { class: 'pal-group' }, title), ...list.map((d) => h('div', {
        class: 'pal-item', draggable: 'true', title: d.description,
        ondragstart: (e) => e.dataTransfer.setData('text/flowforge-node', d.type),
        onclick: () => { const base = S.sel && S.sel.type === 'node' ? nodeById(S.sel.id) : null; const c = centerPoint(); addNode(d.type, base ? { x: base.position.x + NW + 70, y: base.position.y } : { x: c.x - NW / 2 + (S.nodes.length % 5) * 14, y: c.y - 30 + (S.nodes.length % 5) * 14 }, { from: base && def(base).outputs.length ? base.id : null }); ui.palette.classList.remove('open'); },
      }, h('span', { class: 'pi-icon', style: { background: COLORS[d.group] } }, d.icon), h('span', {}, h('b', {}, d.label), h('small', {}, trunc(d.description, 52))))));
    }
    if (filter) search.focus();
  }

  // ---------------------------------------------------------------- canvas drawing
  const applyView = () => gView.setAttribute('transform', `translate(${S.view.x},${S.view.y}) scale(${S.view.k})`);
  const svgPoint = (e) => { const r = svg.getBoundingClientRect(); return { x: (e.clientX - r.left - S.view.x) / S.view.k, y: (e.clientY - r.top - S.view.y) / S.view.k }; };
  const centerPoint = () => { const r = svg.getBoundingClientRect(); return { x: (r.width / 2 - S.view.x) / S.view.k, y: (r.height / 2 - S.view.y) / S.view.k }; };
  function zoomBy(f, cx, cy) {
    const r = svg.getBoundingClientRect(); cx = cx ?? r.width / 2; cy = cy ?? r.height / 2;
    const k = Math.min(2, Math.max(0.25, S.view.k * f)), real = k / S.view.k;
    S.view.x = cx - (cx - S.view.x) * real; S.view.y = cy - (cy - S.view.y) * real; S.view.k = k; applyView();
  }
  function fit() {
    if (!S.nodes.length) { S.view = { x: 40, y: 40, k: 1 }; return applyView(); }
    const r = svg.getBoundingClientRect();
    const x1 = Math.min(...S.nodes.map((n) => n.position.x)), y1 = Math.min(...S.nodes.map((n) => n.position.y));
    const x2 = Math.max(...S.nodes.map((n) => n.position.x + NW)), y2 = Math.max(...S.nodes.map((n) => n.position.y + nodeH(def(n))));
    const k = Math.min(1, (r.width - 80) / (x2 - x1 || 1), (r.height - 80) / (y2 - y1 || 1));
    S.view = { k, x: (r.width - (x2 - x1) * k) / 2 - x1 * k, y: (r.height - (y2 - y1) * k) / 2 - y1 * k }; applyView();
  }

  function edgePath(a, b) { const dx = Math.max(50, Math.abs(b.x - a.x) * 0.5); return `M${a.x},${a.y} C${a.x + dx},${a.y} ${b.x - dx},${b.y} ${b.x},${b.y}`; }

  function drawEdges() {
    clear(gEdges);
    for (const e of S.edges) {
      const sn = nodeById(e.source), tn = nodeById(e.target);
      if (!sn || !tn) continue;
      const a = outPos(sn, e.sourcePort), b = inPos(tn, e.targetPort), d = edgePath(a, b);
      const isSel = S.sel && S.sel.type === 'edge' && S.sel.id === e.id;
      const rn = runOf(sn), cnt = rn && rn.outputCounts ? rn.outputCounts[e.sourcePort] : null;
      const g = s('g', { class: 'edge-g' + (isSel ? ' sel' : '') + (cnt ? ' has-data' : '') });
      g.append(s('path', { class: 'edge', d }), s('path', { class: 'edge-hit', d, 'data-edge': e.id }));
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
      if (cnt != null && rn.status !== 'skipped') g.append(s('text', { class: 'edge-count', x: mx, y: my - 8, 'text-anchor': 'middle' }, `${cnt} item${cnt === 1 ? '' : 's'}`));
      if (isSel) g.append(s('g', { class: 'edge-del', 'data-del': e.id, transform: `translate(${mx},${my})` }, s('circle', { r: 10 }), s('text', { y: 4, 'text-anchor': 'middle' }, '✕')));
      gEdges.append(g);
    }
  }

  function drawNode(n) {
    const d = def(n), H = nodeH(d), run = runOf(n);
    const cls = ['node', S.sel && S.sel.type === 'node' && S.sel.id === n.id ? 'sel' : '', run ? 'st-' + run.status : '', n.settings && n.settings.disabled ? 'disabled' : ''].join(' ');
    const g = s('g', { class: cls, transform: `translate(${n.position.x},${n.position.y})`, 'data-id': n.id });
    g.append(s('rect', { class: 'n-body', width: NW, height: H, rx: 11 }), s('rect', { class: 'n-strip', width: 7, height: H - 16, x: 0, y: 8, rx: 3.5, fill: COLORS[d.group] }),
      s('text', { class: 'n-icon', x: 30, y: H / 2 + 8 }, d.icon), s('text', { class: 'n-name', x: 54, y: H / 2 - 3 }, trunc(n.name, 19)),
      s('text', { class: 'n-sub', x: 54, y: H / 2 + 14 }, trunc(d.label, 24)));
    for (let i = 0; i < d.inputs; i++) g.append(s('circle', { class: 'port in', r: 6.5, cx: 0, cy: (H * (i + 1)) / (d.inputs + 1), 'data-in': i }));
    d.outputs.forEach((lbl, i) => {
      const y = (H * (i + 1)) / (d.outputs.length + 1);
      g.append(s('circle', { class: 'port out', r: 6.5, cx: NW, cy: y, 'data-out': i }));
      if (d.outputs.length > 1) g.append(s('text', { class: 'port-lbl', x: NW - 12, y: y + 3.5, 'text-anchor': 'end' }, lbl));
    });
    if (run && run.status !== 'skipped') {
      const ok = run.status === 'success', run_ = run.status === 'running', paused = run.status === 'waiting';
      g.append(s('g', { class: 'badge-g ' + run.status, transform: `translate(${NW - 6},-6)` }, s('circle', { r: 10 }), s('text', { y: 4, 'text-anchor': 'middle' }, run_ ? '…' : paused ? '⏸' : ok ? '✓' : '✕')));
    }
    if (run && run.status === 'skipped') g.append(s('text', { class: 'skip-lbl', x: 54, y: -6 }, 'skipped'));
    return g;
  }
  function drawGraph() { clear(gNodes); S.nodes.forEach((n) => gNodes.append(drawNode(n))); drawEdges(); }

  // ---------------------------------------------------------------- pointer interaction
  function select(sel) { S.sel = sel; drawGraph(); renderInspector(); }
  svg.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    svg.focus({ preventScroll: true });
    const t = e.target;
    const del = t.closest && t.closest('[data-del]');
    if (del) { deleteSelection(); return; }
    const out = t.closest && t.closest('.port.out');
    const nodeEl = t.closest && t.closest('.node');
    const hit = t.closest && t.closest('.edge-hit');
    if (out && nodeEl) { startConnect(e, nodeEl.dataset.id, Number(out.dataset.out)); return; }
    if (nodeEl) { startDrag(e, nodeEl.dataset.id); return; }
    if (hit) { select({ type: 'edge', id: hit.dataset.edge }); return; }
    if (S.sel) select(null);
    startPan(e);
  });
  function track(onMove, onUp) {
    const mv = (ev) => onMove(ev);
    const up = (ev) => { window.removeEventListener('pointermove', mv); window.removeEventListener('pointerup', up); onUp(ev); };
    window.addEventListener('pointermove', mv); window.addEventListener('pointerup', up);
  }
  function startPan(e) {
    const sx = e.clientX, sy = e.clientY, ox = S.view.x, oy = S.view.y;
    svg.classList.add('panning');
    track((ev) => { S.view.x = ox + ev.clientX - sx; S.view.y = oy + ev.clientY - sy; applyView(); }, () => svg.classList.remove('panning'));
  }
  function startDrag(e, id) {
    const n = nodeById(id), p0 = svgPoint(e), ox = n.position.x, oy = n.position.y;
    let moved = false;
    if (!S.sel || S.sel.type !== 'node' || S.sel.id !== id) { S.sel = { type: 'node', id }; drawGraph(); renderInspector(); }
    track((ev) => {
      const p = svgPoint(ev);
      if (!moved && Math.hypot(p.x - p0.x, p.y - p0.y) < 3) return;
      if (!moved) { pushHistory(); moved = true; }
      n.position = { x: Math.round((ox + p.x - p0.x) / 4) * 4, y: Math.round((oy + p.y - p0.y) / 4) * 4 };
      const g = gNodes.querySelector(`[data-id="${id}"]`);
      if (g) g.setAttribute('transform', `translate(${n.position.x},${n.position.y})`);
      drawEdges();
    }, () => { if (moved) markDirty(); });
  }
  function startConnect(e, src, port) {
    const sn = nodeById(src), a = outPos(sn, port);
    svg.classList.add('connecting');
    track((ev) => { tmp.setAttribute('d', edgePath(a, svgPoint(ev))); }, (ev) => {
      svg.classList.remove('connecting'); tmp.setAttribute('d', '');
      const t = document.elementFromPoint(ev.clientX, ev.clientY);
      const nodeEl = t && t.closest && t.closest('.node');
      if (!nodeEl) return;
      const inp = t.closest('.port.in');
      connect(src, port, nodeEl.dataset.id, inp ? Number(inp.dataset.in) : 0);
    });
  }
  svg.addEventListener('wheel', (e) => { e.preventDefault(); const r = svg.getBoundingClientRect(); zoomBy(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top); }, { passive: false });
  svg.addEventListener('dragover', (e) => e.preventDefault());
  svg.addEventListener('drop', (e) => { e.preventDefault(); const t = e.dataTransfer.getData('text/flowforge-node'); if (t && DEFS[t]) { const p = svgPoint(e); addNode(t, { x: p.x - NW / 2, y: p.y - 30 }); } });

  const onKey = (e) => {
    const tag = (e.target.tagName || '').toLowerCase(), typing = ['input', 'textarea', 'select'].includes(tag);
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === 's') { e.preventDefault(); save(); }
    else if (mod && e.key === 'Enter') { e.preventDefault(); if (!S.running) runWorkflow(); }
    else if (typing) return;
    else if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); deleteSelection(); }
    else if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); }
    else if (mod && e.key.toLowerCase() === 'y') { e.preventDefault(); redo(); }
    else if (mod && e.key.toLowerCase() === 'd' && S.sel && S.sel.type === 'node') { e.preventDefault(); duplicateNode(nodeById(S.sel.id)); }
    else if (e.key === 'Escape') select(null);
  };
  document.addEventListener('keydown', onKey); cleanup.push(() => document.removeEventListener('keydown', onKey));
  const onUnload = (e) => { if (S.dirty) { e.preventDefault(); e.returnValue = ''; } };
  window.addEventListener('beforeunload', onUnload); cleanup.push(() => window.removeEventListener('beforeunload', onUnload));
  ctl.isDirty = () => S.dirty;

  // ---------------------------------------------------------------- inspector
  const visible = (n, f) => {
    if (!f.showIf) return true;
    const cur = val(n, { name: f.showIf.field, default: (def(n).fields.find((x) => x.name === f.showIf.field) || {}).default });
    return f.showIf.in ? f.showIf.in.includes(cur) : cur === f.showIf.equals;
  };
  const optPair = (o) => (Array.isArray(o) ? o : [o, o]);

  // Model dropdown for AI nodes: loads the models the chosen credential's provider offers.
  const modelCache = {};
  function modelField(n, f, set) {
    const wrap = h('div', {});
    const cur = () => String(val(n, f) ?? '');
    const plain = (msg) => { clear(wrap).append(h('input', { class: 'inp', value: cur(), placeholder: 'model name', oninput: (e) => set(e.target.value) }), msg ? h('small', { class: 'help' }, msg) : null); };
    if (!n.credentialId) { plain('Select a credential above to load its models.'); return wrap; }
    const draw = (models) => {
      clear(wrap);
      const value = cur(), list = models.includes(value) || !value ? models : [value, ...models];
      const custom = h('input', { class: 'inp', placeholder: 'type a model name', style: { display: 'none', marginTop: '6px' }, oninput: (e) => set(e.target.value) });
      const sel = h('select', { class: 'inp', onchange: (e) => {
        if (e.target.value === '__custom') { custom.style.display = ''; custom.value = cur(); custom.focus(); return; }
        custom.style.display = 'none'; set(e.target.value);
      } },
      h('option', { value: '', selected: !value }, '— provider default —'),
      list.map((m) => h('option', { value: m, selected: m === value }, m === value && !models.includes(m) ? m + ' (custom)' : m)),
      h('option', { value: '__custom' }, 'Custom model name…'));
      wrap.append(h('div', { class: 'kv-row' }, sel, h('button', { class: 'btn small', type: 'button', title: 'Reload models', onclick: () => { delete modelCache[n.credentialId]; load(); } }, '↻')), custom,
        h('small', { class: 'help' }, `${models.length} models available from this provider.`));
    };
    const load = async () => {
      const id = n.credentialId;
      clear(wrap).append(h('small', { class: 'help' }, 'Loading models…'));
      try {
        if (!modelCache[id]) modelCache[id] = (await api('GET', '/credentials/' + id + '/models')).models;
        if (n.credentialId === id) draw(modelCache[id]);
      } catch (e) { plain(e.message + ' You can still type a model name.'); }
    };
    load();
    return wrap;
  }

  function fieldInput(n, f, rerender) {
    const set = (v) => { n.params = n.params || {}; n.params[f.name] = v; editParam(); };
    const v = val(n, f);
    switch (f.type) {
      case 'text': return h('textarea', { class: 'inp', rows: 4, value: v ?? '', oninput: (e) => set(e.target.value) });
      case 'number': return h('input', { class: 'inp', type: 'number', step: 'any', value: v ?? '', oninput: (e) => set(e.target.value === '' ? '' : Number(e.target.value)) });
      case 'bool': return h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: !!v, onchange: (e) => { set(e.target.checked); if (f.showIf || def(n).fields.some((x) => x.showIf && x.showIf.field === f.name)) rerender(); } }), h('span', {}, f.label));
      case 'select': return h('select', { class: 'inp', onchange: (e) => { set(e.target.value); rerender(); } }, f.options.map((o) => { const [ov, ol] = optPair(o); return h('option', { value: ov, selected: String(v) === String(ov) }, ol); }));
      case 'json': {
        const warn = h('small', { class: 'bad-text' });
        return h('div', {}, h('textarea', { class: 'inp mono', rows: 5, spellcheck: 'false', value: v ?? '', oninput: (e) => set(e.target.value),
          onblur: (e) => { const t = e.target.value; if (t.trim() && !t.includes('{{')) { try { JSON.parse(t); warn.textContent = ''; } catch (x) { warn.textContent = 'Not valid JSON yet: ' + x.message; } } else warn.textContent = ''; } }), warn);
      }
      case 'kv': {
        const rows = Array.isArray(v) ? v : []; const wrap = h('div', { class: 'kv' });
        const draw = () => {
          clear(wrap);
          rows.forEach((r, i) => wrap.append(h('div', { class: 'kv-row' },
            h('input', { class: 'inp', placeholder: 'name', value: r.name || '', oninput: (e) => { r.name = e.target.value; set(rows); } }),
            h('input', { class: 'inp', placeholder: 'value or {{ expression }}', value: r.value ?? '', oninput: (e) => { r.value = e.target.value; set(rows); } }),
            f.typed ? h('select', { class: 'inp narrow', onchange: (e) => { r.type = e.target.value; set(rows); } }, ['auto', 'string', 'number', 'boolean', 'json'].map((t) => h('option', { value: t, selected: (r.type || 'auto') === t }, t))) : null,
            h('button', { class: 'icon-btn', title: 'Remove', onclick: () => { rows.splice(i, 1); set(rows); draw(); } }, '✕'))));
          wrap.append(h('button', { class: 'btn small', onclick: () => { rows.push(f.typed ? { name: '', value: '', type: 'auto' } : { name: '', value: '' }); set(rows); draw(); } }, '＋ Add'));
        };
        n.params = n.params || {}; if (!Array.isArray(n.params[f.name])) n.params[f.name] = rows; draw(); return wrap;
      }
      case 'strings': {
        const rows = Array.isArray(v) ? v : []; const wrap = h('div', { class: 'kv' });
        const draw = () => {
          clear(wrap);
          rows.forEach((r, i) => wrap.append(h('div', { class: 'kv-row' }, h('input', { class: 'inp', value: r, oninput: (e) => { rows[i] = e.target.value; set(rows); } }), h('button', { class: 'icon-btn', onclick: () => { rows.splice(i, 1); set(rows); draw(); } }, '✕'))));
          if (rows.length < 3) wrap.append(h('button', { class: 'btn small', onclick: () => { rows.push(''); set(rows); draw(); } }, '＋ Add'));
        };
        n.params = n.params || {}; if (!Array.isArray(n.params[f.name])) n.params[f.name] = rows; draw(); return wrap;
      }
      case 'conditions': {
        const rows = Array.isArray(v) ? v : []; const wrap = h('div', { class: 'kv' });
        const draw = () => {
          clear(wrap);
          rows.forEach((r, i) => wrap.append(h('div', { class: 'cond' },
            h('input', { class: 'inp', placeholder: 'value 1, e.g. {{ $json.age }}', value: r.left ?? '', oninput: (e) => { r.left = e.target.value; set(rows); } }),
            h('div', { class: 'kv-row' },
              h('select', { class: 'inp', onchange: (e) => { r.op = e.target.value; set(rows); draw(); } }, state.meta.operators.map(([ov, ol]) => h('option', { value: ov, selected: (r.op || 'equals') === ov }, ol))),
              h('button', { class: 'icon-btn', title: 'Remove', onclick: () => { rows.splice(i, 1); set(rows); draw(); } }, '✕')),
            !['is_empty', 'not_empty', 'is_true', 'is_false'].includes(r.op || 'equals') ? h('input', { class: 'inp', placeholder: 'value 2', value: r.right ?? '', oninput: (e) => { r.right = e.target.value; set(rows); } }) : null)));
          wrap.append(h('button', { class: 'btn small', onclick: () => { rows.push({ left: '', op: 'equals', right: '' }); set(rows); draw(); } }, '＋ Add condition'));
        };
        n.params = n.params || {}; if (!Array.isArray(n.params[f.name])) n.params[f.name] = rows; draw(); return wrap;
      }
      case 'workflow': return h('select', { class: 'inp', onchange: (e) => set(e.target.value) }, h('option', { value: '' }, '— choose —'),
        allWorkflows.filter((w) => w.id !== wid).map((w) => h('option', { value: w.id, selected: v === w.id }, w.name)));
      default:
        if (f.name === 'model' && f.type === 'string' && (def(n).credential || []).some((c) => ['openai', 'anthropic'].includes(c))) return modelField(n, f, set);
        return h('input', { class: 'inp', value: v ?? '', placeholder: f.placeholder || (f.type === 'string' ? 'text or {{ expression }}' : ''), oninput: (e) => set(e.target.value) });
    }
  }

  function credentialBlock(n, d) {
    const matching = creds.filter((c) => d.credential.includes(c.type));
    const sel = h('select', { class: 'inp', onchange: (e) => {
      if (e.target.value === '__new') { e.target.value = n.credentialId || ''; openCredentialModal({ types: d.credential, onSaved: (c) => { creds.push(c); n.credentialId = c.id; markDirty(); renderInspector(); } }); return; }
      n.credentialId = e.target.value || null; editParam(); renderInspector();
    } }, h('option', { value: '' }, d.cred_required ? '— select credential —' : '— none —'), matching.map((c) => h('option', { value: c.id, selected: n.credentialId === c.id }, `${c.name} (${c.typeLabel})`)), h('option', { value: '__new' }, '＋ Create new credential…'));
    const cur = creds.find((c) => c.id === n.credentialId);
    return h('div', { class: 'field cred-block' }, h('span', { class: 'lbl' }, 'Credential', d.cred_required ? h('span', { class: 'req' }, ' *') : null),
      h('div', { class: 'kv-row' }, sel, cur ? h('button', { class: 'btn small', onclick: () => openCredentialModal({ cred: cur, onSaved: (c) => { Object.assign(cur, c); renderInspector(); } }) }, 'Edit') : null));
  }

  function renderInspector() {
    clear(ui.inspector);
    if (!S.sel || S.sel.type !== 'node') { ui.inspector.style.display = 'none'; return; }
    const n = nodeById(S.sel.id); if (!n) { ui.inspector.style.display = 'none'; return; }
    ui.inspector.style.display = 'flex';
    const d = def(n);
    const tabs = [['params', 'Parameters'], ['data', 'Data'], ['settings', 'Settings']];
    const body = h('div', { class: 'insp-body' });
    ui.inspector.append(
      h('div', { class: 'insp-head' }, h('span', { class: 'pi-icon', style: { background: COLORS[d.group] } }, d.icon), h('div', {}, h('b', {}, n.name), h('small', {}, d.label)), h('div', { class: 'spacer' }), h('button', { class: 'icon-btn', onclick: () => select(null), title: 'Close' }, '✕')),
      h('div', { class: 'tabs' }, tabs.map(([k, l]) => h('button', { class: 'tab' + (S.tab === k ? ' on' : ''), onclick: () => { S.tab = k; renderInspector(); } }, l))), body);
    if (S.tab === 'params') {
      body.append(h('p', { class: 'muted' }, d.description));
      if (n.type === 'webhook') {
        const url = () => `${state.meta.publicUrl}/webhook/${String((n.params || {}).path || '').replace(/^\/+/, '')}`;
        body.append(h('div', { class: 'urlbox' }, h('small', {}, 'Production URL (works when the workflow is Active)'), h('code', {}, url()), h('button', { class: 'btn small', onclick: () => copy(url()) }, 'Copy')));
      }
      if (d.credential) body.append(credentialBlock(n, d));
      const fieldsBox = h('div', {});
      const draw = () => {
        clear(fieldsBox);
        d.fields.filter((f) => visible(n, f)).forEach((f) => {
          if (f.type === 'bool') { fieldsBox.append(h('div', { class: 'field' }, fieldInput(n, f, draw), f.help ? h('small', { class: 'help' }, f.help) : null)); return; }
          fieldsBox.append(h('label', { class: 'field' }, h('span', { class: 'lbl' }, f.label, f.required ? h('span', { class: 'req' }, ' *') : null), fieldInput(n, f, draw), f.help ? h('small', { class: 'help' }, f.help) : null));
        });
      };
      draw(); body.append(fieldsBox);
      if (!['trigger'].includes(d.group)) body.append(h('p', { class: 'help' }, 'Tip: use {{ $json.field }} for data from the previous node, {{ $node["Name"].json.field }} for any earlier node. Run the workflow, then open the Data tab and click a value to copy its expression.'));
    } else if (S.tab === 'data') {
      const run = runOf(n);
      if (!run) { body.append(h('p', { class: 'muted' }, 'No data yet. Press ▶ Run, then come back here to see what went in and out of this node.')); return; }
      body.append(h('div', { class: 'run-line' }, statusBadge(run.status), h('span', { class: 'muted' }, ` ${run.ms != null ? run.ms + ' ms' : ''} · ${run.inputCount} in · ${(run.outputCounts || []).join(' / ') || 0} out${run.attempts > 1 ? ' · ' + run.attempts + ' attempts' : ''}`)));
      if (run.note) body.append(h('p', { class: 'muted' }, run.note));
      if (run.error) body.append(h('div', { class: 'errbox' }, run.error));
      const nameRef = `$node["${n.name}"].json`;
      const inBox = (title, items, base, key) => h('details', { class: 'dsec', open: key === 'out' }, h('summary', {}, title),
        items && items.length ? h('div', { class: 'jroot' }, jsonTree(items, (path) => { const [idx, ...rest] = path; copy(pathExpr(idx === 0 ? base : base === '$json' ? `$items[${idx}]` : base.replace(/\.json$/, '.items') + `[${idx}]`, rest)); }, [])) : h('p', { class: 'muted' }, 'No items'));
      if (run.status !== 'skipped') body.append(inBox(`Input (${run.inputCount})`, run.input, '$json', 'in'));
      (run.output || []).forEach((o, i) => body.append(inBox(`Output${d.outputs.length > 1 ? ' – ' + d.outputs[i] : ''} (${(run.outputCounts || [])[i] ?? o.length})`, o, nameRef, 'out')));
    } else {
      body.append(
        h('label', { class: 'field' }, h('span', { class: 'lbl' }, 'Node name'), h('input', { class: 'inp', value: n.name, onchange: (e) => { if (!renameNode(n, e.target.value)) e.target.value = n.name; else renderInspector(); } }), h('small', { class: 'help' }, 'References like $node["old name"] are renamed automatically.')),
        h('label', { class: 'field' }, h('span', { class: 'lbl' }, 'If this node fails'), h('select', { class: 'inp', onchange: (e) => { n.settings = { ...n.settings, onError: e.target.value }; editParam(); } },
          [['stop', 'Stop the workflow'], ['continue', 'Continue (pass the error on as an item)']].map(([v, l]) => h('option', { value: v, selected: ((n.settings || {}).onError || 'stop') === v }, l)))),
        h('div', { class: 'kv-row' },
          h('label', { class: 'field' }, h('span', { class: 'lbl' }, 'Retries (0-5)'), h('input', { class: 'inp', type: 'number', min: 0, max: 5, value: (n.settings || {}).retries || 0, oninput: (e) => { n.settings = { ...n.settings, retries: Number(e.target.value) }; editParam(); } })),
          h('label', { class: 'field' }, h('span', { class: 'lbl' }, 'Wait between (ms)'), h('input', { class: 'inp', type: 'number', min: 0, value: (n.settings || {}).retryDelay ?? 1000, oninput: (e) => { n.settings = { ...n.settings, retryDelay: Number(e.target.value) }; editParam(); } }))),
        h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: !!(n.settings || {}).disabled, onchange: (e) => { n.settings = { ...n.settings, disabled: e.target.checked }; editParam(); drawGraph(); } }), h('span', {}, 'Disable this node (items pass straight through)')),
        h('div', { class: 'btn-row' },
          h('button', { class: 'btn', onclick: () => runWorkflow(n.id) }, '▶ Run from this node'),
          h('button', { class: 'btn', onclick: () => duplicateNode(n) }, 'Duplicate'),
          h('button', { class: 'btn danger', onclick: deleteSelection }, 'Delete')));
    }
  }

  // ---------------------------------------------------------------- save / run / activate
  const payload = () => ({ name: S.name.trim() || 'Untitled', nodes: S.nodes, edges: S.edges });
  async function save(quiet) {
    try {
      const w = await api('PUT', '/workflows/' + wid, payload());
      S.dirty = false; ui.dirty.style.visibility = 'hidden'; S.name = w.name;
      if (!quiet) toast('Saved', 'ok', 1400);
      return true;
    } catch (e) { toast(e.message, 'bad', 6000); return false; }
  }
  async function toggleActive(e) {
    const want = e.target.checked;
    if (S.dirty && !(await save(true))) { e.target.checked = !want; return; }
    try { const w = await api('POST', `/workflows/${wid}/activate`, { active: want }); S.active = w.active; toast(want ? 'Workflow is live' : 'Workflow deactivated', 'ok'); }
    catch (err) { e.target.checked = !want; toast(err.message, 'bad', 7000); }
  }
  let polling = null;
  async function runWorkflow(startNode) {
    if (S.running) return;
    S.running = true; S.run = null; ui.run.textContent = '■ Stop'; ui.run.classList.add('danger'); drawGraph(); renderInspector();
    setStatus('Running…');
    try {
      const { executionId } = await api('POST', `/workflows/${wid}/run`, { ...payload(), startNode });
      polling = executionId;
      for (;;) {
        await new Promise((r) => setTimeout(r, 500));
        if (!document.body.contains(el)) return;
        const ex = await api('GET', '/executions/' + executionId);
        S.run = ex.data; S.runMeta = ex; drawGraph(); if (S.sel) renderInspector();
        if (ex.status === 'waiting') { setStatus(); toast('Paused by a long Wait node. It resumes automatically (see Executions).', 'ok', 6000); break; }
        if (!['queued', 'running'].includes(ex.status)) { setStatus(); toast(ex.status === 'success' ? 'Workflow finished ✓' : ex.status === 'canceled' ? 'Canceled' : 'Failed: ' + (ex.error || ''), ex.status === 'success' ? 'ok' : 'bad', ex.status === 'error' ? 7000 : 2500); break; }
      }
    } catch (e) { toast(e.message, 'bad', 6000); setStatus(); }
    S.running = false; polling = null; ui.run.textContent = '▶ Run'; ui.run.classList.remove('danger');
  }
  async function cancelRun() { if (polling) { try { await api('POST', `/executions/${polling}/cancel`); } catch (e) { toast(e.message, 'bad'); } } }
  function setStatus(txt) {
    clear(ui.status);
    if (txt) { ui.status.append(txt); return; }
    const m = S.runMeta;
    if (m) ui.status.append('Last run: ', statusBadge(m.status), ` ${dur(m.started, m.finished)} · `, h('a', { href: '#/executions/' + m.id }, 'open execution →'), m.error ? h('span', { class: 'bad-text' }, '  ' + m.error) : null);
  }
  function exportWf() {
    const clean = { name: S.name, nodes: S.nodes.map((n) => ({ ...n, credentialId: null })), edges: S.edges };
    download((S.name || 'workflow').replace(/[^\w-]+/g, '_') + '.flowforge.json', JSON.stringify(clean, null, 2));
  }

  drawPalette(); drawGraph(); requestAnimationFrame(fit);
  if (S.nodes.length === 0) ui.palette.classList.add('open');

  // ---------------------------------------------------------------- Forge AI chat (js/forge-ai.js). It edits the same state the manual editor uses.
  let forgeName = null;
  cleanup.push(mountForgeAI({
    wid, el, wrap: ui.canvasWrap, S, DEFS, getCreds: () => creds, isRunning: () => S.running,
    applyGraph(nodes, edges, name) {
      pushHistory(); S.nodes = nodes; S.edges = edges; S.sel = null; S.run = null;          // pushHistory: Ctrl+Z restores the previous canvas
      if (name && (/^(my workflow|untitled|new workflow)( \d+)?$/i.test((S.name || '').trim()) || S.name === forgeName)) { S.name = name; forgeName = name; ui.name.value = name; }   // never overwrites a name the user typed
      markDirty(); drawGraph(); renderInspector(); requestAnimationFrame(fit);
    },
    setNodeCredential(ids, credId) { S.nodes.forEach((n) => { if (ids.includes(n.id)) n.credentialId = credId; }); markDirty(); drawGraph(); if (S.sel) renderInspector(); },
    async runTest() { const before = S.runMeta && S.runMeta.id; await runWorkflow(); const m = S.runMeta; return m && m.id !== before ? m : { status: 'error', error: 'The run could not start.' }; },
  }));
  return () => cleanup.forEach((f) => f());
}
