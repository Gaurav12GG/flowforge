import { h, api, modal, toast, state, clear, copy } from './lib.js';

// Card catalogue for the “New credential” picker (same cards / order as the original AgentForge picker).
// `type` = backend credential type, `preset` = values pre-filled for that card, `hide` = fields not shown for it.
const CARDS = [
  { key: 'groq', icon: '⚡', label: 'Groq API', cat: 'AI', type: 'openai', preset: { provider: 'groq' }, hide: ['provider', 'baseUrl'] },
  { key: 'openai', icon: '🤖', label: 'OpenAI API', cat: 'AI', type: 'openai', preset: { provider: 'openai' }, hide: ['provider', 'baseUrl'] },
  { key: 'anthropic', icon: '🧠', label: 'Anthropic (Claude) API', cat: 'AI', type: 'anthropic' },
  { key: 'gemini', icon: '✨', label: 'Google Gemini API', cat: 'AI', type: 'openai', preset: { provider: 'gemini' }, hide: ['provider', 'baseUrl'] },
  { key: 'ollama', icon: '🦙', label: 'Ollama (local)', cat: 'AI', type: 'openai', preset: { provider: 'ollama' }, hide: ['provider'] },
  { key: 'openai_other', icon: '🔌', label: 'Other AI (OpenAI-compatible)', cat: 'AI', type: 'openai', preset: { provider: 'openrouter' } },
  { key: 'smtp', icon: '✉️', label: 'Email (SMTP)', cat: 'Email', type: 'smtp' },
  { key: 'imap', icon: '📥', label: 'Email (IMAP read)', cat: 'Email', type: 'imap' },
  { key: 'google', icon: '📅', label: 'Google (OAuth)', cat: 'Google', type: 'google_oauth2' },
  { key: 'whatsapp', icon: '💬', label: 'WhatsApp Business Cloud', cat: 'Messaging', type: 'whatsapp' },
  { key: 'telegram', icon: '✈️', label: 'Telegram Bot', cat: 'Messaging', type: 'telegram' },
  { key: 'slack', icon: '🟪', label: 'Slack Webhook', cat: 'Messaging', type: 'slack_webhook' },
  { key: 'discord', icon: '🎮', label: 'Discord Webhook', cat: 'Messaging', type: 'discord_webhook' },
  { key: 'http_bearer', icon: '🔑', label: 'HTTP Bearer Token', cat: 'Generic', type: 'http_bearer' },
  { key: 'http_header', icon: '🔐', label: 'HTTP Header Auth', cat: 'Generic', type: 'http_header' },
  { key: 'http_basic', icon: '🪪', label: 'HTTP Basic Auth', cat: 'Generic', type: 'http_basic' },
  { key: 'oauth2', icon: '🛂', label: 'OAuth2 (any provider)', cat: 'Generic', type: 'oauth2_generic' },
];

// Card-grid picker. `types` limits the cards to the credential types a node accepts (null = all).
function pickCard({ types, onPick }) {
  const list = CARDS.filter((c) => state.meta.credentialTypes[c.type] && (!types || types.includes(c.type)));
  if (list.length === 1) return onPick(list[0]);     // only one possible kind → go straight to its form
  const close = modal({
    title: 'New credential', wide: true,
    body: h('div', { class: 'cred-grid' }, list.map((c) =>
      h('button', { class: 'cred-card', type: 'button', onclick: () => { close(); onPick(c); } },
        h('span', { class: 'cc-ico' }, c.icon), h('b', {}, c.label), h('small', {}, c.cat)))),
  });
}

// Create / edit a credential. `types` limits which credential types can be chosen (null = all).
// OAuth types (Google…) get a “Save & connect” button that sends the browser through the provider's consent screen.
export async function openCredentialModal({ types = null, cred = null, card = null, onSaved }) {
  if (!cred && !card) return pickCard({ types, onPick: (c) => openCredentialModal({ types, card: c, onSaved }) });
  const all = state.meta.credentialTypes;
  const type = cred ? cred.type : card.type;
  const hidden = !cred && card && card.hide ? card.hide : [];
  const existing = cred ? await api('GET', '/credentials/' + cred.id) : null;
  const values = existing ? { ...existing.values } : { ...((card && card.preset) || {}) };
  const nameInput = h('input', { class: 'inp', value: existing ? existing.name : '', placeholder: 'e.g. My Gmail' });
  const formBox = h('div', {}), oauthBox = h('div', {}), result = h('div', { class: 'test-result' });
  let closeModal = () => {};

  const draw = () => {
    clear(formBox); clear(oauthBox);
    const def = all[type];
    if (!existing && !nameInput.value) nameInput.value = card ? 'My ' + card.label : def.label.split(' (')[0] + ' account';
    def.fields.filter((f) => !hidden.includes(f.name)).forEach((f) => {
      if (values[f.name] === undefined || (f.type === 'select' && !values[f.name])) values[f.name] = f.default || (f.options || [''])[0] || '';
      const secretSaved = existing && (existing.secretsSet || []).includes(f.name);
      const input = f.type === 'select'
        ? h('select', { class: 'inp', onchange: (e) => { values[f.name] = e.target.value; } }, (f.options || []).map((o) => h('option', { value: o, selected: values[f.name] === o }, o)))
        : h('input', { class: 'inp', type: f.secret ? 'password' : 'text', value: values[f.name], autocomplete: 'off',
            placeholder: f.secret && secretSaved ? '•••••••• saved — leave blank to keep' : '', oninput: (e) => { values[f.name] = e.target.value; } });
      formBox.append(h('label', { class: 'field' }, h('span', { class: 'lbl' }, f.label), input, f.help ? h('small', { class: 'help' }, f.help) : null));
    });
    if (def.oauth) {
      const uri = state.meta.oauthRedirectUri;
      oauthBox.append(h('div', { class: 'urlbox' }, h('small', {}, 'Add this exact “Authorized redirect URI” to your OAuth client:'), h('code', {}, uri), h('button', { class: 'btn small', onclick: () => copy(uri) }, 'Copy')),
        existing ? h('p', { class: 'conn ' + (cred.connected ? 'ok' : 'no') }, cred.connected ? `✓ Connected${cred.connectedEmail ? ' as ' + cred.connectedEmail : ''}` : '● Not connected yet') : null);
    }
  };

  draw();

  const test = async () => {
    result.className = 'test-result'; result.textContent = 'Testing…';
    try {
      const r = await api('POST', '/credentials/test', { id: existing && existing.id, type, data: values });
      result.className = 'test-result ' + (r.ok ? 'ok' : 'bad'); result.textContent = r.message;
    } catch (e) { result.className = 'test-result bad'; result.textContent = e.message; }
  };
  const persist = async () => existing
    ? api('PUT', '/credentials/' + existing.id, { name: nameInput.value, data: values })
    : api('POST', '/credentials', { name: nameInput.value, type, data: values });
  const save = async (close) => {
    try { const saved = await persist(); toast('Credential saved', 'ok'); close(); onSaved && onSaved(saved); } catch (e) { toast(e.message, 'bad'); }
  };
  const saveAndConnect = async (close) => {
    try {
      const saved = await persist();
      const { url } = await api('GET', '/oauth/start?credentialId=' + saved.id);
      close(); location.href = url;                 // → Google consent screen → /api/oauth/callback → back to this app
    } catch (e) { toast(e.message, 'bad', 7000); }
  };
  const disconnect = async (close) => { await api('POST', `/oauth/${existing.id}/disconnect`); toast('Disconnected', 'ok'); close(); onSaved && onSaved(); };

  const body = h('div', {}, existing && existing.broken ? h('p', { class: 'conn no' }, '⚠ The saved secrets for this credential can’t be read (the server secret changed). Re-enter the API key / password below, check the other fields, and Save.') : null, h('label', { class: 'field' }, h('span', { class: 'lbl' }, 'Name'), nameInput), formBox, oauthBox, result,
    h('p', { class: 'help' }, '🔒 Secrets and tokens are encrypted on the server and are never shown again.'));
  const buttons = [];
  if (!existing && (!types || types.length > 1) && CARDS.filter((c) => all[c.type] && (!types || types.includes(c.type))).length > 1) buttons.push({ label: '← Back', onClick: (close) => { close(); openCredentialModal({ types, onSaved }); } });
  buttons.push({ label: 'Test connection', onClick: test });
  if (all[type].oauth) {
    if (existing && cred.connected) buttons.push({ label: 'Disconnect', kind: 'danger', onClick: disconnect });
    buttons.push({ label: 'Save', onClick: save }, { label: existing && cred.connected ? 'Save & reconnect' : 'Save & connect', kind: 'primary', onClick: saveAndConnect });
  } else buttons.push({ label: 'Save', kind: 'primary', onClick: save });
  closeModal = modal({ title: existing ? 'Edit credential' : 'New credential', body, buttons });
}
