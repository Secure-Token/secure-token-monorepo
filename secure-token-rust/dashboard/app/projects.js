// @ts-check
import { app, get, post, put, del, isAdmin, setScope } from './api.js';
import { h, live, panel, heading, table, form, dialog, confirm, button, role, id, empty, note, facts, copy, code, number, tag, when } from './ui.js';

const sha = v => (/^[0-9a-f]{40}$/i.test(v) ? null : 'Enter the full 40-character commit SHA. Run git rev-parse HEAD to get it.');

/** @param {string[]} path */
export default ([open]) => (open ? detail(open) : list());

function list() {
  const create = button('Create project', async () => {
    const teams = await get('/api/teams');
    dialog('Create a project', close => (teams.length ? form([
      { name: 'name', label: 'Project name', required: true, limit: 120 },
      { name: 'team_id', label: 'Team', type: 'select', options: teams.map(t => [t.id, t.name]), value: app.team || undefined },
      { name: 'commit', label: 'Current commit', required: true, limit: 40, check: sha, hint: 'Memory is tied to this commit. Run git rev-parse HEAD in the repository.' },
    ], 'Create project', async v => { const made = await post('/api/projects', v); setScope(v.team_id, made.id); close(); location.hash = '#/projects/' + made.id; await app.render(); }, { cancel: close })
      : empty('Create a team first.', h('a', { href: '#/people' }, 'Go to teams'))));
  }, 'main');
  return [heading('Projects', 'A project ties members, memory and usage to one repository and one current commit.', isAdmin() ? create : null),
    panel('All projects you can see', app.me.projects.length ? table([
      { label: 'Project', cell: p => (p.access ? h('a', { href: '#/projects/' + p.id }, p.name) : p.name) }, { label: 'Team', cell: p => p.team },
      { label: 'Your access', cell: p => (p.access ? tag('active', 'Member') : tag('', 'Not a member')) }, { label: 'People', num: true, cell: p => p.members },
      { label: 'Current commit', cell: p => (p.current_commit ? h('span', { class: 'id' }, p.current_commit.slice(0, 12)) : h('span', { class: 'muted' }, 'Members only')) }, { label: 'Project ID', cell: p => id(p.id, 'Project ID') },
    ], app.me.projects, { caption: 'Projects' }) : empty(isAdmin() ? 'No projects yet.' : 'You are not a member of a project yet. Ask an administrator to add you.'))];
}

/** @param {string} project */
const detail = project => live(async () => {
  const p = await get('/api/projects/' + project);
  const [people, contracts, sync, allTeams] = await Promise.all([get('/api/members'), get(`/api/projects/${project}/contracts`), get(`/api/projects/${project}/sync`), get('/api/teams')]);
  const synced = sync.projections.some(x => x.state === 'active');
  const others = allTeams.filter(t => !p.teams.some(x => x.id === t.id));
  const admin = isAdmin();
  const outside = people.filter(x => x.active && !p.people.some(y => y.id === x.id));
  const settings = () => dialog('Project settings', close => form([
    { name: 'name', label: 'Project name', value: p.name, required: true, limit: 120 },
    [{ name: 'repository_url', label: 'Repository URL', value: p.repository_url || '', limit: 512, check: v => (v.startsWith('https://') ? null : 'Use the https:// address without a user name or token.') },
      { name: 'default_branch', label: 'Default branch', value: p.default_branch || '', limit: 255 }],
    { name: 'daily_budget', label: 'Daily token budget for this project', type: 'number', min: 0, value: p.daily_budget ?? '', hint: 'Leave empty for no project limit. The gateway refuses requests above it with status 429.' },
  ], 'Save settings', async v => {
    await put('/api/projects/' + project, { name: v.name, ...(v.repository_url ? { repository_url: v.repository_url } : {}), ...(v.default_branch ? { default_branch: v.default_branch } : {}), ...(v.daily_budget === null ? { clear_daily_budget: true } : { daily_budget: v.daily_budget }) });
    close(); await app.render();
  }, { cancel: close }));
  const advance = () => dialog('Move to a new commit', close => [
    note('warn', 'Memory indexed for the current commit stops appearing in searches as soon as you move. Index the content again for the new commit. Nothing is indexed automatically.'),
    form([{ name: 'commit', label: 'New commit', required: true, limit: 40, check: sha }], 'Move project', async v => { await put(`/api/projects/${project}/commit`, { expected: p.current_commit, commit: v.commit }); close(); await app.render(); }, { cancel: close })]);
  const group = g => dialog(g ? 'Rename group' : 'Create a feature group', close => form([{ name: 'name', label: 'Group name', value: g?.name, required: true, limit: 120 }, ...(g ? [] : [/** @type {any} */ ({ name: 'team_id', label: 'Team', type: 'select', options: p.teams.map(t => [t.id, t.name]), hint: 'Only people in this team can join the group.' })])], g ? 'Save name' : 'Create group', async v => {
    if (g) await put(`/api/projects/${project}/groups/${g.id}`, v); else await post(`/api/projects/${project}/groups`, v);
    close(); view().refresh();
  }, { cancel: close }));
  const view = () => /** @type {any} */ (document.querySelector('#main > .form'));
  const member = (g, user, active) => post(`/api/projects/${project}/feature-members`, { group_id: g.id, user_id: user, active });
  const free = g => p.people.filter(x => !g.people.some(y => y.id === x.id) && people.find(y => y.id === x.id)?.teams.some(t => t.id === g.team_id));
  return [
    heading(p.name, h('span', null, p.team, ' · ', h('a', { href: '#/projects' }, 'All projects')), admin ? [button('Settings', settings), synced ? null : button('Move to a new commit', advance)] : null),
    h('div', { class: 'cols' },
      panel('Repository and limits', facts([
        ['Repository', p.repository_url ? h('a', { href: p.repository_url, rel: 'noreferrer noopener', target: '_blank' }, p.repository_url) : 'Not set'], ['Default branch', p.default_branch || 'Not set'],
        ['Current commit', h('button', { class: 'link id', type: 'button', onclick: () => copy(p.current_commit, 'Commit copied') }, p.current_commit)],
        ['Memory', synced ? h('a', { href: '#/memory' }, 'Synced from the repository') : 'Not synced from the repository'],
        ['Daily budget', p.daily_budget === null ? 'No project limit' : number(p.daily_budget) + ' tokens'], ['Team ID', id(p.team_id, 'Team ID')], ['Project ID', id(p.id, 'Project ID')]])),
      panel('People with access', table([{ label: 'Name', cell: x => x.name }, { label: 'Role', cell: x => role(x.role) },
        ...(admin ? [{ label: 'Actions', cell: x => button('Remove', () => confirm(`Remove ${x.name} from ${p.name}?`, 'They lose access to this project’s memory, tasks and model scope now, and leave its feature groups.', 'Remove from project', async () => { await del(`/api/projects/${project}/members/${x.id}`); await app.render(); }), 'link') }] : [])], p.people, { caption: 'Project members' }), {
        actions: admin && outside.length ? button('Add person', () => dialog(`Give access to ${p.name}`, close => form([{ name: 'user', label: 'Person', type: 'select', options: outside.map(x => [x.id, x.name]) }, { name: 'team', label: 'Through team', type: 'select', options: p.teams.map(t => [t.id, t.name]), hint: 'They join this team if they are not in it yet, and can read its memory.' }], 'Give access', async v => { await put(`/api/projects/${project}/members/${v.user}?team=${v.team}`); close(); await app.render(); }, { cancel: close }))) : null })),
    panel('Teams on this project', h('ul', { class: 'links' }, p.teams.map(t => h('li', null, h('a', { href: '#/people/team/' + t.id }, t.name), h('span', { class: 'muted' }, t.owner ? 'Owns the project' : t.mine ? 'You are in this team' : ''),
      admin && !t.owner ? button('Remove team', () => confirm(`Remove ${t.name} from ${p.name}?`, 'Its people lose the project now, unless they are also in another team on it. The team’s documents are kept and come back if the team does.', 'Remove team', async () => { await del(`/api/projects/${project}/teams/${t.id}`); await app.render(); }), 'link') : null))),
      { actions: admin && others.length ? button('Add team', () => dialog(`Add a team to ${p.name}`, close => form([{ name: 'team', label: 'Team', type: 'select', options: others.map(t => [t.id, t.name]), hint: 'Teams share project memory and never see each other’s. Then give its people access to the project.' }], 'Add team', async v => { await put(`/api/projects/${project}/teams/${v.team}`); close(); await app.render(); }, { cancel: close }))) : null }),
    panel('Feature groups', p.groups.length ? h('div', { class: 'form' }, p.groups.map(g => h('div', { class: 'form' }, h('div', { class: 'head' }, h('h3', null, g.name, h('span', { class: 'muted' }, ` · ${g.team}`), g.mine ? h('span', { class: 'muted' }, ' · you are in this group') : null), admin ? h('div', { class: 'actions' }, id(g.id, 'Group ID'), button('Rename', () => group(g), 'link')) : null),
      h('div', { class: 'actions' }, g.people.map(x => h('span', { class: 'tag' }, x.name, admin ? [' ', button('Remove', async () => { await member(g, x.id, false); view().refresh(); }, 'link')] : null)), g.people.length ? null : h('span', { class: 'muted' }, 'Nobody yet'),
        admin && free(g).length ? button('Add', () => dialog(`Add to ${g.name}`, close => form([{ name: 'user', label: 'Project member', type: 'select', options: free(g).map(x => [x.id, x.name]) }], 'Add to group', async v => { await member(g, v.user, true); close(); view().refresh(); }, { cancel: close }))) : null))))
      : empty(admin ? 'No feature groups. A group shares memory among some of a team’s people.' : 'You are not in a feature group in this project.'), { actions: admin ? button('Create group', () => group(null)) : null }),
    panel('Contracts', contracts.length ? table([
      { label: 'Requirement', cell: c => h('button', { class: 'link', type: 'button', onclick: () => dialog('Contract', () => [facts([['Requirement', c.requirements], ['Criteria', h('ol', null, c.criteria.map(x => h('li', null, x)))], ['Author', c.author], ['Approved', c.approved_at ? when(c.approved_at) : 'Not approved'], ['Hash', h('span', { class: 'mono' }, c.hash)]]),
        c.approved_at ? [h('p', null, 'Add these headers in the IDE to cover a work session:'), code(`x-contract-id: ${c.id}\nx-contract-version: ${c.version}`)] : null]) }, c.requirements.slice(0, 90)) },
      { label: 'Author', cell: c => c.author }, { label: 'State', cell: c => (c.approved_at ? tag('accepted', 'Approved') : tag('pending', 'Draft')) }, { label: 'Version', num: true, cell: c => c.version }], contracts, { caption: 'Contracts' })
      : empty('No contracts yet. Create one when you start an agent task or need covered work.', h('a', { href: '#/tasks' }, 'Open the agent workspace'))),
  ];
});
