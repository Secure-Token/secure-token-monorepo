// @ts-check
import { app, get, post, put, query, isAdmin } from './api.js';
import { h, live, panel, heading, table, form, button, empty, note, facts, role, when, id, tag, words, dialog, toast, message } from './ui.js';

export default () => [heading('Audit and settings', app.me.organization.name), profile(), deployment(), isAdmin() ? log() : null].filter(Boolean);

const profile = () => panel('Your profile', [form([[{ name: 'display_name', label: 'Name', value: app.me.user.name || '', required: true, limit: 120 }, { name: 'contact', label: 'Contact', value: app.me.user.contact || '', limit: 254, hint: 'For the administrator’s records. Nothing is sent to it.' }]], 'Save profile', async v => {
  await put('/api/members/' + app.me.user.id, { display_name: v.display_name, ...(v.contact ? { contact: v.contact } : {}) });
  toast('Profile saved'); await app.render();
}), facts([['Role', role(app.me.user.role)], ['User ID', id(app.me.user.id, 'User ID')], ['Key in use', id(app.me.key_id, 'Key ID')], ['Organization ID', id(app.me.organization.id, 'Organization ID')]])]);

const deployment = () => {
  const d = app.me.deployment;
  const line = (ok, yes, no) => (ok ? yes : no);
  return panel('This deployment', [facts([
    ['Version', d.version], ['Address for other devices', d.public_url || 'Not set. Invitation links use the address in your browser.'], ['Project memory', line(d.memory, 'On', 'Off')], ['Email', line(d.mail, 'On', 'Off. Invitations are links that you send yourself.')],
    ['Audit archive', line(d.archive, 'Configured', 'Not configured')], ['Snapshot jobs', line(d.snapshot_jobs, 'On', 'Off')]]), h('p', { class: 'muted small' }, 'These come from the environment of the API container. Change them there and restart it.')]);
};

function log() {
  const rows = [];
  let next = null;
  const people = get('/api/members').then(list => new Map(list.map(p => [p.id, p.name]))).catch(() => new Map());
  const result = h('div', { hidden: true });
  const show = (...body) => { result.replaceChildren(...body); result.hidden = false; };
  const view = live(async () => {
    const [r, names] = await Promise.all([get('/api/admin/audit' + query({ before: next })), people]);
    rows.push(...r.rows);
    next = r.next;
    const who = p => p.actor ?? p.reviewer ?? null;
    const about = ({ event, at, actor, reviewer, ...rest }) => Object.entries(rest).slice(0, 3).map(([k, v]) => `${words(k)}: ${names.get(v) || (typeof v === 'object' ? JSON.stringify(v) : String(v)).slice(0, 40)}`).join(', ');
    return rows.length ? [table([{ label: 'No.', num: true, cell: r => r.sequence }, { label: 'Time', cell: r => when(r.payload.at) }, { label: 'Event', cell: r => words(r.payload.event.replace('.', ' ')) }, { label: 'By', cell: r => (who(r.payload) ? names.get(who(r.payload)) || id(who(r.payload), 'User ID') : h('span', { class: 'muted' }, 'Not recorded')) }, { label: 'About', cell: r => h('span', { class: 'small' }, about(r.payload)) },
      { label: 'Record', cell: r => button('Open', () => dialog(`Audit record ${r.sequence}`, () => [h('pre', { tabindex: '0' }, JSON.stringify(r.payload, null, 2)), h('p', { class: 'mono small' }, r.hash)]), 'link') }], rows, { caption: 'Audit log' }),
    next ? button('Show older records', () => view.refresh()) : null] : empty('No records yet.');
  });
  return panel('Audit log', [result, view, h('p', { class: 'muted small' }, 'Each record contains the hash of the one before it. The check finds records that were changed or removed inside this database. Someone who can rewrite the whole database could rebuild the chain, so keep an export elsewhere.')], { actions: [
    button('Check the chain', async () => { const { verified } = await get('/api/admin/audit/verify'); show(verified ? note('good', 'The chain is intact. ', tag('complete', 'Verified')) : note('bad', 'The chain is broken. A record was changed, removed or reordered. Keep the database as it is and compare it with a backup.')); }),
    app.me.deployment.archive ? button('Export to the archive', async () => { try { const head = rows[0]?.sequence || 0; for (let after = 0; after < head; after += 1000) await post('/api/admin/audit/export', { after }); show(note('good', `Records 1 to ${head} were exported in files of up to 1,000.`)); } catch (e) { show(note('bad', message(e))); } }) : null] });
}
