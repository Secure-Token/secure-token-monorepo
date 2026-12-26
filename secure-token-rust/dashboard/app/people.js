// @ts-check
import { app, get, post, put, del, isAdmin } from './api.js';
import { h, live, panel, heading, table, form, dialog, confirm, button, tag, role, when, id, tabs, empty, note, copy, number, toast } from './ui.js';

const TABS = /** @type {[string, string][]} */ ([['#/people', 'Teams'], ['#/people/members', 'People'], ['#/people/invitations', 'Invitations'], ['#/people/roles', 'Role matrix']]);

/** @param {string[]} path */
export default ([section, team]) => [
  heading('Teams and people', 'Team membership groups people. Project membership is what grants access.'),
  tabs(TABS.filter(t => isAdmin() || !t[0].endsWith('invitations')), '#/people' + (section && section !== 'team' ? '/' + section : '')),
  section === 'members' ? members() : section === 'invitations' && isAdmin() ? invitations() : section === 'roles' ? roles() : section === 'team' ? oneTeam(team) : teams(),
];

const PLACE = { lead: 'Lead', member: 'Member', viewer: 'Viewer' };
const PLACES = /** @type {[string, string][]} */ ([['member', 'Member, who writes team memory'], ['viewer', 'Viewer, who only reads it'], ['lead', 'Lead, who also approves documents and sees this team’s usage']]);

function teams() {
  const view = live(async () => {
    const rows = await get('/api/teams');
    return panel('Teams', rows.length ? table([
      { label: 'Team', cell: t => h('a', { href: '#/people/team/' + t.id }, t.name) }, { label: 'People', num: true, cell: t => t.members },
      { label: 'Projects', num: true, cell: t => t.projects }, { label: 'Your place', cell: t => (t.my_role ? tag('', PLACE[t.my_role]) : h('span', { class: 'muted' }, 'Not a member')) },
      { label: 'Team ID', cell: t => id(t.id, 'Team ID') }], rows, { caption: 'Teams' })
      : empty(isAdmin() ? 'No teams yet. Create one, then add a project to it.' : 'You are not in a team yet.'), {
      actions: isAdmin() ? button('Create team', () => dialog('Create a team', close => form([{ name: 'name', label: 'Team name', required: true, limit: 120 }], 'Create team', async v => { await post('/api/teams', v); close(); view.refresh(); }, { cancel: close })), 'main') : null });
  });
  return view;
}

/** @param {string} team */
function oneTeam(team) {
  const view = live(async () => {
    const [all, everyone] = await Promise.all([get('/api/teams'), get('/api/members')]);
    const it = all.find(t => t.id === team);
    if (!it) return empty('This team does not exist or is not shared with you.', h('a', { href: '#/people' }, 'Back to teams'));
    const inside = everyone.filter(p => p.teams.some(t => t.id === team));
    const outside = everyone.filter(p => p.active && !inside.includes(p));
    const place = p => p.teams.find(t => t.id === team).role;
    const set = (user, next) => put(`/api/teams/${team}/members/${user}`, { role: next });
    const projects = app.me.projects.filter(p => p.teams.some(t => t.id === team));
    return [panel(it.name, table([
      { label: 'Name', cell: p => p.name }, { label: 'Organization role', cell: p => role(p.role) },
      { label: 'Place in team', cell: p => PLACE[place(p)] },
      ...(isAdmin() ? [{ label: 'Actions', cell: p => h('div', { class: 'actions' },
        button('Change place', () => dialog(`${p.name} in ${it.name}`, close => form([{ name: 'role', label: 'Place in team', type: 'select', options: PLACES, value: place(p) }], 'Save', async v => { await set(p.id, v.role); close(); view.refresh(); }, { cancel: close })), 'link'),
        button('Remove', () => confirm(`Remove ${p.name} from ${it.name}?`, 'They lose this team’s memory, its feature groups and its projects now, except projects they also reach through another team. Their past usage stays in reports.', 'Remove from team', async () => { await del(`/api/teams/${team}/members/${p.id}`); await app.render(); }), 'link')) }] : []),
    ], inside, { caption: 'Team members' }), { actions: isAdmin() ? [
      button('Rename', () => dialog('Rename team', close => form([{ name: 'name', label: 'Team name', value: it.name, required: true, limit: 120 }], 'Save name', async v => { await put('/api/teams/' + team, v); close(); await app.render(); }, { cancel: close }))),
      outside.length ? button('Add person', () => dialog(`Add someone to ${it.name}`, close => form([
        { name: 'user', label: 'Person', type: 'select', options: outside.map(p => [p.id, p.name]) },
        { name: 'role', label: 'Place in team', type: 'select', options: PLACES },
        note('', 'This does not grant project access. Add them to a project from the project page.')], 'Add person', async v => { await set(v.user, v.role); close(); view.refresh(); }, { cancel: close }))) : null] : null }),
    panel('Projects in this team', projects.length ? h('ul', { class: 'links' }, projects.map(p => h('li', null, p.access ? h('a', { href: '#/projects/' + p.id }, p.name) : p.name, p.access ? null : h('span', { class: 'muted' }, 'You are not a member of this project'))))
      : empty('No projects in this team that you can see.'))];
  });
  return view;
}

function members() {
  const view = live(async () => {
    const rows = await get('/api/members');
    const edit = p => dialog(`Edit ${p.name}`, close => form([
      { name: 'display_name', label: 'Name', value: p.named ? p.name : '', limit: 120, required: true },
      { name: 'contact', label: 'Contact', value: p.contact || '', limit: 254, hint: 'For your records. Nothing is sent to it and it does not prove who someone is.' },
      { name: 'role', label: 'Organization role', type: 'select', value: p.role, options: [['developer', 'Developer'], ['reviewer', 'Reviewer'], ['org_admin', 'Administrator']], hint: 'A reviewer verifies other people’s tasks and claims, never their own.' },
    ], 'Save changes', async v => { await put('/api/members/' + p.id, { display_name: v.display_name, role: v.role, ...(v.contact ? { contact: v.contact } : {}) }); close(); await app.render(); }, { cancel: close }));
    return panel(isAdmin() ? 'Everyone in the organization' : 'People in your teams', table([
      { label: 'Name', cell: p => [p.name, p.named ? null : h('div', { class: 'muted small' }, 'Name not set')] },
      { label: 'Role', cell: p => role(p.role) }, { label: 'Status', cell: p => (p.active ? tag('active') : tag('', 'Access removed')) },
      { label: 'Teams', cell: p => p.teams.map(t => t.name).join(', ') || h('span', { class: 'muted' }, 'None') },
      ...(isAdmin() ? [{ label: 'Wallet', num: true, cell: p => number(p.wallet) }, { label: 'Active keys', num: true, cell: p => p.keys },
        { label: 'Joined', cell: p => when(p.created_at) }, { label: 'User ID', cell: p => id(p.id, 'User ID') },
        { label: 'Actions', cell: p => h('div', { class: 'actions' }, button('Edit', () => edit(p), 'link'),
          p.active ? button('Remove access', () => confirm(`Remove access for ${p.name}?`, 'Their keys and browser sessions stop working now, and they leave every team and project. Their usage, claims and audit history stay.', 'Remove access', async () => { await put('/api/members/' + p.id, { active: false }); view.refresh(); }), 'link')
            : button('Restore', async () => { await put('/api/members/' + p.id, { active: true }); toast('Restored. Add them to a team and project, and issue a new key.'); view.refresh(); }, 'link')) }] : []),
    ], rows, { caption: 'People' }));
  });
  return view;
}

/** Links open on the device of the person who accepts, so prefer the address that device can reach. */
const link = token => `${app.me.deployment.public_url || location.origin}/#/join/${token}`;

/** @param {any} made @param {string} name */
function showLink(made, name) {
  const local = !app.me.deployment.public_url && /^(127\.|localhost)/.test(location.hostname);
  dialog(`Invitation link for ${name}`, () => [
    h('p', null, 'Copy this link and send it to them privately. It is shown once, works once and gives access to whoever opens it first.'),
    h('div', { class: 'secret' }, link(made.token)),
    h('div', { class: 'actions' }, h('button', { class: 'main', type: 'button', onclick: () => copy(link(made.token), 'Link copied') }, 'Copy link')),
    h('p', { class: 'muted' }, `No email was sent. The link expires ${when(made.expires_at)}.`),
    local ? note('warn', 'This link points to this computer only, so it will not open on another device. Set ST_PUBLIC_URL to your Tailscale address, or open this console through that address and replace the link.') : null,
    note('', 'Their device also needs to be on your Tailscale network. Invite it from the Tailscale admin console. That is separate from this link.')]);
}

function invitations() {
  const view = live(async () => {
    const [rows, teams] = await Promise.all([get('/api/admin/invitations'), get('/api/teams')]);
    const open = app.me.projects.filter(p => p.access);
    const choices = [...open.flatMap(p => p.teams.map(t => /** @type {[string, string]} */ ([`${t.id}/${p.id}`, `${t.name}: ${p.name}`]))), ...teams.map(t => /** @type {[string, string]} */ ([`${t.id}/`, `${t.name}: no project yet`]))];
    return panel('Invitations', rows.length ? table([
      { label: 'Name', cell: i => [i.display_name, i.contact ? h('div', { class: 'muted small' }, i.contact) : null] }, { label: 'State', cell: i => tag(i.state) },
      { label: 'Role', cell: i => role(i.role) }, { label: 'Access', cell: i => [i.team, i.project ? ': ' + i.project : ''] },
      { label: 'Starting wallet', num: true, cell: i => number(i.initial_wallet) }, { label: 'Expires', cell: i => when(i.expires_at) },
      { label: 'Actions', cell: i => (['pending', 'expired'].includes(i.state) ? h('div', { class: 'actions' },
        button('Replace link', async () => { showLink(await post(`/api/admin/invitations/${i.id}/reissue`), i.display_name); view.refresh(); }, 'link'),
        button('Cancel', () => confirm('Cancel this invitation?', `The link for ${i.display_name} stops working now.`, 'Cancel invitation', async () => { await del('/api/admin/invitations/' + i.id); view.refresh(); }), 'link')) : null) },
    ], rows, { caption: 'Invitations' }) : empty(choices.length ? 'No invitations yet.' : 'Create a team first. An invitation always names a team.'), {
      actions: choices.length ? button('Invite someone', () => dialog('Invite someone', close => form([
        { name: 'display_name', label: 'Their name', required: true, limit: 120 },
        { name: 'contact', label: 'Contact', limit: 254, hint: 'Optional, for your records.' },
        [{ name: 'place', label: 'Team and project', type: 'select', options: choices, value: open.find(p => p.id === app.project) ? `${app.team}/${app.project}` : undefined },
          { name: 'role', label: 'Role', type: 'select', options: [['developer', 'Developer'], ['reviewer', 'Reviewer']] }],
        { name: 'initial_wallet', label: 'Starting wallet, in simulated tokens', type: 'number', min: 0, value: 0, hint: 'With 0, their model requests are refused until you fund the wallet.' },
      ], 'Create invitation link', async v => {
        const [team_id, project_id] = v.place.split('/');
        const made = await post('/api/admin/invitations', { display_name: v.display_name, contact: v.contact || null, role: v.role, team_id, project_id: project_id || null, initial_wallet: v.initial_wallet || 0 });
        close(); showLink(made, v.display_name); view.refresh();
      }, { cancel: close })), 'main') : null });
  });
  return view;
}

const MATRIX = [
  ['Use models with a personal key', 'Yes', 'Yes', 'Yes', 'Needs wallet balance'],
  ['Read project memory', 'In their projects', 'In their projects', 'In their projects', 'Needs project membership, including for administrators'],
  ['Read a personal document', 'Only its author', 'Only its author', 'Only its author', 'No role overrides this'],
  ['Read team memory', 'If in the team', 'If in the team', 'If in the team', 'Also needs access to the project'],
  ['Read feature-group memory', 'If in the group', 'If in the group', 'If in the group', 'Ends as soon as someone leaves the group or its team'],
  ['Write team or group memory', 'If in it', 'If in it', 'If in it', 'Not as a team viewer'],
  ['Approve a team document', 'As team lead', 'As team lead', 'If in the team', 'Never their own. A group document needs another group member'],
  ['Read an agent draft', 'Own', 'If they may read its memory', 'Own', 'Otherwise the requester writes a summary for the reviewer'],
  ['See usage', 'Own', 'Own', 'Everyone', 'A team lead also sees requests made in the team’s projects'],
  ['Verify someone else’s task', 'No', 'In their projects', 'No', 'Never your own task'],
  ['Ask for a token refund', 'In their projects', 'In their projects', 'In their projects', 'Refunded automatically within the limits, otherwise a reviewer decides'],
  ['Review a claim', 'No', 'Yes', 'No', 'Never your own claim'],
  ['Manage people, projects, keys’ limits, models', 'No', 'No', 'Yes', 'Changing a project also needs membership of it'],
  ['Change limits and move simulated tokens', 'No', 'No', 'Yes', 'Every change is audited'],
];
const roles = () => panel('Who can do what', [table([
  { label: 'Action', cell: r => r[0] }, { label: 'Developer', cell: r => r[1] }, { label: 'Reviewer', cell: r => r[2] }, { label: 'Administrator', cell: r => r[3] }, { label: 'Condition', cell: r => r[4] }],
MATRIX, { caption: 'Role matrix' }), h('p', { class: 'muted small' }, 'The server enforces these rules on every request. This table describes them.')]);
