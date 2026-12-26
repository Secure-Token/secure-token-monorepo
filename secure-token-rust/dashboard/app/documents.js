// @ts-check
// Team, feature-group and personal documents: lists, one document with its history, and the forms that change it.
import { get, post, del, query, project } from './api.js';
import { h, live, panel, heading, table, form, dialog, confirm, button, empty, note, facts, tag, when, field, toast } from './ui.js';

/** @typedef {{scope: 'team'|'group'|'individual', team_id?: string, group_id?: string, name: string, write: boolean}} Place */

export const KIND = {
  prd: 'Product requirements', frd: 'Functional requirements', sdd: 'System design', plan: 'Plan', architecture: 'Architecture', decision: 'Decision', milestone: 'Milestone',
  blocker: 'Blocker', handoff: 'Handoff', summary: 'Summary', note: 'Note', preference: 'Preference',
};
/** These need another person's approval before a team or group uses them. */
const REVIEWED = ['frd', 'prd', 'sdd', 'plan', 'architecture', 'decision', 'milestone'];
const STATE = { draft: 'Draft', review: 'In review', approved: 'Approved', recorded: 'Recorded', rejected: 'Changes requested', superseded: 'Replaced' };
const INDEX = { queued: 'Waiting to be indexed', indexing: 'Being indexed', ready: 'Indexed', failed: 'Indexing failed' };
const LIMIT = 256 * 1024;

/** Who can read something, in the words used everywhere. @param {{scope: string, team?: string, group?: string, name?: string}} d */
export const readers = d => (d.scope === 'individual' ? 'Only you' : d.scope === 'group' ? `Members of ${d.group || d.name}` : d.scope === 'team' ? `Members of ${d.team || d.name} team` : 'Members of this project');
export const audience = d => h('span', { class: 'tag audience' }, readers(d));

const placed = place => ({ scope: place.scope, team_id: place.team_id || null, group_id: place.group_id || null });
const kinds = place => Object.entries(KIND).filter(([k]) => k !== 'preference' || place.scope === 'individual');

/** @param {any} d */
const state = d => (d.state === 'withdrawn' ? tag('', 'Withdrawn') : d.stale_source_at ? tag('stale', 'Source changed') : [tag(d.version_state, STATE[d.version_state]),
  d.current_version && d.latest_version > d.current_version ? h('div', { class: 'muted small' }, `Version ${d.latest_version} is not in use yet`) : null]);
const index = d => (!d.indexing ? h('span', { class: 'muted' }, d.current_version ? 'Words only' : 'After approval') : tag(d.indexing.state, INDEX[d.indexing.state]));

/** @param {any} p @param {Place} place */
export function browse(p, place) {
  const filter = { q: '', kind: '', status: '', history: false };
  const rows = [];
  let next = null;
  const reset = () => { rows.length = 0; next = null; return view.refresh(); };
  const view = live(async () => {
    const r = await get(`/api/projects/${p.id}/documents` + query({ scope: place.scope, team_id: place.team_id, group_id: place.group_id, ...filter, history: filter.history || null, before: next }));
    rows.push(...r.rows);
    next = r.next;
    const narrowed = filter.q || filter.kind || filter.status;
    return [rows.length ? table([
      { label: 'Title', cell: d => h('a', { href: '#/memory/document/' + d.id }, d.title) }, { label: 'Type', cell: d => KIND[d.kind] }, { label: 'State', cell: state },
      { label: 'Version', num: true, cell: d => d.version }, { label: 'Written by', cell: d => (d.mine && place.scope === 'individual' ? 'You' : d.author) }, { label: 'Changed', cell: d => when(d.updated_at) }, { label: 'Search', cell: index },
    ], rows, { caption: 'Documents' }) : empty(narrowed ? 'Nothing here matches.' : place.scope === 'individual' ? 'You have not saved anything for this project yet.' : `${place.name} has no documents for this project yet.`),
    next ? button('Show older documents', () => view.refresh()) : null];
  });
  const pick = (name, label, options) => field({ name, label, type: 'select', options, onchange: e => { filter[name] = /** @type {any} */ (e.target).value; reset(); } });
  return panel(place.scope === 'individual' ? 'Your notes and preferences' : 'All documents', [
    form([{ name: 'q', label: 'Find by title or words', limit: 512 }], 'Find', async v => { filter.q = v.q; await reset(); }),
    h('div', { class: 'filters' }, pick('kind', 'Type', [['', 'All types'], ...kinds(place)]),
      pick('status', 'State', [['', 'Any state'], ...['draft', 'review', 'approved', 'recorded', 'rejected'].map(s => /** @type {[string, string]} */ ([s, STATE[s]])), ['stale', 'Source changed'], ['withdrawn', 'Withdrawn'], ['index_failed', 'Indexing failed']]),
      field({ name: 'history', label: 'Include withdrawn documents', type: 'checkbox', onchange: e => { filter.history = /** @type {any} */ (e.target).checked; reset(); } })), view],
  { actions: place.write ? button('Write a document', () => write(p, place), 'main') : null });
}

/** The newest few of one type, for a team's plans or a group's workspace. @param {any} p @param {Place} place @param {string} title @param {string} kind @param {string} none */
export const shelf = (p, place, title, kind, none) => panel(title, live(async () => {
  const { rows } = await get(`/api/projects/${p.id}/documents` + query({ scope: place.scope, team_id: place.team_id, group_id: place.group_id, kind, limit: 5 }));
  return rows.length ? h('ul', { class: 'links' }, rows.map(d => h('li', null, h('a', { href: '#/memory/document/' + d.id }, d.title), h('span', null, state(d))))) : empty(none);
}), { actions: place.write ? button('Add', () => write(p, place, kind)) : null });

/** A file is read in the browser into the text box, so the author sees exactly what will be saved. */
function importer() {
  const problem = h('span', { class: 'error', role: 'alert', hidden: true });
  const pick = h('input', { type: 'file', id: 'import-file', accept: '.md,.markdown,.txt,text/markdown,text/plain', 'aria-describedby': 'import-hint', onchange: async () => {
    const file = pick.files[0], owner = pick.form;
    const fail = text => { problem.textContent = text; problem.hidden = !text; };
    fail('');
    if (!file) return;
    if (!/\.(md|markdown|txt)$/i.test(file.name)) return fail('Only Markdown and plain text files can be imported.');
    if (file.size > LIMIT) return fail('The file is larger than 256 KB. Split it into smaller documents.');
    let text;
    try { text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()); } catch { return fail('The file is not UTF-8 text.'); }
    if (!text.trim()) return fail('The file is empty.');
    owner.elements.namedItem('body').value = text;
    const title = owner.elements.namedItem('title');
    if (title && !title.value) title.value = (/^#\s+(.+)$/m.exec(text)?.[1] || file.name.replace(/\.[^.]+$/, '')).slice(0, 200);
  } });
  return h('div', { class: 'field' }, h('label', { for: 'import-file' }, 'Import a file'), pick, h('span', { class: 'hint', id: 'import-hint' }, 'Optional. Markdown or plain text in UTF-8, up to 256 KB. Its text appears below for you to check.'), problem);
}
/** @type {import('./ui.js').Field[]} */
const TEXT = [{ name: 'title', label: 'Title', required: true, limit: 200 }, { name: 'body', label: 'Text', type: 'textarea', required: true, hint: 'Markdown is kept as you type it.' }];

/** @param {any} p @param {Place} place @param {string} [kind] */
export function write(p, place, kind) {
  const mine = place.scope === 'individual';
  dialog(mine ? 'Write a private note' : `Write for ${place.name}`, close => [
    h('p', null, 'Who can read it: ', audience(place)),
    mine ? null : h('p', { class: 'muted small' }, 'Requirements, designs, plans, architecture, decisions and milestones are used only after someone else approves them. Notes, blockers, handoffs and summaries are used at once.'),
    form([{ name: 'kind', label: 'Type', type: 'select', options: kinds(place), value: kind || (mine ? 'note' : 'plan') }, importer(), ...TEXT,
      [{ name: 'applies', label: 'Applies to', type: 'select', options: [['any', 'The project in general'], ['commit', `Only commit ${p.current_commit.slice(0, 12)}`], ['branch', 'A feature branch, as a proposal']] },
        { name: 'branch', label: 'Branch name', limit: 255, hint: 'Only for a feature branch.' }],
      { name: 'retain_days', label: 'Delete after, in days', type: 'number', min: 1, max: 3650, hint: 'Optional. Leave it empty to keep it.' },
      ...(mine ? [/** @type {any} */ ({ name: 'local', label: 'Use only with models inside your network', type: 'checkbox', value: true, hint: 'Never sent to an outside model provider.' })] : [{ name: 'submit', label: 'Ask for review now', type: 'checkbox', value: true, hint: 'Otherwise it stays a draft.' }]),
    ], 'Save', async v => {
      if (v.applies === 'branch' && !v.branch) throw new Error('Enter the branch name.');
      const made = await post(`/api/projects/${p.id}/documents`, { ...placed(place), kind: v.kind, title: v.title, body: v.body, applies: v.applies, branch: v.applies === 'branch' ? v.branch : null, commit_sha: v.applies === 'commit' ? p.current_commit : null,
        retain_days: v.retain_days, data_class: mine && !v.local ? 'internal' : null, submit: mine || v.submit });
      close();
      location.hash = '#/memory/document/' + made.id;
    }, { cancel: close })]);
}

/** @param {string} id @param {string} [version] */
export const documentPage = (id, version) => {
  const view = live(async () => {
    const d = await get(`/api/documents/${id}` + query({ version }));
    const p = project()?.id === d.project_id ? project() : null;
    const act = async (path, body, said) => { await post(`/api/documents/${id}/${path}`, body); if (said) toast(said); version = undefined; await view.refresh(); };
    const old = d.version !== (d.current_version ?? d.latest_version);
    const pinned = { version: d.latest_version, hash: d.latest_hash };
    const home = d.scope === 'individual' ? 'personal' : d.scope;
    const edit = () => dialog('Write a new version', close => [h('p', null, `Version ${d.latest_version} stays in the history.`), form([importer(), { ...TEXT[0], value: d.title }, { ...TEXT[1], value: d.body }, { name: 'change_note', label: 'What changed, and why', limit: 500 },
      ...(d.scope === 'individual' ? [] : [/** @type {any} */ ({ name: 'submit', label: 'Ask for review now', type: 'checkbox', value: true })])], 'Save version', async v => {
      await act('versions', { expected: d.latest_version, title: v.title, body: v.body, change_note: v.change_note || null, submit: d.scope === 'individual' || v.submit }); close();
    }, { cancel: close })]);
    const review = () => dialog(`Review version ${d.latest_version}`, close => [h('pre', { tabindex: '0' }, d.version === d.latest_version ? d.body : 'Open the latest version first.'),
      form([{ name: 'approve', label: 'Your decision', type: 'select', options: [['yes', 'Approve'], ['no', 'Ask for changes']] }, { name: 'note', label: 'Reason', limit: 2000, hint: `Everyone who can read the document sees this: ${readers(d).toLowerCase()}.` }], 'Save review', async v => {
        if (v.approve === 'no' && !v.note) throw new Error('Say what has to change.');
        await act('review', { ...pinned, approve: v.approve === 'yes', note: v.note || null }, v.approve === 'yes' ? 'Approved. Agents in this audience can use it now.' : 'Sent back to the author.'); close();
      }, { cancel: close })]);
    return [
      heading(d.title, h('span', null, KIND[d.kind], ' · ', d.project, ' · ', h('a', { href: '#/memory/' + home }, `Back to ${d.scope === 'individual' ? 'personal memory' : d.team && d.scope === 'team' ? d.team : d.group}`)), [
        d.can.edit && !old ? button('Write a new version', edit) : null, d.can.submit ? button('Ask for review', () => act('submit', { version: d.latest_version }, 'Waiting for a reviewer.'), 'main') : null,
        d.can.review ? button('Review', review, 'main') : null, d.can.share && p && d.current_version ? button('Share a copy', () => share(p, d)) : null]),
      h('div', { class: 'actions' }, audience(d), state(d), d.indexing ? index(d) : null),
      old ? note('warn', `This is version ${d.version}, which is ${STATE[d.version_state].toLowerCase()}. `, h('a', { href: '#/memory/document/' + id }, 'Open the version in use')) : null,
      d.latest_state === 'review' && !d.can.review && d.state === 'active' ? note('', [d.scope === 'team' ? 'Waiting for a team lead to approve it.' : 'Waiting for another member of the group to approve it.', d.can.self_review ? ' You cannot approve your own document.' : null]) : null,
      d.stale_source_at ? note('warn', `The text this was copied from changed ${when(d.stale_source_at)}. Agents do not use this copy until someone checks it and saves a new version.`) : null,
      d.built_from_group ? note('warn', 'This was written from feature-group memory. The team can read it only after a group member approves it.') : null,
      d.state === 'withdrawn' ? note('', 'Withdrawn. It is kept for its readers and no longer used by search or agents.') : null,
      d.indexing?.state === 'failed' ? note('bad', `Indexing failed after ${d.indexing.attempts} attempts: ${d.indexing.problem || 'no reason recorded'}. Search by words still finds it. `, button('Try again', () => act('reindex', undefined, 'Queued again.'), 'link')) : null,
      panel('Text', h('pre', { class: 'text', tabindex: '0' }, d.body)),
      h('div', { class: 'cols' },
        panel('About this document', facts([
          ['Who can read it', readers(d)], ['Why you can', d.scope === 'individual' ? 'You wrote it. Nobody else can open it, including administrators.' : d.scope === 'group' ? `You are in ${d.group}, in its team, and in this project.` : `You are in the ${d.team} team and in this project.`],
          ['Written by', d.author], ['Saved', when(d.version_at)], ['Reviewed by', d.reviewed_by ? `${d.reviewed_by}, ${when(d.reviewed_at)}` : undefined], ['Review note', d.review_note || undefined],
          ['Applies to', d.applies === 'branch' ? `A proposal on branch ${d.branch}` : d.applies === 'commit' ? [h('span', { class: 'mono' }, d.commit.slice(0, 12)), d.commit === d.current_commit ? ', the current commit' : ', an older commit. Agents no longer use it'] : 'The project in general'],
          ['Source', d.source_task ? h('a', { href: '#/tasks/' + d.source_task }, 'An accepted agent task') : d.source_document ? (d.source_document.id ? h('a', { href: '#/memory/document/' + d.source_document.id }, `A copy of version ${d.source_document.version}`) : 'Copied from a document that is not shared with you') : 'Written here'],
          ['Models', d.data_class === 'local_only' ? 'Only models inside your network' : 'Any model the project uses'], ['Deleted on', d.retain_until ? when(d.retain_until) : undefined],
          ['Search', d.indexing ? INDEX[d.indexing.state] : d.current_version ? 'By words only' : 'After approval'], ['Content hash', h('span', { class: 'mono' }, d.hash.slice(0, 16))]])),
        panel('Versions', table([{ label: 'Version', num: true, cell: v => (v.version === d.version ? v.version : h('a', { href: `#/memory/document/${id}/${v.version}` }, v.version)) }, { label: 'State', cell: v => tag(v.state, STATE[v.state]) }, { label: 'By', cell: v => v.author },
          { label: 'Saved', cell: v => when(v.at) }, { label: 'Change', cell: v => [v.change_note, v.review_note ? h('div', { class: 'muted small' }, 'Review: ', v.review_note) : null] }], d.versions, { caption: 'Versions' }))),
      d.can.withdraw || d.can.delete ? panel('Stop using it', [h('p', { class: 'muted' }, 'Withdrawing keeps the text for its readers. Deleting erases the text, every version and its search data.'), h('div', { class: 'actions' },
        d.can.withdraw ? button('Withdraw', () => confirm('Withdraw this document?', 'Search and agents stop using it now. Its readers can still open it. Answers saved with it are no longer reused, and copies made from it are marked for checking.', 'Withdraw', () => act('withdraw'))) : null,
        d.can.delete ? button('Delete permanently', () => confirm('Delete this document permanently?', 'The text of every version is erased now and cannot be recovered here. Its search data is removed right after. Backups you made earlier still contain it.', 'Delete permanently', async () => {
          await del('/api/documents/' + id); toast('Deleted.'); location.hash = '#/memory/' + home;
        }), 'danger') : null)]) : null,
    ].filter(Boolean);
  });
  return [view];
};

/** Places the signed-in person may write to, other than the document's own. @param {any} reach @param {any} d */
const targets = (reach, d) => reach.teams.filter(t => t.role !== 'viewer').flatMap(t => [
  ...(d.scope === 'individual' ? t.groups.map(g => ({ scope: 'group', group_id: g.id, name: g.name })) : []),
  ...(d.scope === 'individual' || d.team_id === t.id || t.groups.some(g => g.id === d.group_id) ? [{ scope: 'team', team_id: t.id, name: t.name }] : [])]);

/** @param {any} p @param {any} d */
async function share(p, d) {
  const places = targets(await get(`/api/projects/${p.id}/memory-scopes`), d);
  dialog('Share a copy', close => (places.length ? [
    h('p', null, 'The original stays as it is. Only the text you confirm here is copied.'),
    form([{ name: 'to', label: 'Who will read it', type: 'select', options: places.map((x, i) => [String(i), readers(x)]) }, { name: 'kind', label: 'Type', type: 'select', options: kinds({ scope: 'team' }), value: d.kind === 'preference' ? 'note' : d.kind },
      { ...TEXT[0], value: d.title }, { ...TEXT[1], value: d.body, hint: 'Remove anything these readers should not see.' }], 'Preview', async v => {
      const to = places[Number(v.to)];
      dialog('Check what they will read', shut => [h('p', null, 'Who will read it: ', audience(to)), h('h3', null, v.title), h('pre', { tabindex: '0' }, v.body),
        d.scope === 'group' && to.scope === 'team' ? note('', 'This comes from group memory, so another group member has to approve it before the team can read it.') : REVIEWED.includes(v.kind) ? note('', 'This type is used only after someone else approves it.') : null,
        form([{ name: 'consent', label: 'I checked this text and I may share it with these people', type: 'checkbox' }], 'Share this text', async c => {
          if (!c.consent) throw new Error('Tick the box to confirm.');
          const made = await post(`/api/documents/${d.id}/publish`, { version: d.current_version, scope: to.scope, team_id: to.team_id || null, group_id: to.group_id || null, kind: v.kind, title: v.title, body: v.body, consent: true });
          shut(); close(); location.hash = '#/memory/document/' + made.id;
        }, { cancel: shut })]);
    }, { cancel: close })] : empty('You are not in a team or group you can share this with.')));
}
