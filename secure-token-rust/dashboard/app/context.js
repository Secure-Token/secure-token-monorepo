// @ts-check
// What an agent was given, or would be given now.
import { get } from './api.js';
import { h, live, panel, heading, table, empty, note, facts, tag, when, number } from './ui.js';
import { KIND } from './documents.js';

const SCOPE = { project: 'Project', team: 'Team', group: 'Feature group', individual: 'Personal' };
const STEP = { permissions: 'Checked who may read what', project: 'Read project memory', team: 'Read team memory', group: 'Read feature-group memory', personal: 'Read personal memory', request: 'Read the request', evidence: 'Searched for what the request needs', requirements: 'Wrote down the requirements', ready: 'Checked access again', sent: 'Sent to the model' };
const FOUND = { ready: 'Used', empty: 'Nothing written yet', none: 'You have none here', not_selected: 'You are in several teams and none was chosen', excluded: 'Not included' };
const SEARCH = { ready: 'By meaning and by words', unavailable: 'By words only, because meaning search did not answer', not_configured: 'By words only, because no embedding model is configured' };

/** @param {any} c */
const scopes = c => {
  const rows = c.scopes.filter(s => s.scope), more = c.scopes.find(s => s.search) || {};
  return [table([{ label: 'Memory', cell: s => SCOPE[s.scope] }, { label: 'State', cell: s => (s.scope === 'group' && s.state === 'none' ? 'No feature group' : FOUND[s.state] || s.state) }, { label: 'Items used', num: true, cell: s => s.items }], rows, { caption: 'Memory by scope' }),
    facts([['Search', SEARCH[more.search]], ['Left out: source changed', more.stale || undefined], ['Left out: local models only', more.excluded_by_policy || undefined], ['Left out: no room', more.left_out || undefined],
      ['Size', `${number(c.used_bytes)} of ${number(c.budget_bytes)} bytes`], ['Commit', h('span', { class: 'mono' }, c.commit.slice(0, 12))]])];
};

/** @param {any[]} items @param {boolean} [past] */
const cited = (items, past) => (items.length ? table([
  { label: 'Reference', cell: i => h('span', { class: 'mono' }, i.ref) }, { label: 'Item', cell: i => (i.document && i.available !== false ? h('a', { href: `#/memory/document/${i.document}/${i.version}` }, i.title || 'Open the document') : i.available === false ? h('span', { class: 'muted' }, 'No longer available to you') : i.title || i.path || 'Project record') },
  { label: 'From', cell: i => SCOPE[i.scope] }, { label: 'Version', cell: i => (i.version ? `Version ${i.version}` : h('span', { class: 'mono' }, (i.commit || '').slice(0, 12))) }, ...(past ? [{ label: 'Now', cell: i => (i.changed ? tag('stale', 'Changed since') : i.available === false ? '' : 'Same') }] : []),
], items, { caption: 'Memory items' }) : empty('No stored text was relevant or available.'));

/** The packet names each reference. Its first line is a sentence and the rest is JSON. @param {any} c */
function named(c) {
  const parts = Object.assign({}, ...c.packet.split('\n').slice(1).map(line => JSON.parse(line)));
  const titles = new Map([...parts.orientation.flatMap(o => o.documents || []), ...parts.evidence].map(e => [e.ref, e.title || e.path]));
  return c.items.map(i => ({ title: titles.get(i.ref), ...i }));
}

/** What the next run would receive. @param {any} c */
export const prepared = c => h('div', { class: 'form' },
  note(c.state === 'ready' ? 'good' : 'warn', c.state === 'ready' ? 'Context prepared.' : 'Context prepared, with limits. Search by meaning was not available.', ' The run prepares again before each step, so it always uses the latest approved text.'),
  scopes(c), cited(named(c)),
  facts([['Goal', c.brief.goal], ['Constraints', c.brief.constraints?.length ? h('ul', null, c.brief.constraints.map(x => h('li', null, x))) : undefined], ['Possible conflicts', c.brief.possible_conflicts?.length ? h('ul', null, c.brief.possible_conflicts.map(x => h('li', null, `${x.ref} and ${x.with}: ${x.text}`))) : undefined],
    ['Uncertain', c.brief.uncertain?.length ? h('ul', null, c.brief.uncertain.map(x => h('li', null, x))) : undefined]]),
  h('details', null, h('summary', null, 'Show the exact text the model receives'), h('pre', { tabindex: '0' }, c.packet)));

/** What one run did receive. @param {string} id */
export const used = id => live(async () => {
  const c = await get('/api/context/' + id);
  return [cited(c.items, true), h('a', { href: '#/memory/context/' + id }, 'How this context was prepared')];
});

/** @param {string} id */
export const contextPage = id => [live(async () => {
  const c = await get('/api/context/' + id);
  return [heading('Context given to a model', `${c.project} · ${when(c.created_at)}`), c.current ? null : note('', 'The project has moved to a newer commit since then.'),
    h('div', { class: 'cols' }, panel('Memory by scope', scopes(c)), panel('Order of preparation', h('ol', null, c.stages.map(s => h('li', null, STEP[s.step] || s.step, h('span', { class: 'muted small' }, ' ', new Date(s.at).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 3 }))))))),
    panel('Memory used', cited(c.items, true)), panel('Source', facts([['Task', c.task ? h('a', { href: '#/tasks/' + c.task }, 'Open the task') : undefined], ['Request', c.request ? h('a', { href: '#/usage/requests/' + c.request }, 'Open the request') : 'Not sent']])),
    h('p', { class: 'muted small' }, 'Only identifiers are kept, for 90 days. The titles shown are the ones you may read today.')].filter(Boolean);
})];
