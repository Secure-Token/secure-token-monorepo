// @ts-check
import { app, get, post, put, query, isAdmin } from './api.js';
import { h, live, panel, heading, table, form, dialog, button, tabs, empty, note, facts, figures, number, tag, when, clock, id, dayChart, days, field, checks, zone, copy } from './ui.js';

/** @param {string[]} path */
export default ([section, open]) => {
  if (section === 'requests' && open) return [request(open)];
  const items = /** @type {[string, string][]} */ ([['#/usage', 'Report'], ['#/usage/requests', 'Requests'], ['#/usage/limits', 'Limits and wallet'], ...(isAdmin() ? [['#/usage/funding', 'Funding and policy']] : [])]);
  return [heading('Usage and wallet', 'Tokens are simulated service credits. Nothing here is money.'), tabs(items, '#/usage' + (section ? '/' + section : '')),
    ...[section === 'requests' ? requests() : section === 'limits' ? limits() : section === 'funding' && isAdmin() ? funding() : report()].flat()];
};

const wide = () => isAdmin() || app.me.leads.length;
const REACH = { own: 'your own requests', led_teams: 'your requests and those in the teams you lead', organization: 'everyone in the organization' };
const day = offset => { const d = new Date(); d.setUTCDate(d.getUTCDate() + offset); return d.toISOString().slice(0, 10); };

function report() {
  const state = { scope: wide() ? 'permitted' : 'mine', group_by: 'day', from: day(-13), to: day(0), team: app.team, project: app.project };
  const bar = h('div', { class: 'filters' },
    wide() ? field({ name: 'scope', label: 'Whose requests', type: 'select', value: state.scope, options: [['permitted', isAdmin() ? 'Everyone' : 'Mine and my teams’'], ['mine', 'Only mine']], onchange: change }) : null,
    field({ name: 'group_by', label: 'Group by', type: 'select', options: [['day', 'Day'], ['project', 'Project'], ['team', 'Team'], ['member', 'Person'], ['key', 'Key'], ['model', 'Model'], ['task', 'Agent task'], ['contract', 'Contract']], onchange: change }),
    field({ name: 'from', label: 'From (UTC)', type: 'date', value: state.from, onchange: change }), field({ name: 'to', label: 'To (UTC)', type: 'date', value: state.to, onchange: change }));
  /** @param {Event} e */
  function change(e) { const t = /** @type {any} */ (e.target); state[t.name] = t.value; view.refresh(); }
  let latest = null;
  const view = live(async () => {
    const r = latest = await get('/api/reports/usage' + query(state));
    const t = r.total;
    if (!t.requests) return [empty(`No requests from ${r.from} to ${r.to} in ${REACH[r.access]}${app.project ? ' for this project' : ''}.`)];
    const tokens = x => x.input_tokens + x.output_tokens;
    const none = { project: 'No project headers', team: 'No project headers', task: 'Not from an agent task', contract: 'Not covered', model: 'No model used' }[r.group_by] || 'Not recorded';
    return [
      figures([['Tokens', number(tokens(t)), `${number(t.input_tokens)} in, ${number(t.output_tokens)} out`], ['Requests', number(t.requests), t.pending ? `${t.pending} running` : ''], ['Debited from wallets', number(t.debited), 'tokens'], ['Answered from saved responses', number(t.reused), 'with no model tokens']]),
      r.group_by === 'day' ? dayChart(days(r.from, r.to).map(key => ({ key, value: tokens(r.rows.find(x => x.key === key) || { input_tokens: 0, output_tokens: 0 }) })), 'tokens') : null,
      table([
        { label: { day: 'Day', member: 'Person', task: 'Agent task' }[r.group_by] || r.group_by.replace(/^./, c => c.toUpperCase()), cell: x => (x.key === null ? h('span', { class: 'muted' }, none) : r.group_by === 'task' ? h('a', { href: '#/tasks/' + x.key }, x.label) : x.label) },
        { label: 'Requests', num: true, cell: x => number(x.requests) }, { label: 'Input', num: true, cell: x => number(x.input_tokens) }, { label: 'Output', num: true, cell: x => number(x.output_tokens) },
        { label: 'Reported by model', num: true, cell: x => number(x.reported_tokens) }, { label: 'Estimated', num: true, cell: x => number(x.estimated_tokens) }, { label: 'Usage unknown', num: true, cell: x => number(x.unknown_usage) },
        { label: 'Failed or cut off', num: true, cell: x => number(x.failed + x.incomplete) }, { label: 'Model attempts', num: true, cell: x => number(x.attempts) }, { label: 'Debited', num: true, cell: x => number(x.debited) },
      ], r.rows, { caption: 'Usage report', foot: ['Total', ...['requests', 'input_tokens', 'output_tokens', 'reported_tokens', 'estimated_tokens', 'unknown_usage'].map(k => number(t[k])), number(t.failed + t.incomplete), number(t.attempts), number(t.debited)] }),
      r.truncated ? note('warn', 'Only the 500 largest rows are shown. The total covers all of them.') : null,
      h('p', { class: 'muted small' }, `Covers ${REACH[r.access]}. Days are UTC. Updated ${clock(r.generated_at)}. A request without project headers cannot be assigned to a project, so it stays in its own row. Retries count as attempts and never add tokens twice.`)];
  });
  return panel('Usage report', [bar, view], { actions: button('Download CSV', () => {
    if (!latest?.rows.length) return copy('', 'There is nothing to download');
    const keys = Object.keys(latest.rows[0]);
    // A leading apostrophe stops a spreadsheet from running a label as a formula.
    const cell = v => { const t = v === null ? '' : String(v); return '"' + (/^[=+\-@\t\r]/.test(t) && typeof v === 'string' ? "'" + t : t).replace(/"/g, '""') + '"'; };
    const url = URL.createObjectURL(new Blob([[keys.join(','), ...latest.rows.map(r => keys.map(k => cell(r[k])).join(','))].join('\r\n')], { type: 'text/csv' }));
    h('a', { href: url, download: `usage-${latest.group_by}-${latest.from}-${latest.to}.csv` }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }) });
}

function requests() {
  const state = { scope: wide() ? 'permitted' : 'mine', status: '', project: app.project };
  const list = h('tbody');
  const more = button('Show older requests', () => load(true));
  const status = h('p', { class: 'muted small' });
  let next = null;
  async function load(append) {
    const r = await get('/api/requests' + query({ ...state, before: append ? next : null }));
    if (!append) list.replaceChildren();
    for (const x of r.rows) list.append(h('tr', null, [h('a', { href: '#/usage/requests/' + x.id, class: 'id' }, x.id.slice(0, 8)), when(x.created_at), x.user, x.project || h('span', { class: 'muted' }, 'None'), x.model || h('span', { class: 'muted' }, 'None'), tag(x.status), x.covered ? 'Yes' : 'No'].map(v => h('td', null, v)),
      h('td', { class: 'num' }, x.usage_source === 'unknown' ? 'Unknown' : x.status === 'pending' ? `${number(x.reserved)} held` : number((x.input_tokens || 0) + (x.output_tokens || 0))), h('td', { class: 'num' }, number(x.debited || 0))));
    next = r.next;
    more.hidden = !next;
    status.textContent = list.childNodes.length ? `Covers ${REACH[r.access]}. Times are in ${zone}. Updated ${clock(r.generated_at)}.` : `No requests found in ${REACH[r.access]}.`;
  }
  return live(async () => {
    await load(false);
    const bar = h('div', { class: 'filters' }, wide() ? field({ name: 'scope', label: 'Whose requests', type: 'select', value: state.scope, options: [['permitted', isAdmin() ? 'Everyone' : 'Mine and my teams’'], ['mine', 'Only mine']], onchange: e => { state.scope = /** @type {any} */ (e.target).value; load(false); } }) : null,
      field({ name: 'status', label: 'Status', type: 'select', value: state.status, options: [['', 'Any'], ['completed', 'Completed'], ['pending', 'Pending'], ['reused', 'Reused'], ['failed', 'Failed'], ['incomplete', 'Incomplete']], onchange: e => { state.status = /** @type {any} */ (e.target).value; load(false); } }));
    return panel('Requests', [bar, h('div', { class: 'scroll', tabindex: '0', role: 'region', 'aria-label': 'Requests' }, h('table', null, h('thead', null, h('tr', null, ['Request', 'Started', 'Person', 'Project', 'Model', 'Status', 'Covered', 'Tokens', 'Debited'].map((t, i) => h('th', { scope: 'col', class: i > 6 ? 'num' : null }, t)))), list)), status, h('div', null, more)]);
  });
}

/** @param {string} request */
const request = request => live(async () => {
  const r = await get('/api/requests/' + request);
  const eligible = r.eligibility.every(c => c.ok);
  const file = () => dialog('File a claim', close => [note('', 'A claim asks for simulated service credits. An independent reviewer decides it from evidence. Disliking an answer is not enough.'),
    form([{ name: 'statement', label: 'What failed, and which criterion does it break?', type: 'textarea', required: true, limit: 4000 }], 'File claim', async v => { const c = await post('/api/claims', { request_id: r.id, statement: v.statement }); close(); location.hash = '#/claims/' + c.id; }, { cancel: close })]);
  const upload = kind => dialog(`Attach ${kind === 'pre' ? 'before' : 'after'} evidence`, close => [h('p', null, 'Paste a snapshot v1 JSON document. Use the same environment and workload for both snapshots, or they cannot be compared. It will be marked as submitted by you.'),
    form([{ name: 'json', label: 'Snapshot JSON', type: 'textarea', required: true, check: v => { try { JSON.parse(v); return null; } catch { return 'This is not valid JSON.'; } } }], 'Attach evidence', async v => { await put(`/api/requests/${r.id}/snapshots/${kind}`, JSON.parse(v.json)); close(); await app.render(); }, { cancel: close })]);
  const has = kind => r.evidence.some(e => e.kind === kind);
  const origin = { computed: 'Computed by the gateway', worker: 'Captured by the worker', developer_submitted: 'Submitted by the developer' };
  return [
    heading(`Request ${r.id.slice(0, 8)}`, h('span', null, when(r.created_at), ' · ', h('a', { href: '#/usage/requests' }, 'All requests')), [h('button', { type: 'button', onclick: () => copy(r.id, 'Request ID copied') }, 'Copy request ID'), eligible ? button('File a claim', file, 'main') : null]),
    h('div', { class: 'cols' },
      panel('What happened', facts([['Status', tag(r.status)], ['Person', r.user], ['Key', [r.key || 'No label', ' ', id(r.key_id, 'Key ID')]], ['Project', r.project ? `${r.team}: ${r.project}` : 'No project headers were sent'], ['Session', r.session_id || 'None'],
        ['Agent task', r.task ? h('a', { href: '#/tasks/' + r.task.id }, `Task ${r.task.id.slice(0, 8)}`) : 'Not from an agent task'], ['Contract', r.contract_id ? [id(r.contract_id, 'Contract ID'), ` version ${r.contract_version}`] : 'Not covered'],
        ['Model', r.model || 'None'], ['Tokens', r.usage_source === 'unknown' ? 'Unknown. The response ended before usage arrived.' : r.usage_source ? `${number(r.input_tokens)} in, ${number(r.output_tokens)} out` : 'Still running'],
        ['Measured by', { reported: 'The model server', estimated: 'The gateway’s estimate', zero: 'No model call. A saved response was reused', unknown: 'Nobody' }[r.usage_source] || 'Pending'], ['Reserved at the start', number(r.reserved) + ' tokens'],
        ['Saved response', r.saved_response ? (r.saved_response.invalidated_at ? 'No longer reusable' : r.saved_response.approved_at ? 'Accepted for reuse in this project' : [`Not accepted for reuse. `, r.mine ? button('Accept for reuse', async () => { await post(`/api/requests/${r.id}/accept`); await app.render(); }, 'link') : null]) : 'None']])),
      panel('Model attempts', r.attempts.length ? table([{ label: 'No.', cell: a => a.no }, { label: 'Alias', cell: a => a.alias }, { label: 'Result', cell: a => ({ selected: 'Answered', retryable: 'Busy or failing, tried the next', rejected: 'Refused the request', unreachable: 'Unreachable' }[a.status] || a.status) }, { label: 'Time', cell: a => when(a.at) }], r.attempts, { caption: 'Attempts' }) : empty('No model was called.'))),
    h('div', { class: 'cols' },
      panel('Ledger', r.ledger.length ? table([{ label: 'Event', cell: l => (l.event_key.startsWith('claim:') ? 'Claim credit from the reserve' : 'Usage debit from the wallet') }, { label: 'Tokens', num: true, cell: l => number(l.amount) }, { label: 'Time', cell: l => when(l.at) }], r.ledger, { caption: 'Ledger events' }) : empty('No tokens moved for this request.')),
      panel('Coverage', [r.claim ? h('p', null, h('a', { href: '#/claims/' + r.claim.id }, `Claim ${r.claim.id.slice(0, 8)}`), ' ', tag(r.claim.state)) : null, checks(r.eligibility), eligible ? h('p', { class: 'muted small' }, 'This request can be claimed. Attach evidence from before and after the change first.') : r.contract_id ? null : h('p', { class: 'muted small' }, 'Coverage starts when the request is made. It cannot be added to an earlier request. ', h('a', { href: '#/work' }, 'Start protected work'), ' before you ask the AI.')])),
    r.contract_id ? panel('Evidence', [r.evidence.length ? table([{ label: 'Snapshot', cell: e => ({ pre: 'Before', post: 'After', delta: 'Comparison' }[e.kind]) }, { label: 'Origin', cell: e => origin[e.origin] }, { label: 'Captured', cell: e => when(e.captured_at) },
      { label: 'Contents', cell: e => (e.payload ? button('Open', () => dialog('Evidence', () => h('pre', null, JSON.stringify(e.payload, null, 2))), 'link') : 'Visible to the owner and reviewers') }], r.evidence, { caption: 'Evidence' }) : empty('No evidence yet.'),
    r.snapshot_job ? h('p', { class: 'muted' }, `Snapshot job: ${r.snapshot_job.state}, attempt ${r.snapshot_job.attempts} of 3.`) : null], { actions: r.mine && !r.snapshot_job && (!r.claim || ['submitted', 'review'].includes(r.claim.state)) ? [has('pre') ? null : button('Attach before', () => upload('pre')), has('post') ? null : button('Attach after', () => upload('post'))] : null }) : null];
});

const LIMIT = { wallet: ['Wallet', 'Ask an administrator to add simulated tokens, or use a smaller output limit.'], user_daily: ['Your daily limit', 'Wait for the daily reset, or ask an administrator to change the limit.'],
  organization_daily: ['Organization daily limit', 'Wait for the daily reset, or ask an administrator to change the limit.'], project_daily: ['Project daily budget', 'Wait for the daily reset, or ask an administrator to change the project budget.'] };

function limits() {
  let amount = 0, before = null;
  const view = live(async () => {
    const r = await get('/api/limits' + query({ project: app.project, amount }));
    const blocked = r.checks.filter(c => !c.fits);
    return [
      figures([['Wallet', number(r.wallet), 'tokens'], ['Held by running requests', number(r.pending), 'tokens'], ['Available', number(r.available), 'tokens']]),
      amount ? note(blocked.length ? 'bad' : 'good', blocked.length ? `A reservation of ${number(amount)} tokens would be refused with status ${blocked[0].status} by: ${LIMIT[blocked[0].id][0].toLowerCase()}. ${LIMIT[blocked[0].id][1]}` : `A reservation of ${number(amount)} tokens fits every limit right now.`) : null,
      table([{ label: 'Limit', cell: c => LIMIT[c.id][0] }, { label: 'Allowed', num: true, cell: c => (c.id === 'project_daily' && !app.project ? 'No project chosen' : c.limit === null ? (c.id === 'organization_daily' ? 'Administrators only' : 'No limit') : number(c.limit)) },
        { label: 'Used or held', num: true, cell: c => (c.id === 'wallet' ? 'Already subtracted' : c.used === null ? '' : number(c.used)) }, { label: amount ? `Fits ${number(amount)}` : 'Open', cell: c => (c.fits ? tag('active', 'Yes') : tag('failed', 'No')) }, { label: 'If refused', cell: c => `Status ${c.status}` }], r.checks, { caption: 'Limits' }),
      h('p', { class: 'muted small' }, `Rate limits are separate: ${number(r.key_rpm)} requests a minute for the key you signed in with, and ${number(r.user_rpm)} for you across all keys. The daily window resets ${when(r.resets_at)} (${zone}). Checked ${clock(r.generated_at)}.`)];
  });
  const estimate = form([[{ name: 'input', label: 'Prompt size in tokens', type: 'number', min: 0, max: 60000, value: 2000, required: true }, { name: 'output', label: 'Maximum output tokens', type: 'number', min: 1, max: 8192, value: 1024, required: true }]], 'Would this fit?', async v => { amount = v.input * 2 + v.output; await view.refresh(); });
  return [panel('Limits', [view, h('h3', null, 'Test a request size'), h('p', { class: 'muted small' }, 'Before a model call the gateway holds twice the estimated prompt plus the maximum output. That is why a positive balance can still refuse a large request. The hold is released when the request ends, and only measured tokens are debited.'), estimate]), ledger(false)];
}

/** @param {boolean} all */
function ledger(all) {
  const rows = [];
  let next = null;
  const NAMES = { wallet: 'Wallet', usage: 'Usage', reserve: 'Reserve', funding: 'Funding account' };
  const why = key => ({ usage: 'Model usage', claim: 'Claim credit', funding: 'Administrator transfer', member: 'Starting wallet', bootstrap: 'Organization setup' }[key.split(':')[0]] || key);
  const view = live(async () => {
    const r = await get('/api/ledger' + query({ all: all || null, before: next }));
    rows.push(...r.rows);
    next = r.next;
    return rows.length ? [table([{ label: 'Time', cell: j => when(j.at) }, { label: 'Reason', cell: j => why(j.event_key) }, { label: 'From', cell: j => [NAMES[j.from], j.from_user ? `: ${j.from_user}` : ''] }, { label: 'To', cell: j => [NAMES[j.to], j.to_user ? `: ${j.to_user}` : ''] }, { label: 'Tokens', num: true, cell: j => number(j.amount) },
      { label: 'Source', cell: j => (j.event_key.startsWith('usage:') ? h('a', { href: '#/usage/requests/' + j.event_key.slice(6) }, 'Request') : j.event_key.startsWith('claim:') ? h('a', { href: '#/claims/' + j.event_key.slice(6) }, 'Claim') : id(j.id, 'Entry ID')) }], rows, { caption: 'Ledger entries' }),
    next ? button('Show older entries', () => view.refresh()) : null] : empty('No entries yet.');
  });
  return panel(all ? 'Ledger of the organization' : 'Your wallet history', view);
}

function funding() {
  const view = live(async () => {
    const [t, people] = await Promise.all([get('/api/admin/treasury'), get('/api/members')]);
    const active = people.filter(p => p.active);
    const attempt = crypto.randomUUID ? crypto.randomUUID() : ([1e7] + '-1e3-4e3-8e3-1e11').replace(/[018]/g, c => (+c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (+c / 4)))).toString(16));
    const move = form([
      [{ name: 'target', label: 'Account', type: 'select', options: [...active.map(p => /** @type {[string, string]} */ ([p.id, `${p.name}, wallet ${number(p.wallet)}`])), ['reserve', `Claim reserve, ${number(t.accounts.reserve)}`]] }, { name: 'amount', label: 'Tokens', type: 'number', required: true, min: -1e12, hint: 'A negative number takes tokens back.' }],
      { name: 'reason', label: 'Reason', required: true, limit: 500, hint: 'Recorded in the audit log.' }], 'Move tokens', async v => {
      await post('/api/admin/funding', { target: v.target === 'reserve' ? 'reserve' : 'wallet', user_id: v.target === 'reserve' ? null : v.target, amount: v.amount, reason: v.reason, idempotency_key: attempt });
      view.refresh();
    });
    const p = t.policy;
    const policy = form([
      [{ name: 'daily_budget', label: 'Organization tokens a day', type: 'number', min: 0, value: p.daily_budget, required: true }, { name: 'user_daily_budget', label: 'Tokens a day for each person', type: 'number', min: 0, value: p.user_daily_budget, required: true }, { name: 'rpm', label: 'Organization requests a minute', type: 'number', min: 1, value: p.rpm, required: true }],
      [{ name: 'claim_cap', label: 'Largest credit for one claim', type: 'number', min: 0, value: p.claim_cap, required: true }, { name: 'monthly_claim_cap', label: 'Claim credits a month', type: 'number', min: 0, value: p.monthly_claim_cap, required: true }, { name: 'projected_payout', label: 'Expected claim payouts', type: 'number', min: 0, value: p.projected_payout, required: true, hint: `After a payout the reserve must still hold ${t.minimum_solvency} times this.` }],
      [{ name: 'auto_refund', label: 'Refunds for protected work', type: 'select', value: p.auto_refund, options: [['comparison', 'Automatic when the files show it was not done'], ['verified', 'Automatic only if the gateway also saw the AI fail'], ['off', 'Always decided by a reviewer']], hint: 'The files are read on the developer’s device. The second option is harder to fake, because the gateway must also have seen the AI fail.' },
        { name: 'auto_refund_daily', label: 'Automatic refunds a day for each person', type: 'number', min: 0, value: p.auto_refund_daily, required: true, hint: 'Above this, a reviewer decides.' }],
      { name: 'reason', label: 'Reason for the change', required: true, limit: 500 }], 'Save limits', async v => { await put('/api/admin/policy', v); view.refresh(); });
    return [panel('Accounts', [figures([['All wallets', number(t.accounts.wallet)], ['Claim reserve', number(t.accounts.reserve)], ['Used by models', number(t.accounts.usage)], ['Credited this month', number(t.credited_this_month), `of ${number(p.monthly_claim_cap)}`]]),
      t.mismatched_accounts || t.signed_sum ? note('bad', `${t.mismatched_accounts} account balances do not match the journal. Stop funding and settlement, and restore from a backup or investigate.`) : note('good', `Every balance matches the journal. ${number(t.journal_entries)} entries sum to zero.`)], { stamp: `Checked ${clock(t.generated_at)}` }),
    panel('Move simulated tokens', [h('p', { class: 'muted' }, 'Each transfer is one journal entry between the funding account and the account you choose. Sending the same form twice moves the tokens once.'), move]), panel('Limits', policy)];
  });
  return [view, ledger(true)];
}
