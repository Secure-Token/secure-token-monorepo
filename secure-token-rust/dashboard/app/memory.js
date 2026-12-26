// @ts-check
import { app, get, post, del, query, isAdmin, project, myTeam } from './api.js';
import { h, live, panel, heading, table, form, dialog, confirm, button, tabs, empty, note, facts, checks, tag, when, words, field, toast, clock } from './ui.js';
import { KIND, audience, browse, documentPage, readers, shelf, write } from './documents.js';
import { contextPage } from './context.js';

const KINDS = { context: 'Text from the repository', code: 'Code', snapshot: 'Evidence summary', model: 'Model note' };
const TABS = /** @type {[string, string][]} */ ([['#/memory', 'Project'], ['#/memory/team', 'Team'], ['#/memory/group', 'Feature group'], ['#/memory/personal', 'Personal'], ['#/memory/map', 'Where data lives']]);

/** Published decisions carry a long generated path. @param {string|null} path */
const title = path => (!path ? 'Record without a path' : path.startsWith('decisions/') ? `Decision from task ${path.slice(10, 18)}` : path === 'PROJECT_MEMORY.md' ? 'Project overview' : path);

/** @param {string[]} path */
export default ([section, id, version]) => {
  if (section === 'document' && id) return documentPage(id, version);
  if (section === 'context' && id) return contextPage(id);
  const p = project();
  return [heading('Memory', p ? h('span', null, `${p.name}, at commit `, h('span', { class: 'mono' }, p.current_commit.slice(0, 12))) : 'What was written down, and who can read it.'),
    tabs(TABS, '#/memory' + (section ? '/' + section : '')),
    ...(section === 'map' ? [map()] : !p ? [empty(app.me.projects.some(x => x.access) ? 'Choose a project at the top of the page.' : 'You are not a member of a project yet, so there is no shared memory to show.')]
      : section === 'team' ? [team(p)] : section === 'group' ? [group(p, id)] : section === 'personal' ? personal(p) : [projectPage(p)])];
};

const heads = (name, text, scope) => h('div', { class: 'head' }, h('div', null, h('h2', null, name), h('p', { class: 'muted' }, text)), h('div', { class: 'actions' }, audience(scope)));

/** Searches the page's own memory together with the project's. @param {any} p @param {any} choice @param {string} label */
function finder(p, choice, label) {
  const out = h('div', { class: 'form' });
  return panel(label, [form([{ name: 'query', label: 'Search for', required: true, limit: 2000 }], 'Search', async v => {
    const { matches, search, commit } = await post(`/api/projects/${p.id}/scoped-search`, { ...choice, query: v.query });
    out.replaceChildren(...[search === 'unavailable' ? note('warn', 'Search by meaning did not answer, so these results match words only.') : search === 'not_configured' ? note('', 'This gateway has no embedding model, so results match words only.') : null,
      matches.length ? h('ul', { class: 'links' }, matches.map(m => h('li', null, h('div', { class: 'form' }, h('div', { class: 'actions' }, m.document ? h('a', { href: '#/memory/document/' + m.document }, m.title) : h('button', { class: 'link', type: 'button', onclick: () => inspect(p, m.record) }, title(m.title)),
        h('span', { class: 'muted small' }, m.document ? `${KIND[m.kind]}, version ${m.version}` : `${KINDS[m.kind]}${m.line ? `, line ${m.line}` : ''}, commit ${commit.slice(0, 12)}`),
        m.applies === 'branch' ? tag('pending', `Proposal on ${m.branch}`) : null, tag('', { project: 'Project', team: 'Team', group: 'Feature group', individual: 'Personal' }[m.scope])), h('pre', null, m.text)))))
        : empty('Nothing you can read here matches.')].filter(Boolean));
  }), out]);
}

const projectPage = p => live(async () => {
  const s = await get(`/api/projects/${p.id}/sync`);
  const active = s.projections.find(x => x.state === 'active'), staged = s.projections.find(x => x.state === 'staging');
  const count = x => Object.entries(x.files).filter(([k]) => k !== 'skipped').reduce((a, [, n]) => a + n, 0);
  return [heads('Project memory', active ? `Read from ${s.branch} in the repository. Nobody edits it here.` : 'Facts about the code at the current commit.', { scope: 'project' }),
    panel('In step with the repository', [
      active ? facts([['Commit in use', [h('span', { class: 'mono' }, active.commit), ` on ${s.branch}`]], ['Updated', when(active.promoted_at)], ['Files indexed', String(active.files.ready || 0)], ['Files left out', active.files.skipped ? `${active.files.skipped}, such as images, lock files and secrets` : 'None']])
        : note('warn', 'This project has not been synced from its repository. What you see was added by hand or by script. ', isAdmin() ? 'Run scripts/memory_sync.py to connect it. The operations guide shows how.' : 'An administrator can connect it.'),
      s.announced ? note('warn', `The repository announced commit ${s.announced.commit.slice(0, 12)} on ${when(s.announced.at)}. It is not in memory yet. Until the next sync finishes, answers use ${s.commit.slice(0, 12)}.`) : null,
      staged ? note(s.failed.length ? 'bad' : '', `Commit ${staged.commit.slice(0, 12)} is being prepared: ${staged.files.ready || 0} of ${count(staged)} files are ready. The commit above stays in use until all are.`,
        s.failed.length ? [h('ul', null, s.failed.map(f => h('li', null, h('span', { class: 'mono' }, f.path), ': ', f.problem))), isAdmin() ? button('Try the failed files again', async () => { const { queued } = await post(`/api/projects/${p.id}/memory-jobs/repair`); toast(`${queued} jobs queued again.`); await app.render(); }) : null] : null) : null]),
    finder(p, {}, 'Search project memory'), records(p, !!active)].filter(Boolean);
});

const place = (scope, x, write) => ({ scope, [scope + '_id']: x.id, name: x.name, write });

const team = p => {
  const t = myTeam();
  if (!t) return empty('You are not in a team that works on this project, so there is no team memory to show. Administrators do not see it either, unless they are in the team.');
  const at = /** @type {any} */ (place('team', t, t.role !== 'viewer'));
  const several = p.teams.filter(x => x.mine).length > 1;
  return h('div', { class: 'form wide' }, heads(`${t.name} team`, several ? 'Choose another of your teams at the top of the page. Teams never see each other’s memory.' : 'Plans, designs and decisions this team shares. Other teams on the project cannot see them.', at),
    t.role === 'viewer' ? note('', 'You can read this team’s memory. A lead or administrator can let you write.') : null, finder(p, { team_id: t.id }, 'Search team and project memory'),
    h('div', { class: 'cols' }, shelf(p, at, 'Requirements', 'prd', 'No product requirements yet.'), shelf(p, at, 'Designs', 'sdd', 'No system designs yet.'), shelf(p, at, 'Plans', 'plan', 'No plans yet.')), browse(p, at));
};

const group = (p, chosen) => live(async () => {
  const { teams } = await get(`/api/projects/${p.id}/memory-scopes`);
  const groups = teams.flatMap(t => t.groups.map(g => ({ ...g, team: t })));
  const g = groups.find(x => x.id === chosen) || groups.find(x => x.team.id === app.team) || groups[0];
  if (!g) return empty('You are not in a feature group in this project. Agents you run use no group memory. An administrator can add you to one.');
  const at = /** @type {any} */ (place('group', g, g.team.role !== 'viewer'));
  return [heads(g.name, `A feature group of the ${g.team.name} team. Leaving the group or the team ends access at once.`, at),
    groups.length > 1 ? h('div', { class: 'filters' }, field({ name: 'group', label: 'Feature group', type: 'select', value: g.id, options: groups.map(x => [x.id, x.name]), onchange: e => { location.hash = '#/memory/group/' + /** @type {any} */ (e.target).value; } })) : null,
    finder(p, { team_id: g.team.id, group_id: g.id }, 'Search group, team and project memory'),
    h('div', { class: 'cols' }, shelf(p, at, 'Decisions', 'decision', 'No decisions yet.'), shelf(p, at, 'Blockers', 'blocker', 'Nothing is blocking the group.'), shelf(p, at, 'Handoffs', 'handoff', 'No handoffs yet.')), browse(p, at)].filter(Boolean);
});

const personal = p => {
  const at = /** @type {any} */ ({ scope: 'individual', name: 'you', write: true });
  return [heads('Personal memory', 'Your notes, preferences and work on this project. Teammates, reviewers and administrators cannot open it.', at), finder(p, { team_id: myTeam()?.id || null, individual: true }, 'Search everything you can read'), browse(p, at), history(p)];
};

const WORK = { task: 'Agent task', request: 'Model request', document: 'Document' };
const STATUS = { proposed: 'Proposed, not verified', verified: 'Verified, waiting for your decision', accepted: 'Accepted', rejected: 'Rejected', changes_requested: 'Changes requested', ready: 'Not started', running: 'Running', blocked: 'Stopped' };
function history(p) {
  const rows = [];
  let next = null;
  const view = live(async () => {
    const r = await get(`/api/projects/${p.id}/work-history` + query({ before: next }));
    rows.push(...r.rows);
    next = r.next;
    const place = { task: '#/tasks/', request: '#/usage/requests/', document: '#/memory/document/' };
    return [rows.length ? table([{ label: 'When', cell: w => when(w.at) }, { label: 'What', cell: w => WORK[w.type] }, { label: 'Item', cell: w => h('a', { href: place[w.type] + w.id }, w.text || 'Open') },
      { label: 'Result', cell: w => (w.type === 'document' ? `Version ${w.version}, saved to ${{ individual: 'personal', group: 'feature-group', team: 'team' }[w.scope]} memory` : [tag(w.status, STATUS[w.status]), w.executed ? tag('good', 'Tests were run') : null]) },
      { label: 'Memory used', cell: w => (w.manifest ? h('a', { href: '#/memory/context/' + w.manifest }, 'See what it was given') : '') }], rows, { caption: 'Your work' }) : empty('No work in this project yet.'),
    next ? button('Show earlier work', () => view.refresh()) : null];
  });
  return panel('Your work', [view, h('p', { class: 'muted small' }, 'A model’s answer is a proposal until someone verifies it. “Tests were run” appears only when a trusted runner reported it. Conversations are not saved.')]);
}

/** @param {any} p @param {string} record */
async function inspect(p, record) {
  const r = await get(`/api/projects/${p.id}/memory/${record}`);
  dialog('Record', close => [
    h('h3', null, 'Can a search return it?'), checks(r.retrieval),
    h('pre', { tabindex: '0' }, r.content.text),
    facts([['Why you can read it', `You are a member of ${r.project}. Every member of the project can read this record.`], ['Kind', KINDS[r.kind]], ['Path', r.content.path || 'None'], ['Line', r.content.line ?? 'None'],
      ['Organization', r.organization], ['Team', r.team], ['Commit', h('span', { class: 'mono' }, r.commit)], ['Added by', r.author || 'Not recorded'], ['Added', when(r.created_at)],
      ['Embedding', r.embedded_at ? `${r.embedding_model}, ${when(r.embedded_at)}` : 'Not recorded'],
      ['Published from', r.source_task ? (r.source_task.readable ? h('a', { href: '#/tasks/' + r.source_task.id, onclick: close }, `Task ${r.source_task.id.slice(0, 8)}, attempt ${r.source_task.version}`) : 'An accepted agent task of another member') : 'Indexed directly'],
      ['Content hash', h('span', { class: 'mono' }, r.hash)]]),
    isAdmin() && !r.retired_at ? h('div', { class: 'actions' }, button('Retire this record', () => confirm('Retire this record?', 'It stops appearing in searches and in model context now, and its vector is deleted. The text stays in the database for the audit trail. Saved responses in this project can no longer be reused, because they may have been built from it.', 'Retire record', async () => {
      const done = await del(`/api/projects/${p.id}/memory/${record}`);
      if (!done.vector_removed) toast('Retired. The vector could not be deleted now, but the record can no longer be returned.');
      close(); await app.render();
    }), 'danger')) : null]);
}

/** @param {any} p @param {boolean} synced */
function records(p, synced) {
  const state = { kind: '', history: false };
  const rows = [];
  let next = null;
  const reset = () => { rows.length = 0; next = null; view.refresh(); };
  const view = live(async () => {
    const r = await get(`/api/projects/${p.id}/memory` + query({ kind: state.kind, history: state.history || null, before: next }));
    rows.push(...r.rows);
    next = r.next;
    return [rows.length ? table([{ label: 'Text', cell: m => [h('button', { class: 'link', type: 'button', onclick: () => inspect(p, m.id) }, title(m.path)), h('div', { class: 'muted small' }, m.excerpt)] }, { label: 'Kind', cell: m => KINDS[m.kind] },
      { label: 'State', cell: m => (m.retired_at ? tag('', 'Retired') : !m.current ? tag('', 'Older commit') : m.embedded_at ? tag('active', 'Searchable') : m.author ? tag('failed', 'Vector missing') : tag('active', 'Searchable')) }, { label: 'Commit', cell: m => h('span', { class: 'id' }, m.commit.slice(0, 12)) }, { label: 'Added by', cell: m => m.author || 'Not recorded' }, { label: 'Added', cell: m => when(m.created_at) }], rows, { caption: 'Memory records' }) : empty(state.history ? 'Nothing has been indexed for this project.' : 'Nothing is indexed at the current commit.'),
    next ? button('Show older records', () => view.refresh()) : null, h('p', { class: 'muted small' }, `Updated ${clock(r.generated_at)}. A record marked “Vector missing” failed while it was being embedded. Add the same text again to repair it.`)];
  });
  const add = button('Add a record', () => dialog('Add to project memory', close => [note('warn', 'Every member of the project will be able to read this. Known secret patterns are removed, but check the text yourself.'), form([
    [{ name: 'collection', label: 'Kind', type: 'select', options: Object.entries(KINDS) }, { name: 'language', label: 'Language, for code', type: 'select', options: [['', 'Not code'], ...['rust', 'java', 'typescript', 'tsx', 'python'].map(x => /** @type {[string, string]} */ ([x, words(x)]))] }],
    { name: 'path', label: 'Path in the repository', hint: 'Optional, such as docs/billing.md.' }, { name: 'text', label: 'Text', type: 'textarea', required: true, limit: 256000 }], 'Add to memory', async v => {
    if (v.collection === 'code' && !v.language) throw new Error('Choose the language of the code.');
    await post(`/api/projects/${p.id}/memory`, { collection: v.collection, text: v.text, path: v.path || null, language: v.collection === 'code' ? v.language : null });
    close(); reset();
  }, { cancel: close })]), 'main');
  return panel('Records at this commit', [h('div', { class: 'filters' }, field({ name: 'kind', label: 'Kind', type: 'select', options: [['', 'All'], ...Object.entries(KINDS)], onchange: e => { state.kind = /** @type {any} */ (e.target).value; reset(); } }),
    field({ name: 'history', label: 'Include older commits and retired records', type: 'checkbox', onchange: e => { state.history = /** @type {any} */ (e.target).checked; reset(); } })), view], { actions: app.me.deployment.memory && !synced ? add : null });
}

const map = () => panel('Where each kind of data lives', [table([{ label: 'Data', cell: r => r[0] }, { label: 'Kept in', cell: r => r[1] }, { label: 'Who can read it', cell: r => r[2] }, { label: 'How it gets there', cell: r => r[3] }], [
  ['Project memory', 'Text in PostgreSQL, vectors in Qdrant', 'Members of the project', 'Synced from the integrated branch. Projects without a sync accept records by hand'],
  ['Team documents', 'Text and every version in PostgreSQL, vectors in Qdrant', 'Members of that team who are on the project', 'Written here, or shared from an accepted task'],
  ['Feature-group documents', 'The same', 'Members of the group, while they are also in its team', 'Written here, or shared from an accepted task'],
  ['Personal documents', 'The same', 'Only you. Someone who runs the database can read what it stores', 'Written here, or kept from an accepted task'],
  ['Search results', 'Redis for up to a minute, as identifiers without text', 'Nobody reads them directly. Access is checked again each time', 'Made by searches and agent runs'],
  ['Record of what a model was given', 'PostgreSQL for 90 days, as identifiers without text', 'Whoever made the request', 'Made before each request that names a project'],
  ['Saved responses', 'PostgreSQL', 'People with the same access, through an identical request', 'The IDE sends x-team-memory, then the owner accepts the response'],
  ['Task drafts and reviews', 'PostgreSQL', 'The requester, and reviewers who may read all the memory a draft used', 'Agent workspace'],
  ['Evidence snapshots', 'PostgreSQL, and the archive if one is configured', 'The request’s owner and reviewers', 'Uploaded, or captured by the worker'],
  ['Source code', 'Git', 'Whoever has repository access', 'Your normal Git workflow'],
], { caption: 'Data map' }), h('p', { class: 'muted small' }, 'IDE conversations are not saved. The gateway keeps token counts, timings and identifiers for each request. A summary is shorter than its source, so open the original before you rely on a detail.')]);
