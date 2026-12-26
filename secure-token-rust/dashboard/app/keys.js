// @ts-check
import { app, get, post, put, del, query, isAdmin, project, checkBase, explain } from './api.js';
import { h, live, panel, heading, table, form, dialog, confirm, button, id, tabs, empty, note, copy, code, when, tag, number, checks, field } from './ui.js';

/** @param {string[]} path */
export default ([section]) => [
  heading('Keys and IDE setup', 'Everyone uses their own key. Sharing one would merge two people’s identity, limits and usage.'),
  tabs([['#/keys', 'Keys'], ['#/keys/setup', 'IDE setup'], ['#/keys/check', 'Connection check']], '#/keys' + (section ? '/' + section : '')),
  section === 'setup' ? setup() : section === 'check' ? check() : keys(),
];

/** @param {{id: string, key: string}} made @param {string} [forWhom] */
function reveal(made, forWhom) {
  if (!forWhom) app.secret = made;
  dialog(forWhom ? `New key for ${forWhom}` : 'Your new key', close => [
    h('p', null, 'Copy it now. It is shown once and cannot be recovered. Only its hash is stored.'), h('div', { class: 'secret' }, made.key),
    h('div', { class: 'actions' }, h('button', { class: 'main', type: 'button', onclick: () => copy(made.key, 'Key copied') }, 'Copy key'), forWhom ? null : h('a', { class: 'button', href: '#/keys/setup', onclick: close }, 'Set up an IDE with it')),
    forWhom ? h('p', { class: 'muted' }, 'Send it to them privately.') : null]);
}

function keys() {
  let all = false;
  const view = live(async () => {
    const rows = await get('/api/keys' + query({ all: all || null }));
    const people = isAdmin() ? (await get('/api/members')).filter(p => p.active) : [];
    const make = () => dialog('Create a key', close => form([
      { name: 'label', label: 'Label', required: true, limit: 80, hint: 'Where you will use it, such as Work laptop.' },
      ...(isAdmin() ? [/** @type {any} */ ({ name: 'user', label: 'Owner', type: 'select', value: app.me.user.id, options: people.map(p => [p.id, p.name]) })] : []),
    ], 'Create key', async v => {
      const owner = v.user || app.me.user.id;
      const made = await post('/api/keys', { label: v.label, user_id: owner });
      close(); reveal(made, owner === app.me.user.id ? undefined : people.find(p => p.id === owner)?.name); view.refresh();
    }, { cancel: close }));
    const revoke = k => confirm('Revoke this key?', `${k.label || 'Unlabelled key'} stops working now in every IDE and browser that uses it.${k.current ? ' You signed in with this key, so you will be signed out.' : ''}`, 'Revoke key', async () => { await del('/api/keys/' + k.id); view.refresh(); });
    const rotate = k => confirm('Replace this key?', `A new key is created first. The old one keeps working until you revoke it, so you can update the IDE without an interruption.`, 'Create replacement', async () => { const made = await post('/api/keys', { label: `${(k.label || 'Key').slice(0, 66)} replacement` }); setTimeout(() => reveal(made)); view.refresh(); });
    const edit = k => dialog('Edit key', close => form([{ name: 'label', label: 'Label', value: k.label || '', required: true, limit: 80 },
      ...(isAdmin() ? [/** @type {any} */ ({ name: 'rpm', label: 'Requests per minute', type: 'number', min: 1, max: 100000, value: k.rpm })] : [])], 'Save key', async v => { await put('/api/keys/' + k.id, { label: v.label, ...(v.rpm ? { rpm: v.rpm } : {}) }); close(); view.refresh(); }, { cancel: close }));
    return panel(all ? 'Keys of everyone' : 'Your keys', table([
      { label: 'Label', cell: k => [k.label || h('span', { class: 'muted' }, 'No label'), k.current ? h('div', { class: 'muted small' }, 'This browser session') : null] },
      ...(all ? [{ label: 'Owner', cell: k => k.user }] : []), { label: 'State', cell: k => (k.revoked_at ? tag('', 'Revoked') : tag('active')) },
      { label: 'Requests per minute', num: true, cell: k => k.rpm }, { label: 'Created', cell: k => when(k.created_at) }, { label: 'Last model request', cell: k => (k.last_used ? when(k.last_used) : 'Never') },
      { label: 'Key ID', cell: k => id(k.id, 'Key ID') },
      { label: 'Actions', cell: k => (k.revoked_at ? null : h('div', { class: 'actions' }, button('Edit', () => edit(k), 'link'), k.user_id === app.me.user.id ? button('Replace', () => rotate(k), 'link') : null, button('Revoke', () => revoke(k), 'link'))) },
    ], rows, { caption: 'Keys' }), { actions: [isAdmin() ? button(all ? 'Show only mine' : 'Show everyone', () => { all = !all; view.refresh(); }) : null, button('Create key', make, 'main')] });
  });
  return view;
}

const bases = () => {
  const here = /^(127\.0\.0\.1|localhost)$/.test(location.hostname);
  const remote = app.me.deployment.public_url;
  return [...(remote ? [{ value: remote + '/v1', label: 'Another device, through Tailscale' }] : here ? [] : [{ value: location.origin + '/v1', label: 'This address' }]),
    ...(here ? [{ value: location.origin + '/v1', label: 'This computer' }] : [])];
};

const scopeHeaders = p => ({ 'x-team-id': p.teams.find(t => t.id === app.team)?.id || p.team_id, 'x-project-id': p.id });
const needProject = () => empty(app.me.projects.some(p => p.access) ? 'Choose a project at the top of the page. The IDE headers depend on it.' : 'You need project access before you can set up an IDE. Ask an administrator to add you to a project.');

function setup() {
  const p = project();
  if (!p) return needProject();
  return live(async () => {
    const models = (await get('/api/models')).filter(m => m.enabled);
    if (!models.length) return empty(isAdmin() ? 'No model is registered yet.' : 'No model is available. Ask an administrator to register one.', isAdmin() ? h('a', { class: 'button', href: '#/models' }, 'Register a model') : null);
    const limits = await get('/api/limits' + query({ project: p.id }));
    const out = h('div', { class: 'form' });
    const session = 'ide-' + crypto.getRandomValues(new Uint32Array(1))[0].toString(36);
    const addresses = bases();
    const picker = h('div', { class: 'row' },
      field({ name: 'base', label: 'Where the IDE runs', type: 'select', options: addresses.map(b => [b.value, b.label]), onchange: () => draw() }),
      field({ name: 'alias', label: 'Model', type: 'select', options: [...new Set(models.map(m => m.alias))].map(a => [a, a]), onchange: () => draw() }));
    const read = name => picker.querySelector(`[name=${name}]`).value;
    const draw = async () => {
      const base = read('base'), alias = read('alias'), model = models.find(m => m.alias === alias);
      const headers = { ...scopeHeaders(p), 'x-session-id': session };
      const body = JSON.stringify({ model: alias, max_tokens: 32, messages: [{ role: 'user', content: 'Reply with the word ready.' }] });
      const row = (label, value, what) => ({ label, value, what });
      const context = h('span', { class: 'muted' }, 'Asking the model server');
      out.replaceChildren(
        panel('Cline settings', [
          h('p', null, 'In Cline, choose the API provider “OpenAI Compatible” and fill in these fields. Add only these headers and leave no empty header row.'),
          table([{ label: 'Field', cell: r => r.label }, { label: 'Value', cell: r => h('span', { class: 'mono' }, r.value) }, { label: '', cell: r => (r.what ? h('button', { type: 'button', class: 'link', onclick: () => copy(r.what, `${r.label} copied`) }, 'Copy') : null) }], [
            row('Base URL', base, base), row('API key', app.secret ? 'The key you just created (held in this tab only)' : 'Your personal key', app.secret?.key), row('Model ID', alias, alias),
            ...Object.entries(headers).map(([k, v]) => row(`Header ${k}`, v, v)), row('Context window', context, null)], { caption: 'Cline fields' }),
          app.secret ? h('div', { class: 'actions' }, button('Clear the key from this tab', () => { app.secret = null; draw(); })) : h('p', { class: 'muted small' }, 'A saved key cannot be shown again. ', h('a', { href: '#/keys' }, 'Create a new key'), ' if you no longer have it.'),
          h('div', { class: 'actions' }, h('button', { type: 'button', onclick: () => copy(JSON.stringify({ provider: 'openai-compatible', baseUrl: base, modelId: alias, headers }, null, 2), 'Settings copied without the key') }, 'Copy all settings without the key'), h('a', { class: 'button', href: '#/keys/check' }, 'Check the connection')),
        ]),
        panel('From a terminal', [
          h('p', { class: 'muted' }, 'Each example asks for the key, so it does not end up in your shell history.'),
          h('h3', null, 'Windows PowerShell 5.1 or PowerShell 7'),
          code([`$secure = Read-Host 'Secure-Token key' -AsSecureString`, `$key = [System.Net.NetworkCredential]::new('', $secure).Password`,
            `[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12`,
            `$headers = @{`, `  Authorization = "Bearer $key"`, ...Object.entries(headers).map(([k, v]) => `  '${k}' = '${v}'`), `}`, `$body = '${body}'`,
            `Invoke-RestMethod '${base}/chat/completions' -Method Post -Headers $headers -ContentType 'application/json' -Body $body`, `Remove-Variable key, secure, headers`].join('\n')),
          h('h3', null, 'macOS or Linux'),
          code([`read -rs ST_KEY`, `printf 'header = "Authorization: Bearer %s"' "$ST_KEY" | curl -sS -K - '${base}/chat/completions' \\`, `  -H 'Content-Type: application/json' \\`,
            ...Object.entries(headers).map(([k, v]) => `  -H '${k}: ${v}' \\`), `  -d '${body}'`, `unset ST_KEY`].join('\n'))]),
        panel('What you can do with it', [checks([
          { check: `Your role is ${app.me.user.role.replace('org_admin', 'administrator')}, with access to ${p.name}`, ok: true },
          { check: `Your wallet has ${number(limits.available)} tokens available`, ok: limits.available > 0, detail: limits.available > 0 ? null : 'Requests are refused with status 402 until an administrator adds simulated tokens.' },
          { check: `Up to ${number(limits.key_rpm)} requests a minute with the key you signed in with`, ok: true }]),
        h('p', { class: 'muted small' }, 'To be able to get tokens back when the AI fails, start ', h('a', { href: '#/work' }, 'Protected work'), ' before you ask it. No extra headers are needed. An ordinary chat is not covered and cannot be claimed later.')]));
      const probe = await post(`/api/models/${model.server_id}/${encodeURIComponent(alias)}/probe`).catch(() => null);
      const seen = probe?.context.loaded || probe?.context.configured;
      context.classList.remove('muted');
      context.textContent = seen ? `${number(seen)} tokens. Set Cline to this value. A larger number in Cline does not enlarge the model.`
        : probe?.reachable ? 'The server does not report its runtime limit until the model is loaded. Send one request, then look again.' : 'The model server did not answer, so its limit is unknown.';
    };
    draw();
    return [panel('Connection', [addresses.length ? picker : note('warn', 'No address is known.'),
      app.me.deployment.public_url || !/^(127\.0\.0\.1|localhost)$/.test(location.hostname) ? null : note('', 'To set up another device, open this console through its Tailscale address, or set ST_PUBLIC_URL on the API.')]), out];
  });
}

function check() {
  const p = project();
  if (!p) return needProject();
  const results = h('ul', { class: 'checks' });
  const address = form([{ name: 'base', label: 'Base URL from your IDE', required: true, hint: 'Paste it exactly as you entered it.', check: v => { const r = checkBase(v); return r.ok ? null : r.problem; } }], 'Check the address', v => {
    const r = /** @type {any} */ (checkBase(v.base));
    address.after(note('good', `The form of ${r.base} is right. The IDE will call ${r.base}/chat/completions.`));
    setTimeout(() => address.nextSibling?.remove(), 8000);
  });
  return live(async () => {
    const models = (await get('/api/models')).filter(m => m.enabled);
    const run = form([
      { name: 'key', label: 'Key to test', type: 'password', value: app.secret?.key || '', required: true, hint: 'Used for this check only. It stays in this tab and is never saved.', check: v => (/^sk-st-[0-9a-f]{64}$/.test(v) ? null : 'A key is sk-st- followed by 64 characters, without quotes or spaces.') },
      { name: 'alias', label: 'Model', type: 'select', options: [...new Set(models.map(m => m.alias))].map(a => [a, a]) },
      { name: 'spend', label: 'Also run three short model requests.', type: 'checkbox', value: true, hint: 'They use a small number of tokens from the wallet of this key.' },
    ], 'Run the check', v => diagnose(v, p, results));
    return h('div', { class: 'cols' }, panel('Check this gateway', [h('p', { class: 'muted' }, `Tests ${location.origin} from this browser, for ${p.name}. Each layer is tested by itself, because a working model list does not prove project access.`), run, results]),
      panel('Check an address you typed', address));
  });
}

/** @param {any} v @param {any} p @param {HTMLElement} list */
async function diagnose(v, p, list) {
  list.replaceChildren();
  const headers = { Authorization: `Bearer ${v.key}`, 'Content-Type': 'application/json' };
  const scoped = { ...headers, ...scopeHeaders(p), 'x-session-id': 'connection-check' };
  const call = async (path, options = {}) => {
    const started = performance.now();
    const response = await fetch(path, { credentials: 'omit', cache: 'no-store', ...options });
    const text = await response.text();
    let body = null;
    try { body = JSON.parse(text); } catch { /* streams and empty replies */ }
    return { status: response.status, ok: response.ok, text, body, id: response.headers.get('x-request-id'), type: response.headers.get('content-type') || '', ms: Math.round(performance.now() - started) };
  };
  const why = r => `Status ${r.status}. ${explain(r.status, r.body?.error?.message)}`;
  const add = (tone, title, detail) => list.append(h('li', { class: tone }, h('span', { class: 'mark' }, { good: '✓', warn: '!', bad: '✕' }[tone]), h('div', null, title, h('div', { class: 'muted small' }, detail))));
  const chat = extra => call('/v1/chat/completions', { method: 'POST', headers: scoped, body: JSON.stringify({ model: v.alias, max_tokens: 24, messages: [{ role: 'user', content: 'Reply with the word ready.' }], ...extra }) });

  const health = await call('/health/ready').catch(() => null);
  if (!health) return add('bad', 'Gateway reachable', 'No answer from this address.');
  add(health.ok ? 'good' : 'bad', 'Gateway and its database are ready', health.ok ? `Answered in ${health.ms} ms.` : why(health));
  const known = await call('/v1/models', { headers });
  if (!known.ok) return add('bad', 'Key accepted', why(known));
  add('good', 'Key accepted', 'The key is active.');
  const found = known.body.data.some(m => m.id === v.alias);
  add(found ? 'good' : 'bad', 'Model alias is available', found ? v.alias : `${v.alias} is not in the model list.`);
  const scope = await call('/api/scope', { headers: scoped });
  add(scope.ok ? 'good' : 'bad', 'Team and project headers match', scope.ok ? `${p.team}: ${p.name}. The IDs are in the right order.` : scope.status === 404 ? 'Status 404. The owner of this key is not a member of the project, or the project ID is wrong.' : why(scope));
  if (!scope.ok) return;
  const limits = await call(`/api/limits?project=${p.id}&amount=400`, { headers });
  const stop = limits.body?.checks?.find(c => !c.fits);
  add(stop ? 'bad' : 'good', 'A small request fits the limits', stop ? `${{ wallet: 'The wallet', user_daily: 'Your daily limit', organization_daily: 'The organization’s daily limit', project_daily: 'The project’s daily budget' }[stop.id]} would refuse it with status ${stop.status}.` : `${number(limits.body?.available)} tokens available.`);
  if (scope.body.memory) {
    const search = await call(`/api/projects/${p.id}/memory/search`, { method: 'POST', headers, body: JSON.stringify({ collection: 'context', query: 'connection check', limit: 1 }) });
    add(search.ok ? 'good' : 'warn', 'Project memory answers', search.ok ? `Searched in ${search.ms} ms. ${search.body.matches.length ? 'Records are available.' : 'No matching records yet.'}` : `${why(search)} Model requests still work, but without project context.`);
  } else add('warn', 'Project memory answers', 'Memory is not configured on this gateway.');
  if (!v.spend || stop || !found) return;
  const plain = await chat({});
  const used = plain.body?.usage;
  add(plain.ok ? 'good' : 'bad', 'Ordinary generation', plain.ok ? `${plain.ms} ms, ${number(used?.total_tokens)} tokens. Request ${plain.id?.slice(0, 8)}.` : why(plain));
  if (!plain.ok) return;
  const stream = await chat({ stream: true });
  const ended = stream.text.includes('data: [DONE]');
  add(stream.ok && ended ? 'good' : 'bad', 'Streaming', stream.ok ? (ended ? `The stream finished in ${stream.ms} ms.` : 'The stream started but did not finish.') : why(stream));
  const tool = await chat({ max_tokens: 64, messages: [{ role: 'user', content: 'Use the read_file tool to open README.md.' }], tools: [{ type: 'function', function: { name: 'read_file', description: 'Read a file', parameters: { type: 'object', properties: { path: { type: 'string' } }, required: ['path'] } } }] });
  const called = tool.body?.choices?.[0]?.message?.tool_calls?.length;
  add(tool.ok ? (called ? 'good' : 'warn') : 'bad', 'Tool calls', tool.ok ? (called ? 'The model returned a structured tool call.' : 'The gateway accepted the tools, but the model answered in plain text. Editing files from the IDE may be unreliable with this model.') : why(tool));
  add('warn', 'File edits and tests', 'Not covered here. Only the IDE can show that it edits files and runs commands on that device.');
}
