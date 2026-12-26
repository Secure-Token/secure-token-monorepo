// @ts-check
import { app, get, post, query, project, failure, myTeam } from './api.js';
import { prepared, used } from './context.js';
import { readers } from './documents.js';
import { h, live, panel, heading, table, form, dialog, button, empty, note, facts, figures, number, tag, when, id, toast, message, checks } from './ui.js';

const STATE = { ready: 'Ready to run', running: 'Running', verify: 'Waiting for a reviewer', review: 'Waiting for your decision', revision: 'Needs a revision', accepted: 'Accepted', rejected: 'Rejected', blocked: 'Blocked' };
const AGENT = { planner: 'Planner', analyst: 'Analyst', engineer: 'Engineer' };

/** @param {string[]} path */
export default ([open]) => (open ? detail(open) : list());

const enabled = async () => [...new Set((await get('/api/models')).filter(m => m.enabled).map(m => m.alias))];

function list() {
  const p = project();
  const view = live(async () => {
    const rows = await get('/api/tasks' + query({ project: app.project }));
    return rows.length ? table([
      { label: 'Requirement', cell: t => h('a', { href: '#/tasks/' + t.id }, t.requirements) }, { label: 'State', cell: t => tag(t.state, STATE[t.state]) }, { label: 'Requested by', cell: t => (t.mine ? 'You' : t.owner) }, { label: 'Project', cell: t => t.project },
      { label: 'Attempts', num: true, cell: t => `${t.version} of ${t.max_attempts}` }, { label: 'Tokens', num: true, cell: t => `${number(t.spent)} of ${number(t.token_limit)}` },
      { label: 'Base commit', cell: t => (t.current ? 'Current' : 'Older, cannot continue') }, { label: 'Changed', cell: t => when(t.updated_at) },
    ], rows, { caption: 'Agent tasks' }) : empty(app.me.user.role === 'reviewer' ? 'No tasks in the projects you review.' : 'No tasks yet. A task starts from an approved contract.');
  });
  return [heading('Agent workspace', 'A model drafts text here. It does not edit your repository, run commands or commit. Use your IDE for that.',
    p ? [button('Write a contract', () => contract(p)), button('Start a task', () => start(p), 'main')] : null),
  p ? null : note('', 'Choose a project at the top of the page to write a contract or start a task.'), panel('Tasks', view)].filter(Boolean);
}

/** @param {any} p */
const contract = p => dialog('Write a contract', close => [h('p', null, `What must be true when the work in ${p.name} is done. The text is fixed once you approve it.`), form([
  { name: 'requirements', label: 'Requirement', type: 'textarea', required: true },
  { name: 'criteria', label: 'Acceptance criteria, one on each line', type: 'textarea', required: true, hint: 'A reviewer gives a verdict on each line, so make each one checkable.' },
  { name: 'approve', label: 'Approve it now', type: 'checkbox', value: true, hint: 'Only an approved contract can be used.' },
], 'Save contract', async v => {
  const made = await post('/api/contracts', { project_id: p.id, requirements: v.requirements, criteria: v.criteria.split('\n').map(c => c.trim()).filter(Boolean) });
  if (v.approve) await post(`/api/contracts/${made.id}/${made.version}/approve`, { hash: made.body_hash });
  close();
  toast(v.approve ? 'Contract approved. You can start a task with it.' : 'Draft saved. Approve it from “Start a task”.');
}, { cancel: close })]);

/** @param {any} p */
async function start(p) {
  const contracts = (await get(`/api/projects/${p.id}/contracts`)).filter(c => c.approved_at || c.mine);
  const { teams } = await get(`/api/projects/${p.id}/memory-scopes`);
  const places = teams.flatMap(t => [[`${t.id}/`, `${t.name} team`], ...t.groups.map(g => [`${t.id}/${g.id}`, `${t.name} team and ${g.name}`])]);
  const approved = contracts.filter(c => c.approved_at), drafts = contracts.filter(c => !c.approved_at);
  dialog('Start a task', close => [
    drafts.length ? h('div', { class: 'form' }, h('h3', null, 'Your drafts'), drafts.map(c => h('div', { class: 'actions' }, c.requirements.slice(0, 80), button('Approve', async () => { await post(`/api/contracts/${c.id}/${c.version}/approve`, { hash: c.hash }); close(); await start(p); }, 'link')))) : null,
    approved.length ? form([
      { name: 'contract', label: 'Approved contract', type: 'select', options: approved.map(c => [`${c.id}/${c.version}`, c.requirements.slice(0, 90)]) },
      { name: 'place', label: 'Memory to work with', type: 'select', value: `${myTeam()?.id}/`, options: places.length ? places : [['/', 'Project only']], hint: 'Project memory is always read first. This cannot be changed later, because it decides who may read the drafts.' },
      [{ name: 'token_limit', label: 'Token limit for the task', type: 'number', min: 1, max: 1000000000, value: 40000, required: true }, { name: 'max_attempts', label: 'Attempts', type: 'number', min: 1, max: 12, value: 6, required: true, hint: 'The full plan, review and draft run uses 3.' }],
      { name: 'cost', label: 'Cost cap in micro-units', type: 'number', min: 1, hint: 'Optional. Only works with models that have a configured rate.' },
    ], 'Create task', async v => {
      const [contract_id, version] = v.contract.split('/');
      const [team_id, group_id] = v.place.split('/').map(x => x || null);
      const made = await post('/api/tasks', { team_id, group_id, project_id: p.id, contract_id, contract_version: Number(version), token_limit: v.token_limit, max_attempts: v.max_attempts, cost_limit_micro: v.cost });
      close(); location.hash = '#/tasks/' + made.id;
    }, { cancel: close }) : empty('No approved contract yet. Write one first.')]);
}

/** @param {string} task */
const detail = task => {
  const steps = h('ul', { class: 'checks', 'aria-live': 'polite' });
  const view = live(async () => {
    const [t, rows, models] = await Promise.all([get('/api/tasks/' + task), get('/api/tasks'), enabled()]);
    const row = rows.find(r => r.id === task);
    const mine = row ? row.mine : false;
    const at = app.me.projects.find(p => p.id === t.project_id);
    const pinned = { version: t.version, artifact_hash: t.artifact_hash };
    const act = async (path, body) => { await post(`/api/tasks/${task}/${path}`, body); await view.refresh(); };
    const current = at?.current_commit === t.commit;
    const left = t.max_attempts - t.version;
    const runnable = mine && current && ['ready', 'revision'].includes(t.state) && left > 0;
    const proof = t.evidence;
    const last = mine ? [...t.history].reverse().find(e => e.manifest)?.manifest : null;
    return [
      heading(t.requirements.split('\n')[0].slice(0, 120), h('span', null, at?.name || 'Project', ' · ', row ? (mine ? 'requested by you' : `requested by ${row.owner}`) : '', ' · ', h('a', { href: '#/tasks' }, 'All tasks')), [tag(t.state, STATE[t.state]), button('Refresh', () => view.refresh())]),
      current ? null : note('warn', 'The project moved to another commit after this task started. It can be read but not continued. Start a new task for the current commit.'),
      t.state === 'blocked' ? note('bad', 'The last attempt had no usable answer, no reported token usage, or went over a limit. It was not retried, because the tokens may already have been spent. Start a new task to try again.') : null,
      t.state === 'running' ? note('', 'A model is working on this. Refresh to see the result. The request finishes and is accounted for even if you close this page.') : null,
      figures([['Tokens used', number(t.spent), `of ${number(t.token_limit)}`], ['Attempts', t.version, `of ${t.max_attempts}`], ['Cost', number(t.cost_micro), t.cost_limit_micro ? `of ${number(t.cost_limit_micro)} micro-units` : 'micro-units']]),
      runnable ? panel(t.version ? 'Continue' : 'Run', models.length ? [
        t.feedback ? note('warn', h('strong', null, 'Feedback to address: '), t.feedback) : null,
        form([
          [{ name: 'how', label: 'What should run', type: 'select', options: [...(left >= 3 ? [/** @type {[string, string]} */ (['all', 'Planner, then analyst, then engineer'])] : []), ['engineer', 'Engineer only'], ['planner', 'Planner only'], ['analyst', 'Analyst only']] },
            { name: 'model', label: 'Model', type: 'select', options: models.map(m => /** @type {[string, string]} */ ([m, m])) }],
          [{ name: 'max_tokens', label: 'Maximum output for each step', type: 'number', min: 1, max: 8192, value: 1024, required: true }, { name: 'memory_bytes', label: 'Room for memory, in bytes', type: 'number', min: 1024, max: 32768, value: 4096, required: true, hint: 'Every run reads memory first.' }],
          { name: 'include_personal', label: 'Also use my personal memory', type: 'checkbox', hint: 'Then only you can read the draft. A reviewer sees a summary you write.' },
        ], 'Run', async v => {
          const body = { version: t.version, model: v.model, agent: v.how === 'all' ? 'planner' : v.how, max_tokens: v.max_tokens, memory_bytes: v.memory_bytes, include_personal: v.include_personal };
          steps.replaceChildren();
          if (v.how === 'all') await coordinate(task, body, steps); else await act('run', body);
          await view.refresh();
        }), !t.version ? button('Reuse one of my accepted results', () => reuse(t, rows, act)) : null] : empty('No model is available.')) : null,
      runnable && models.length && t.readable ? context(task, models[0]) : null,
      steps.childNodes.length ? panel('Last run', steps) : null,
      t.readable ? null : panel('This draft is not open to you', t.mine ? h('p', null, 'It was written from memory you can no longer read.') : t.review_packet ? [h('p', { class: 'muted' }, 'It was written from memory you cannot read. The requester prepared this summary for reviewers.'), h('pre', { tabindex: '0' }, t.review_packet.text)]
        : h('p', null, 'It was written from memory you cannot read. Ask the requester to prepare a summary for reviewers here.')),
      t.artifact ? panel('Draft', [h('pre', { tabindex: '0' }, t.artifact), h('p', { class: 'muted small' }, 'Attempt ', t.version, ', content hash ', h('span', { class: 'mono' }, t.artifact_hash.slice(0, 16)), '. A review applies to this exact text.')]) : null,
      panel('Acceptance criteria', proof ? [checks(t.criteria.map((c, i) => ({ check: c, ok: proof.checks[i] }))), h('p', null, h('strong', null, 'Reviewer’s evidence: '), proof.evidence)] : h('ol', null, t.criteria.map(c => h('li', null, c)))),
      t.state === 'verify' && !mine && app.me.user.role === 'reviewer' && current && (t.readable || t.review_packet) ? panel('Your verification', [t.snapshot ? note(t.snapshot.state === 'complete' ? '' : 'warn', snapshot(t.snapshot)) : note('', 'No tests were run by a trusted runner for this draft. Say what you checked yourself.'),
        form([...t.criteria.map((c, i) => ({ name: 'c' + i, label: c, type: 'checkbox' })), { name: 'evidence', label: 'What did you check, and what did you see?', type: 'textarea', required: true, limit: 3000 }], 'Submit verdict', v => act('verify', { ...pinned, checks: t.criteria.map((_, i) => v['c' + i]), evidence: v.evidence, capture_after: t.snapshot?.after ?? null })),
        h('p', { class: 'muted small' }, 'Tick only the criteria that are met. Any unticked one sends the draft back.')]) : null,
      t.state === 'verify' && mine ? panel('Waiting for a reviewer', [h('p', null, 'Someone else with the reviewer role and access to this project has to verify the draft. You cannot verify your own task.'), t.snapshot ? h('p', null, snapshot(t.snapshot)) : null,
        app.me.deployment.snapshot_jobs && !t.snapshot && current ? button('Capture test evidence', () => capture(pinned, act)) : null]) : null,
      t.state === 'verify' && mine && t.readable && (t.audience.team || t.audience.group || t.audience.personal) ? summary(t, pinned, act) : null,
      t.state === 'review' && mine && current ? panel('Your decision', [h('p', { class: 'muted' }, `Accept before ${when(t.review_until)}. After that the draft can only be rejected or revised.`), await decide(t, pinned, act)]) : null,
      t.state === 'accepted' ? panel('Accepted', [t.feedback ? h('p', null, h('strong', null, 'Reason: '), t.feedback) : null, publication(t), mine && current ? await share(t) : null]) : null,
      last ? panel('Memory used', used(last)) : null,
      panel('History', t.history.length ? table([
        { label: 'Attempt', num: true, cell: e => e.attempt }, { label: 'Step', cell: e => (e.source_task ? 'Reused result' : AGENT[e.agent]) }, { label: 'Model', cell: e => e.model || 'None' }, { label: 'Result', cell: e => (e.state ? (e.state === 'revision' ? 'Handed on' : STATE[e.state]) : 'Reused') },
        { label: 'Tokens', num: true, cell: e => (e.usage_source === 'unknown' ? 'Unknown' : number(e.tokens)) }, { label: 'Memory used', cell: e => (e.manifest && mine ? h('a', { href: '#/memory/context/' + e.manifest }, 'What it was given') : '') },
        { label: 'Request', cell: e => (e.request_id ? h('a', { href: '#/usage/requests/' + e.request_id, class: 'id' }, e.request_id.slice(0, 8)) : e.source_task ? h('a', { href: '#/tasks/' + e.source_task }, 'Source task') : 'None') }, { label: 'Feedback it answered', cell: e => e.prior_feedback || '' },
      ], t.history, { caption: 'Attempts' }) : empty('Nothing has run yet.')),
      panel('Identifiers', facts([['Memory chosen', ['Project', t.audience.team_name ? `, ${t.audience.team_name} team` : '', t.audience.group_name ? `, ${t.audience.group_name}` : t.audience.team_name ? ', no feature group' : '']], ['Task ID', id(task, 'Task ID')], ['Base commit', h('span', { class: 'mono' }, t.commit)]])),
    ].filter(Boolean);
  });
  return [view];
};

const snapshot = s => `Test evidence is ${s.state} for ${s.after.slice(0, 12)}, profile ${s.profile}.${s.total !== null ? ` Tests passed: ${s.pre} before, ${s.post} after, of ${s.total}.` : ''}`;

/** @param {any} pinned @param {(path: string, body: any) => Promise<void>} act */
const capture = (pinned, act) => dialog('Capture test evidence', close => form([
  { name: 'after', label: 'Commit that contains the change', required: true, limit: 40, check: v => (/^[0-9a-f]{40}$/i.test(v) ? null : 'Enter the full 40-character commit SHA.') },
  { name: 'profile', label: 'Runner profile', required: true, hint: 'A name the operator approved on the runner.' }], 'Queue capture', async v => { await act('capture', { ...pinned, ...v }); close(); }, { cancel: close }));

/** @param {any} t @param {any[]} rows @param {(path: string, body: any) => Promise<void>} act */
function reuse(t, rows, act) {
  const from = rows.filter(r => r.mine && r.state === 'accepted' && r.current && r.project_id === t.project_id && r.requirements === t.requirements.slice(0, 200));
  dialog('Reuse an accepted result', close => (from.length ? form([{ name: 'source_id', label: 'Accepted task', type: 'select', options: from.map(r => [r.id, `${r.requirements.slice(0, 60)}, ${when(r.updated_at)}`]), hint: 'The contract must be identical. No model is called and a reviewer checks the result again.' }], 'Reuse', async v => { await act('reuse', v); close(); }, { cancel: close })
    : empty('You have no accepted task with the same contract at this commit.')));
}

/** What the next run would be given, before it is started. @param {string} task @param {string} model */
function context(task, model) {
  const chosen = () => {
    const run = /** @type {any} */ (document.querySelector('#main form [name=memory_bytes]'))?.form.elements;
    return { model: run?.namedItem('model').value || model, include_personal: !!run?.namedItem('include_personal').checked, memory_bytes: Number(run?.namedItem('memory_bytes').value) || 4096 };
  };
  const view = live(async () => prepared(await post(`/api/tasks/${task}/prepare`, chosen())));
  return panel('Context prepared', view, { actions: button('Prepare again with these settings', () => view.refresh()) });
}

/** A reviewer outside the draft's audience reads only this text. @param {any} t @param {any} pinned @param {(path: string, body: any) => Promise<void>} act */
const summary = (t, pinned, act) => panel('Summary for reviewers', [
  h('p', { class: 'muted' }, t.audience.personal ? 'This draft used your personal memory, so no reviewer can open it.' : 'This draft used team or group memory. A reviewer who cannot read that memory cannot open it.', ' Write what they need to judge the criteria.'),
  t.review_packet ? note('good', `Saved ${when(t.review_packet.prepared_at)}. Saving again replaces it.`) : null,
  form([{ name: 'text', label: 'Text for reviewers', type: 'textarea', required: true, limit: 16000, value: t.review_packet?.text }, { name: 'consent', label: 'Every reviewer in this project may read this text', type: 'checkbox' }], 'Save summary', async v => {
    if (!v.consent) throw new Error('Tick the box to confirm.');
    await act('review-packet', { ...pinned, text: v.text, consent: true });
  })]);

/** @param {any} t @param {any} pinned @param {(path: string, body: any) => Promise<void>} act */
async function decide(t, pinned, act) {
  const more = t.version < t.max_attempts;
  const [{ teams }, sync] = await Promise.all([get(`/api/projects/${t.project_id}/memory-scopes`), get(`/api/projects/${t.project_id}/sync`)]);
  const restricted = t.audience.team || t.audience.group || t.audience.personal;
  const open = app.me.deployment.memory && !restricted && !sync.projections.some(p => p.state === 'active');
  const team = teams.find(x => x.id === t.audience.team_id) || (teams.length === 1 ? teams[0] : null);
  const group = team?.groups.find(g => g.id === t.audience.group_id);
  const places = [{ scope: 'individual' }, ...(group && team.role !== 'viewer' ? [{ scope: 'group', group_id: group.id, name: group.name }] : []), ...(team && team.role !== 'viewer' ? [{ scope: 'team', team_id: team.id, name: team.name }] : [])];
  return form([
    { name: 'decision', label: 'Decision', type: 'select', options: [['accept', 'Accept'], ...(more ? [/** @type {[string, string]} */ (['revise', 'Ask for a revision'])] : []), ['reject', 'Reject']] },
    { name: 'reason', label: 'Reason', type: 'textarea', required: true, limit: 3000, hint: 'For a revision, say exactly what must change.' },
    h('div', null, h('h3', null, 'Save outcome'), h('p', { class: 'muted small' }, 'Optional, for an accepted result. Each text goes only to the readers named above it, exactly as you write it. Leave a box empty to save nothing there.')),
    ...places.map(x => /** @type {any} */ ({ name: 'o_' + x.scope, label: `${readers(x)} can read`, type: 'textarea', limit: 3000, hint: x.scope === 'team' && t.audience.group ? 'The draft used group memory, so a group member approves this before the team can read it.' : undefined })),
    ...(open ? [/** @type {any} */ ({ name: 'share_note', label: 'Publish this summary to project memory', type: 'textarea', limit: 3000, hint: 'Every member of the project can search it.' })] : []),
    ...(t.audience.personal ? [/** @type {any} */ ({ name: 'consent', label: 'I checked that shared texts contain nothing private', type: 'checkbox' })] : []),
  ], 'Save decision', async v => {
    const outcomes = places.filter(x => v['o_' + x.scope]).map(x => ({ scope: x.scope, team_id: x.team_id || null, group_id: x.group_id || null, body: v['o_' + x.scope], consent: !!v.consent }));
    if ((v.share_note || outcomes.length) && v.decision !== 'accept') throw new Error('Only an accepted result can be saved to memory. Clear those texts or choose Accept.');
    if (t.audience.personal && !v.consent && outcomes.some(o => o.scope !== 'individual')) throw new Error('This draft used your personal memory. Tick the last box before you share a text.');
    await act('decide', { ...pinned, decision: v.decision, reason: v.reason, share_note: v.share_note || null, outcomes });
  });
}

const publication = t => ({
  private: h('p', { class: 'muted' }, 'Nothing was published to project memory.'), pending: note('', 'Waiting to be published to project memory. It retries until the memory service answers.'), publishing: note('', 'Being published to project memory.'),
  published: note('good', 'Published to project memory. Project members can find it. ', h('a', { href: '#/memory' }, 'See project memory')), stale: note('warn', 'Not published, because the project moved to another commit first.'),
}[t.publication]);

/** @param {any} t */
async function share(t) {
  const p = await get('/api/projects/' + t.project_id);
  const groups = p.groups.filter(g => g.mine), team = t.audience.team_name || p.teams.find(x => x.owner && x.mine)?.name;
  return h('div', { class: 'form' }, h('h3', null, 'Save a decision note'), form([
    { name: 'to', label: 'Who can read it', type: 'select', options: [['individual', 'Only you'], ...groups.map(g => /** @type {[string, string]} */ ([g.id, readers({ scope: 'group', name: g.name })])), ...(team ? [/** @type {[string, string]} */ (['team', readers({ scope: 'team', name: team })])] : [])] },
    { name: 'body', label: 'Note', type: 'textarea', required: true, limit: 3000, hint: 'Saving again for the same readers replaces the earlier note.' }], 'Save note', async v => {
    const group = !['individual', 'team'].includes(v.to);
    await post(`/api/tasks/${t.id}/decision-notes`, { scope: group ? 'group' : v.to, group_id: group ? v.to : null, body: v.body, artifact_hash: t.artifact_hash });
    toast(group ? 'Note saved. Find it under Memory, Feature group.' : v.to === 'team' ? 'Note saved. Find it under Memory, Team.' : 'Note saved. Find it under Memory, Personal.');
  }));
}

/** Read the three-step event stream. @param {string} task @param {any} body @param {HTMLElement} list */
async function coordinate(task, body, list) {
  const response = await fetch(`/api/tasks/${task}/coordinate`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': app.me.csrf }, body: JSON.stringify(body) });
  if (!response.ok || !response.body) throw await failure(response);
  const status = h('div', { class: 'note' }, 'Starting');
  document.querySelector('#main form .actions')?.before(status);
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let text = '';
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const parts = (text + decoder.decode(value, { stream: true })).split('\n\n');
      text = parts.pop() || '';
      for (const line of parts.flatMap(p => p.split('\n')).filter(l => l.startsWith('data:'))) {
        const e = JSON.parse(line.slice(5));
        if (e.phase === 'starting') { status.textContent = `${AGENT[e.agent]} is working`; continue; }
        const good = e.phase === 'finished';
        list.append(h('li', { class: good ? 'good' : 'bad' }, h('span', { class: 'mark' }, good ? '✓' : '✕'), h('div', null, `${AGENT[e.agent]} ${good ? 'finished' : 'stopped'}`, h('div', { class: 'muted small' }, good ? `${number(e.spent)} tokens used so far` : e.status ? `Status ${e.status}. The later steps did not run.` : `The task is now ${e.state}. The later steps did not run.`))));
      }
    }
  } catch (error) { toast('The connection dropped. The step in progress still finishes on the server. ' + message(error)); }
}
