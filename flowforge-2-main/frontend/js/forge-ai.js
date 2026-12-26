// Forge AI: floating button + right-side chat panel that builds / edits the workflow on the canvas.
// All DOM is built with h()/s() (textContent only), so model output can never be interpreted as HTML.
import { h, s, clear, api, toast, dur } from './lib.js';
import { openCredentialModal } from './cred.js';

const EXAMPLES = ['Roz subah 7 baje motivational quote WhatsApp karo', 'Daily tech news email karo', 'Startup idea generate karke bhejo'];
const AI_TYPES = ['openai', 'anthropic'];
const USER_FIELDS = { email_send: ['to'], whatsapp: ['to'], telegram: ['chatId'] };      // values only the user can give (mirrors the backend)
const sessions = {};                                                                      // chat per workflow, kept while the page is open
const PREF = 'ff_forge_ai';
const prefGet = () => { try { return JSON.parse(localStorage.getItem(PREF) || '{}'); } catch { return {}; } };
const prefSet = (v) => { try { localStorage.setItem(PREF, JSON.stringify(v)); } catch { /* storage blocked */ } };

const HINGLISH = new Set('karo kar karna bhejo bhej roz subah shaam baje hai hain mujhe mera meri ka ki ko se mein aur nahi chahiye bana banao dena jagah wala wali abhi phir toh kya kaise bata batao rozana'.split(' '));
function detectLang(t) {
  if (/[\u0900-\u097F]/.test(t)) return 'hindi';
  const w = new Set((t.toLowerCase().match(/[a-z]+/g) || []));
  return [...w].filter((x) => HINGLISH.has(x)).length >= 2 ? 'hinglish' : 'en';
}

// UI strings that depend on the user's language. The two button labels the spec names are fixed on purpose.
const T = {
  en: {
    loading: 'Building your workflow…', testing: 'Running a test…', first: 'Before a test run these still need you:',
    ok: (d) => `Test run finished ✓ (${d})`, bad: (e) => `The test run failed: ${e}`, wait: 'The run is paused by a long Wait node. It resumes by itself (see Executions).',
    replaceQ: 'There is already a workflow on the canvas. Replace it with the new one? (Ctrl+Z brings the old one back)', replace: 'Replace it', keep: 'Keep mine', kept: 'OK, your canvas stays as it is.',
    own: 'OK, edit it on the canvas yourself. Tell me here whenever you want a change.', retry: 'Try again', addCred: (l) => `＋ Add ${l} credential`, noai: 'Add AI credential',
    credDone: (l) => `✓ ${l} credential attached.`, open: 'Open execution', already: 'A run is already in progress.', needs: 'Still needed from you', questions: 'I need to know',
  },
  hinglish: {
    loading: 'Bana raha hu...', testing: 'Test run chal raha hai...', first: 'Test run se pehle ye bharna baaki hai:',
    ok: (d) => `Test run poora hua ✓ (${d})`, bad: (e) => `Test run fail hua: ${e}`, wait: 'Run ek lambe Wait node par ruka hai. Apne aap aage badhega (Executions me dekho).',
    replaceQ: 'Canvas par pehle se workflow hai. Isse naye wale se replace kar du? (Ctrl+Z se purana wapas aa jayega)', replace: 'Replace karo', keep: 'Rehne do', kept: 'Theek hai, canvas waisa hi rakha.',
    own: 'Theek hai, canvas par khud edit kar lo. Kuch badalna ho to yahin bol dena.', retry: 'Dobara try karo', addCred: (l) => `＋ ${l} credential add karo`, noai: 'AI credential add karo',
    credDone: (l) => `✓ ${l} credential laga diya.`, open: 'Execution kholo', already: 'Ek run pehle se chal raha hai.', needs: 'Tumse ye chahiye', questions: 'Ye bata do',
  },
  hindi: {
    loading: 'बना रहा हूँ...', testing: 'Test run चल रहा है...', first: 'Test run से पहले ये भरना बाकी है:',
    ok: (d) => `Test run पूरा हुआ ✓ (${d})`, bad: (e) => `Test run fail हुआ: ${e}`, wait: 'Run एक लंबे Wait node पर रुका है. अपने आप आगे बढ़ेगा (Executions में देखो).',
    replaceQ: 'Canvas पर पहले से workflow है. इसे नए वाले से replace कर दूँ? (Ctrl+Z से पुराना वापस आ जाएगा)', replace: 'Replace करो', keep: 'रहने दो', kept: 'ठीक है, canvas वैसा ही रखा.',
    own: 'ठीक है, canvas पर खुद edit कर लो. कुछ बदलना हो तो यहीं बोल देना.', retry: 'दोबारा try करो', addCred: (l) => `＋ ${l} credential जोड़ो`, noai: 'AI credential जोड़ो',
    credDone: (l) => `✓ ${l} credential लगा दिया.`, open: 'Execution खोलो', already: 'एक run पहले से चल रहा है.', needs: 'तुमसे ये चाहिए', questions: 'ये बता दो',
  },
};
const GREETING = 'Namaste! Main **Forge AI** hu. Bolo kaisa workflow chahiye (Hindi, Hinglish ya English): main sahi nodes lagakar, jodkar aur settings bharkar canvas par bana dunga.\n'
  + 'Credentials aur personal cheezein (number, email) main khud nahi bharta, wo tumse poochunga.';

function sparkle(px) {
  return s('svg', { viewBox: '0 0 24 24', width: px, height: px, 'aria-hidden': 'true', fill: 'currentColor' },
    s('path', { d: 'M10 2l2.3 6.7L19 11l-6.7 2.3L10 20l-2.3-6.7L1 11l6.7-2.3z' }), s('path', { d: 'M19 2l.9 2.6L22.5 5.5l-2.6.9L19 9l-.9-2.6-2.6-.9 2.6-.9z' }), s('path', { d: 'M19 15l.7 2 2 .7-2 .7-.7 2-.7-2-2-.7 2-.7z' }));
}
const sendIcon = () => s('svg', { viewBox: '0 0 24 24', width: 18, height: 18, 'aria-hidden': 'true', fill: 'currentColor' }, s('path', { d: 'M3.4 20.4l17.4-7.6a.9.9 0 000-1.6L3.4 3.6a.9.9 0 00-1.3 1l1.9 6.2 9 1.2-9 1.2-1.9 6.2a.9.9 0 001.3 1z' }));

function rich(text) {
  const frag = document.createDocumentFragment();
  String(text || '').split('\n').forEach((line, i) => {
    if (i) frag.append(h('br'));
    line.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).forEach((part) => {
      if (/^\*\*[^*]+\*\*$/.test(part)) frag.append(h('b', {}, part.slice(2, -2)));
      else if (/^`[^`]+`$/.test(part)) frag.append(h('code', {}, part.slice(1, -1)));
      else if (part) frag.append(part);
    });
  });
  return frag;
}

export function mountForgeAI(ctx) {
  const sess = sessions[ctx.wid] || (sessions[ctx.wid] = { msgs: [], open: false, lang: 'hinglish' });
  if (!sess.msgs.length) sess.msgs.push({ role: 'bot', kind: 'greet', text: GREETING });
  const L = () => T[sess.lang] || T.hinglish;
  let busy = false;

  // ------------------------------------------------------------------ DOM
  const fab = h('button', { class: 'forge-fab', type: 'button', 'aria-label': 'Open Forge AI chat', onclick: () => setOpen(true) }, sparkle(18), h('span', {}, 'Forge AI'));
  const list = h('div', { class: 'forge-list', role: 'log', 'aria-live': 'polite', 'aria-label': 'Forge AI conversation' });
  const input = h('textarea', { class: 'forge-text', rows: '1', maxlength: '4000', placeholder: 'Workflow bolo… (Enter = bhejo, Shift+Enter = nayi line)', 'aria-label': 'Message for Forge AI', oninput: autosize,
    onkeydown: (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } } });
  const sendBtn = h('button', { class: 'forge-send', type: 'submit', 'aria-label': 'Send message', title: 'Send' }, sendIcon());
  const form = h('form', { class: 'forge-input', onsubmit: (e) => { e.preventDefault(); submit(); } }, input, sendBtn);
  const settings = h('div', { class: 'forge-settings', hidden: true });
  const gear = h('button', { class: 'icon-btn', type: 'button', title: 'AI credential and model', 'aria-label': 'Forge AI settings', 'aria-expanded': 'false', onclick: toggleSettings }, '⚙');
  const closeBtn = h('button', { class: 'icon-btn', type: 'button', title: 'Close', 'aria-label': 'Close Forge AI', onclick: () => setOpen(false) }, '✕');
  const panel = h('aside', { class: 'forge-panel', 'aria-label': 'Forge AI chat' },
    h('div', { class: 'forge-head' }, h('span', { class: 'forge-badge' }, sparkle(16)), h('div', { class: 'forge-title' }, h('b', {}, 'Forge AI'), h('small', {}, 'Builds workflows on your canvas')), h('span', { class: 'spacer' }), gear, closeBtn),
    settings, list, form);
  panel.addEventListener('keydown', (e) => {          // the editor has global shortcuts (Del, Ctrl+Enter = Run): never let chat typing reach them
    e.stopPropagation();
    if (e.key === 'Escape' && !document.querySelector('.modal-back')) setOpen(false);
  });
  ctx.wrap.append(fab);
  ctx.wrap.classList.add('has-forge');
  ctx.el.querySelector('.ed-main').append(panel);

  function autosize() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 140) + 'px'; }
  function setOpen(v) {
    sess.open = v;
    panel.classList.toggle('open', v);
    fab.style.display = v ? 'none' : '';
    if (v) { render(); setTimeout(() => input.focus(), 30); } else fab.focus({ preventScroll: true });
  }
  function setBusy(v) { busy = v; input.disabled = v; sendBtn.disabled = v; form.classList.toggle('busy', v); if (!v && sess.open) input.focus(); }

  // ------------------------------------------------------------------ live checks on the canvas
  const defOf = (n) => ctx.DEFS[n.type] || {};
  const credLabel = (types) => (ctx.getCreds().find((c) => types.includes(c.type)) || {}).typeLabel || types.join(' / ');
  function pendingList() {
    const out = [], missingCred = {};
    for (const n of ctx.S.nodes) {
      const d = defOf(n);
      if (d.credential && d.cred_required && !n.credentialId) (missingCred[d.credential.join('/')] = missingCred[d.credential.join('/')] || []).push(n.name || d.label);
      for (const f of USER_FIELDS[n.type] || []) if (!String((n.params || {})[f] ?? '').trim()) out.push(`${n.name || d.label}: "${((d.fields || []).find((x) => x.name === f) || {}).label || f}"`);
    }
    Object.entries(missingCred).forEach(([k, ns]) => out.unshift(`${credLabel(k.split('/'))} credential: ${ns.join(', ')}`));
    return out;
  }
  const needDone = (need) => (need.kind === 'credential'
    ? ctx.S.nodes.filter((n) => need.nodeIds.includes(n.id)).every((n) => n.credentialId)
    : !!String(((ctx.S.nodes.find((n) => n.id === need.nodeId) || { params: { [need.field]: 'x' } }).params || {})[need.field] ?? '').trim());

  // ------------------------------------------------------------------ rendering
  function render() {
    clear(list);
    const hasUser = sess.msgs.some((m) => m.role === 'user');
    sess.msgs.forEach((m) => list.append(bubble(m)));
    if (!hasUser) list.append(h('div', { class: 'forge-examples' }, EXAMPLES.map((t) => h('button', { class: 'forge-chip', type: 'button', onclick: () => submit(t) }, t))));
    list.scrollTop = list.scrollHeight;
  }

  function bubble(m) {
    if (m.role === 'user') return h('div', { class: 'forge-msg user' }, h('div', { class: 'forge-bub' }, m.text));
    const body = [];
    if (m.kind === 'loading') body.push(h('div', { class: 'forge-dots', 'aria-hidden': 'true' }, h('i'), h('i'), h('i')), h('span', {}, m.text));
    else body.push(h('div', {}, rich(m.text)));
    if (m.kind === 'build') body.push(...buildExtras(m));
    if (m.kind === 'confirm' && m.state === 'pending') {
      body.push(h('div', { class: 'forge-actions' },
        h('button', { class: 'btn small primary', type: 'button', onclick: () => { m.state = 'done'; applyResult(m.res); } }, L().replace),
        h('button', { class: 'btn small', type: 'button', onclick: () => { m.state = 'done'; sess.msgs.push({ role: 'bot', kind: 'text', text: L().kept }); render(); } }, L().keep)));
    }
    if (m.kind === 'error') {
      if (m.errors && m.errors.length) body.push(h('ul', { class: 'forge-errs' }, m.errors.map((e) => h('li', {}, e))));
      if (m.retry) body.push(h('div', { class: 'forge-actions' }, h('button', { class: 'btn small', type: 'button', disabled: busy, onclick: () => retry(m) }, L().retry)));
    }
    if (m.kind === 'noai') body.push(h('div', { class: 'forge-actions' }, h('button', { class: 'btn small primary', type: 'button', onclick: () => addAiCredential(m) }, L().noai)));
    if (m.kind === 'runok' && m.execId) body.push(h('div', { class: 'forge-actions' }, h('a', { class: 'btn small', href: '#/executions/' + m.execId }, L().open + ' →')));
    return h('div', { class: 'forge-msg bot' + (m.kind === 'error' ? ' err' : '') + (m.kind === 'loading' ? ' loading' : '') }, h('span', { class: 'forge-av', 'aria-hidden': 'true' }, sparkle(12)), h('div', { class: 'forge-bub' }, body));
  }

  function buildExtras(m) {
    const r = m.res, out = [];
    out.push(h('ol', { class: 'forge-flow', 'aria-label': 'Nodes on the canvas' }, r.summary.map((n) =>
      h('li', {}, h('span', { class: 'forge-node' }, h('span', { class: 'forge-ico', 'aria-hidden': 'true' }, n.icon), h('span', {}, h('b', {}, n.name), h('small', {}, n.label + (n.cred ? ' · ' + n.cred : ''))))))));
    const needs = (r.needs || []).filter((x) => !needDone(x));
    if (needs.length) {
      out.push(h('div', { class: 'forge-need-box' }, h('div', { class: 'forge-sub' }, L().needs), needs.map((nd) => h('div', { class: 'forge-need' }, h('span', {}, nd.message),
        nd.kind === 'credential' ? h('button', { class: 'btn small primary', type: 'button', onclick: () => addCredential(nd) }, L().addCred(nd.label)) : null))));
    }
    if ((r.questions || []).length) out.push(h('div', { class: 'forge-q' }, h('div', { class: 'forge-sub' }, L().questions), r.questions.map((q) => h('div', {}, '• ' + q))));
    (r.notes || []).forEach((t) => out.push(h('div', { class: 'forge-note' }, t)));
    out.push(h('div', { class: 'forge-actions' },
      h('button', { class: 'btn small primary', type: 'button', disabled: m.actions !== 'open' || ctx.isRunning(), onclick: () => testRun(m) }, '▶ Test Run karo'),
      h('button', { class: 'btn small', type: 'button', disabled: m.actions !== 'open', onclick: () => editMyself(m) }, 'Khud edit karunga')));
    return out;
  }

  // ------------------------------------------------------------------ actions
  function push(m) { sess.msgs.push({ role: 'bot', ...m }); render(); }
  function applyResult(res) {
    sess.msgs.forEach((x) => { if (x.kind === 'build') x.actions = 'used'; });          // only the newest build keeps live buttons
    ctx.applyGraph(res.nodes, res.edges, res.name);
    sess.msgs.push({ role: 'bot', kind: 'build', text: res.reply, res: { summary: res.summary, needs: res.needs, notes: res.notes, questions: res.questions }, actions: 'open' });
    render();
  }
  async function submit(text) {
    const t = String(text ?? input.value).trim();
    if (!t || busy) return;
    input.value = ''; autosize();
    const recent = [t, ...sess.msgs.filter((m) => m.role === 'user').slice(-4).reverse().map((m) => m.text)];
    sess.lang = recent.map(detectLang).find((l) => l !== 'en') || 'en';                 // sticky, same rule as the backend
    sess.msgs.push({ role: 'user', text: t });
    await ask(t);
  }
  const historyForApi = (text) => {
    const hs = sess.msgs.filter((m) => m.role === 'user' || ['text', 'build', 'greet'].includes(m.kind)).slice(-9).map((m) => ({ role: m.role === 'user' ? 'user' : 'assistant', content: m.text }));
    if (hs.length && hs[hs.length - 1].role === 'user' && hs[hs.length - 1].content === text) hs.pop();         // the request itself is sent separately
    return hs.slice(-8);
  };
  async function ask(text) {
    setBusy(true);
    const history = historyForApi(text);
    const loading = { role: 'bot', kind: 'loading', text: L().loading };
    sess.msgs.push(loading); render();
    const pref = prefGet();
    let res;
    try {
      res = await api('POST', '/forge-ai/chat', { message: text, history, nodes: ctx.S.nodes, edges: ctx.S.edges, name: ctx.S.name, credentialId: pref.credentialId || undefined, model: pref.model || undefined });
    } catch (e) { res = { action: 'error', reply: e.message, errors: [] }; }
    sess.msgs.splice(sess.msgs.indexOf(loading), 1);
    try {
      if (res.lang) sess.lang = res.lang;
      if (res.action === 'build' || res.action === 'edit') {
        if (res.replace) sess.msgs.push({ role: 'bot', kind: 'confirm', text: L().replaceQ, res, state: 'pending' });
        else applyResult(res);
      } else if (res.action === 'ask' || res.action === 'chat') sess.msgs.push({ role: 'bot', kind: 'text', text: res.reply + ((res.questions || []).length ? '\n' + res.questions.map((q) => '• ' + q).join('\n') : '') });
      else if (res.action === 'need_ai_credential') sess.msgs.push({ role: 'bot', kind: 'noai', text: res.reply, retry: text });
      else sess.msgs.push({ role: 'bot', kind: 'error', text: res.reply || 'Something went wrong.', errors: res.errors || [], retry: text });
    } catch (e) {                                          // never let a bad response break the editor
      sess.msgs.push({ role: 'bot', kind: 'error', text: 'Could not apply the result: ' + e.message, retry: text });
    }
    setBusy(false); render();
  }
  function retry(m) { if (busy) return; m.retry && ask(m.retry); }
  function addAiCredential(m) {
    openCredentialModal({ types: AI_TYPES, onSaved: (c) => { if (!c) return; ctx.getCreds().push(c); m.kind = 'text'; render(); if (m.retry) ask(m.retry); } });
  }
  function addCredential(need) {
    openCredentialModal({ types: need.types, onSaved: (c) => {
      if (!c) return;
      ctx.getCreds().push(c);
      ctx.setNodeCredential(need.nodeIds, c.id);
      sess.msgs.push({ role: 'bot', kind: 'text', text: L().credDone(need.label) });
      render();
    } });
  }
  function editMyself(m) {
    m.actions = 'used';
    sess.msgs.push({ role: 'bot', kind: 'text', text: L().own });
    render();
    setOpen(false);
  }
  async function testRun(m) {
    if (ctx.isRunning()) { toast(L().already, 'info'); return; }
    const left = pendingList();
    if (left.length) { push({ kind: 'text', text: L().first + '\n' + left.map((x) => '• ' + x).join('\n') }); return; }
    const loading = { role: 'bot', kind: 'loading', text: L().testing };
    sess.msgs.push(loading); render();
    let meta;
    try { meta = await ctx.runTest(); } catch (e) { meta = { status: 'error', error: e.message }; }
    sess.msgs.splice(sess.msgs.indexOf(loading), 1);
    if (meta.status === 'success') sess.msgs.push({ role: 'bot', kind: 'runok', text: L().ok(dur(meta.started, meta.finished)), execId: meta.id });
    else if (meta.status === 'waiting') sess.msgs.push({ role: 'bot', kind: 'runok', text: L().wait, execId: meta.id });
    else sess.msgs.push({ role: 'bot', kind: 'error', text: L().bad(meta.error || meta.status || 'unknown error'), execId: meta.id });
    render();
  }

  // ------------------------------------------------------------------ settings (which AI credential + model Forge AI thinks with)
  function toggleSettings() {
    const open = settings.hidden;
    settings.hidden = !open;
    gear.setAttribute('aria-expanded', String(open));
    if (open) drawSettings();
  }
  function drawSettings() {
    clear(settings);
    const ai = ctx.getCreds().filter((c) => AI_TYPES.includes(c.type));
    const pref = prefGet();
    if (!ai.length) { settings.append(h('p', { class: 'help' }, 'Forge AI thinks with one of your own AI credentials (Groq, OpenAI, Gemini, Anthropic...). None saved yet.'), h('button', { class: 'btn small primary', type: 'button', onclick: () => addAiCredential({}) }, L().noai)); return; }
    const credSel = h('select', { class: 'inp', 'aria-label': 'AI credential', onchange: () => { prefSet({ credentialId: credSel.value, model: '' }); drawSettings(); } },
      h('option', { value: '' }, 'Automatic (first AI credential)'), ai.map((c) => h('option', { value: c.id, selected: pref.credentialId === c.id }, `${c.name} (${c.typeLabel})`)));
    const modelBox = h('div', {}, h('small', { class: 'help' }, 'Loading models…'));
    settings.append(h('label', { class: 'forge-lbl' }, 'AI credential', credSel), h('label', { class: 'forge-lbl' }, 'Model', modelBox));
    const id = pref.credentialId || ai[0].id;
    api('GET', `/credentials/${id}/models`).then((r) => {
      const cur = prefGet().model || '';
      const sel = h('select', { class: 'inp', 'aria-label': 'Model', onchange: () => prefSet({ credentialId: credSel.value, model: sel.value }) },
        h('option', { value: '' }, 'Provider default'), (cur && !r.models.includes(cur) ? [cur] : []).concat(r.models).map((m) => h('option', { value: m, selected: m === cur }, m)));
      clear(modelBox).append(sel);
    }).catch(() => {
      const t = h('input', { class: 'inp', value: prefGet().model || '', placeholder: 'model name (optional)', 'aria-label': 'Model', oninput: () => prefSet({ credentialId: credSel.value, model: t.value.trim() }) });
      clear(modelBox).append(t, h('small', { class: 'help' }, 'Could not load the model list, type a model name or leave empty.'));
    });
  }

  render();
  if (sess.open) setOpen(true);
  return () => { fab.remove(); panel.remove(); ctx.wrap.classList.remove('has-forge'); };
}
