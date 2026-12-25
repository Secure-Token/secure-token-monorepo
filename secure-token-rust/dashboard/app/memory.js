// @ts-check
import { app, get, post, del, query, isAdmin, project } from './api.js';
import { h, live, panel, heading, table, form, dialog, confirm, button, tabs, empty, note, facts, checks, tag, when, words, field, toast, clock } from './ui.js';

const KINDS = { context: 'Decision or context', code: 'Code', snapshot: 'Evidence summary', model: 'Model note' };

/** Published decisions carry a long generated path. @param {string|null} path */
const title = path => (!path ? 'Record without a path' : path.startsWith('decisions/') ? `Decision from task ${path.slice(10, 18)}` : path);

/** @param {string[]} path */
export default ([section]) => {
  const p = project();
  return [heading('Memory', p ? `${p.name} at commit ${p.current_commit.slice(0, 12)}` : 'What your team has recorded, and who can read it.'),
    tabs([['#/memory', 'Search'], ['#/memory/records', 'Project records'], ['#/memory/notes', 'Decision notes'], ['#/memory/map', 'Where data lives']], '#/memory' + (section ? '/' + section : '')),
    section === 'map' ? map() : !p ? empty(app.me.projects.some(x => x.access) ? 'Choose a project at the top of the page.' : 'You are not a member of a project yet, so there is no shared memory to show.') : section === 'records' ? records(p) : section === 'notes' ? notes(p) : search(p)];
};

function search(p) {
  if (!app.me.deployment.memory) return note('warn', 'Memory search is not configured on this gateway. It needs Qdrant and an embedding model. Decision notes still work.');
  const out = h('div', { class: 'form' });
  return h('div', { class: 'form' }, panel('Search project memory', [form([[{ name: 'query', label: 'Search for', required: true, limit: 2000 }, { name: 'collection', label: 'In', type: 'select', options: Object.entries(KINDS) }]], 'Search', async v => {
    const { matches } = await post(`/api/projects/${p.id}/memory/search`, { ...v, limit: 10 });
    out.replaceChildren(matches.length ? panel(`${matches.length} results`, h('ul', { class: 'links' }, matches.map(m => h('li', null, h('div', { class: 'form' }, h('button', { class: 'link', type: 'button', onclick: () => inspect(p, m.id) }, title(m.path)), h('pre', null, m.text)))))) : empty('Nothing at the current commit matches.', h('a', { href: '#/memory/records' }, 'Browse all records')));
  }), h('p', { class: 'muted small' }, 'Searches by meaning and by words, at the current commit only. A model answer that sounds informed does not prove memory was used. An agent task lists the records it was given.')]), out);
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

function records(p) {
  const state = { kind: '', history: false };
  const rows = [];
  let next = null;
  const reset = () => { rows.length = 0; next = null; view.refresh(); };
  const view = live(async () => {
    const r = await get(`/api/projects/${p.id}/memory` + query({ kind: state.kind, history: state.history || null, before: next }));
    rows.push(...r.rows);
    next = r.next;
    return [rows.length ? table([{ label: 'Text', cell: m => [h('button', { class: 'link', type: 'button', onclick: () => inspect(p, m.id) }, title(m.path)), h('div', { class: 'muted small' }, m.excerpt)] }, { label: 'Kind', cell: m => KINDS[m.kind] },
      { label: 'State', cell: m => (m.retired_at ? tag('', 'Retired') : !m.current ? tag('', 'Older commit') : m.embedded_at ? tag('active', 'Searchable') : m.author ? tag('failed', 'Vector missing') : tag('', 'Not recorded')) }, { label: 'Commit', cell: m => h('span', { class: 'id' }, m.commit.slice(0, 12)) }, { label: 'Added by', cell: m => m.author || 'Not recorded' }, { label: 'Added', cell: m => when(m.created_at) }], rows, { caption: 'Memory records' }) : empty(state.history ? 'Nothing has been indexed for this project.' : 'Nothing is indexed at the current commit.'),
    next ? button('Show older records', () => view.refresh()) : null, h('p', { class: 'muted small' }, `Updated ${clock(r.generated_at)}. A record marked “Vector missing” failed while it was being embedded. Add the same text again to repair it.`)];
  });
  const add = button('Add a record', () => dialog('Add to project memory', close => [note('warn', 'Every member of the project will be able to read this. Known secret patterns are removed, but check the text yourself.'), form([
    [{ name: 'collection', label: 'Kind', type: 'select', options: Object.entries(KINDS) }, { name: 'language', label: 'Language, for code', type: 'select', options: [['', 'Not code'], ...['rust', 'java', 'typescript', 'tsx', 'python'].map(x => /** @type {[string, string]} */ ([x, words(x)]))] }],
    { name: 'path', label: 'Path in the repository', hint: 'Optional, such as docs/billing.md.' }, { name: 'text', label: 'Text', type: 'textarea', required: true, limit: 256000 }], 'Add to memory', async v => {
    if (v.collection === 'code' && !v.language) throw new Error('Choose the language of the code.');
    await post(`/api/projects/${p.id}/memory`, { collection: v.collection, text: v.text, path: v.path || null, language: v.collection === 'code' ? v.language : null });
    close(); reset();
  }, { cancel: close })]), 'main');
  return panel('Project records', [h('div', { class: 'filters' }, field({ name: 'kind', label: 'Kind', type: 'select', options: [['', 'All'], ...Object.entries(KINDS)], onchange: e => { state.kind = /** @type {any} */ (e.target).value; reset(); } }),
    field({ name: 'history', label: 'Include older commits and retired records', type: 'checkbox', onchange: e => { state.history = /** @type {any} */ (e.target).checked; reset(); } })), view], { actions: app.me.deployment.memory ? add : null });
}

function notes(p) {
  let q = '';
  const AUDIENCE = { individual: 'Only you', group: 'Feature group', team: 'Project members' };
  const view = live(async () => {
    const [{ notes: rows }, detail, tasks] = await Promise.all([get(`/api/projects/${p.id}/decision-notes` + query({ q })), get('/api/projects/' + p.id), get('/api/tasks' + query({ project: p.id }))]);
    const mine = t => tasks.some(x => x.id === t && x.mine);
    return rows.length ? h('ul', { class: 'links' }, rows.map(n => h('li', null, h('div', { class: 'form' }, h('p', null, n.body), h('div', { class: 'actions muted small' }, tag('', n.scope === 'group' ? `Group: ${detail.groups.find(g => g.id === n.group_id)?.name || 'your group'}` : AUDIENCE[n.scope]), when(n.updated), mine(n.task) ? h('a', { href: '#/tasks/' + n.task }, 'Source task') : 'From another member’s accepted task',
      mine(n.task) ? button('Withdraw', () => confirm('Withdraw this note?', 'Nobody can read it from now on. If you also published it to project memory, that copy stays until an administrator retires it.', 'Withdraw note', async () => { await del(`/api/tasks/${n.task}/decision-notes` + query({ scope: n.scope, group_id: n.group_id })); view.refresh(); }), 'link') : null)))))
      : empty(q ? 'No note you can read matches.' : 'No notes you can read at the current commit. Save one from an accepted agent task.');
  });
  return panel('Decision notes', [form([{ name: 'q', label: 'Search your notes', limit: 512 }], 'Search', async v => { q = v.q; await view.refresh(); }), view,
    h('p', { class: 'muted small' }, 'Up to 40 notes at the current commit. A private note is hidden from everyone else, including reviewers and administrators. A group note disappears for someone as soon as they leave the group.')]);
}

const map = () => panel('Where each kind of data lives', [table([{ label: 'Data', cell: r => r[0] }, { label: 'Kept in', cell: r => r[1] }, { label: 'Who can read it', cell: r => r[2] }, { label: 'How it gets there', cell: r => r[3] }], [
  ['Project records', 'Text in PostgreSQL, vector in Qdrant', 'Members of the project', 'Added here, by script, or published from an accepted task'],
  ['Decision notes', 'PostgreSQL only. They have no vector', 'The audience chosen by the author', 'Saved from an accepted task'],
  ['Saved responses', 'PostgreSQL', 'Members of the project, through an identical request', 'The IDE sends x-team-memory, then the owner accepts the response'],
  ['Task drafts and reviews', 'PostgreSQL', 'The requester, and reviewers in the project', 'Agent workspace'],
  ['Evidence snapshots', 'PostgreSQL, and the archive if one is configured', 'The request’s owner and reviewers', 'Uploaded, or captured by the worker'],
  ['Source code', 'Git', 'Whoever has repository access', 'Your normal Git workflow'],
], { caption: 'Data map' }), h('p', { class: 'muted small' }, 'IDE conversations are not saved. The gateway keeps token counts, timings and identifiers for each request. A summary is shorter than its source, so open the original before you rely on a detail.')]);
