// @ts-check
import { app, api, post, loadMe, setScope, failure } from './api.js';
import { h, form, note, message, role, copy, empty, when } from './ui.js';
import overview from './overview.js';
import work from './work.js';
import people from './people.js';
import projects from './projects.js';
import keys from './keys.js';
import models from './models.js';
import usage from './usage.js';
import memory from './memory.js';
import tasks from './tasks.js';
import claims from './claims.js';
import services from './services.js';
import audit from './audit.js';

/** @type {[string, string, (path: string[]) => any][]} */
const PAGES = [
  ['overview', 'Overview', overview],
  ['work', 'Token refunds', work],
  ['people', 'Teams and people', people],
  ['projects', 'Projects', projects],
  ['keys', 'Keys and IDE setup', keys],
  ['models', 'Models', models],
  ['usage', 'Usage and wallet', usage],
  ['memory', 'Memory', memory],
  ['tasks', 'Agent workspace', tasks],
  ['services', 'Services', services],
  ['audit', 'Audit and settings', audit],
];
/** Claims are a tab of Token refunds. Their own address still works. @type {typeof PAGES} */
const INSIDE = [['claims', 'Token refunds', claims]];

const root = /** @type {HTMLElement} */ (document.getElementById('app'));
const path = () => location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);

function forget() {
  app.me = null;
  app.secret = null;
  document.querySelectorAll('dialog').forEach(d => d.remove());
}
app.signedOut = () => { forget(); gate('Your session ended. Sign in again to continue.'); };

async function signOut() {
  try { await api('DELETE', '/api/session'); } catch { /* The local copy is cleared either way. */ }
  forget();
  sessionStorage.removeItem('st-scope');
  gate();
}

/** @param {string} key */
async function signIn(key) {
  const response = await fetch('/api/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key }) });
  if (!response.ok) throw await failure(response);
  await loadMe();
}

/** @param {string} [reason] */
function gate(reason) {
  const start = form([{ name: 'key', label: 'Personal key', type: 'password', required: true,
    hint: 'Starts with sk-st-. It opens a 12-hour browser session and is not kept in the browser.',
    check: v => (/^["']|["']$/.test(v) ? 'Remove the quotation marks around the key.' : /^sk-st-[0-9a-f]{64}$/.test(v) ? null : 'A key is sk-st- followed by 64 characters. Check that all of it was copied.') }],
  'Sign in', async v => { await signIn(v.key); await render(); });
  root.replaceChildren(h('div', { class: 'gate' }, h('div', null,
    h('div', null, h('h1', null, 'Secure-Token'), h('p', { class: 'muted' }, 'Sign in with the same personal key you use in your IDE.')),
    reason ? note('warn', reason) : null, start,
    h('p', { class: 'muted small' }, 'New here? Open the invitation link your administrator gave you. ', h('a', { href: '/classic' }, 'Previous console')))));
  start.elements.namedItem('key').focus();
}

/** @param {string} token */
async function join(token) {
  const box = h('div', null, h('p', { class: 'muted' }, 'Checking the invitation'));
  root.replaceChildren(h('div', { class: 'gate' }, box));
  let invitation;
  try { invitation = await post('/api/invitations/preview', { token }); } catch (error) {
    box.replaceChildren(h('h1', null, 'This invitation cannot be used'),
      h('p', null, /** @type {any} */ (error).status === 404 ? 'It may have expired, been used already, been replaced by a newer link, or been cancelled. Ask your administrator for a new one.' : message(error)),
      h('a', { class: 'button', href: '#/overview' }, 'Go to sign-in'));
    return;
  }
  const accept = form([{ name: 'display_name', label: 'Your name', value: invitation.display_name, required: true, limit: 120, hint: 'Your team sees this name beside your usage and reviews.' }], 'Accept and create my key', async v => {
    const joined = await post('/api/invitations/accept', { token, display_name: v.display_name });
    history.replaceState(null, '', '#/keys/setup');
    app.secret = { id: joined.key_id, key: joined.key };
    box.replaceChildren(h('h1', null, 'Save your personal key'),
      h('p', null, 'This is the only time it is shown. Keep it in a password manager. Anyone who has it can spend from your wallet as you.'),
      h('div', { class: 'secret' }, joined.key),
      h('div', { class: 'actions' }, h('button', { type: 'button', onclick: () => copy(joined.key, 'Key copied') }, 'Copy key')),
      form([{ name: 'saved', label: 'I have saved this key', type: 'checkbox' }], 'Continue to IDE setup', async s => {
        if (!s.saved) throw new Error('Save the key first, then tick the box.');
        await signIn(joined.key);
        await render();
      }));
  });
  box.replaceChildren(h('div', null, h('h1', null, `Join ${invitation.organization}`),
    h('p', { class: 'muted' }, `You are invited to the ${invitation.team} team as ${role(invitation.role).toLowerCase()}.`)),
  invitation.project ? h('p', null, `Project access: ${invitation.project}.`) : h('p', null, 'No project access is included yet.'),
  h('p', null, invitation.initial_wallet ? `Starting wallet: ${invitation.initial_wallet.toLocaleString()} simulated tokens.` : 'Your wallet starts empty. An administrator can fund it.'),
  accept, h('p', { class: 'muted small' }, `This link works once and expires ${when(invitation.expires_at)}. It does not add your device to the Tailscale network. That is a separate invitation.`));
}

function scopePicker() {
  const open = app.me.projects.filter(p => p.access);
  const teams = [...new Map(app.me.projects.flatMap(p => p.teams).map(t => [t.id, t.name])).entries()];
  const team = h('select', { id: 'pick-team', onchange: e => { const team = e.target.value || null, here = open.find(p => p.id === app.project);
    // A project shared by both teams stays open.
    setScope(team, here?.teams.some(t => t.id === team) ? here.id : null); render(); } }, h('option', { value: '' }, 'All teams'), teams.map(([v, t]) => h('option', { value: v }, t)));
  team.value = teams.some(t => t[0] === app.team) ? app.team : '';
  const pick = h('select', { id: 'pick-project', onchange: e => {
    const chosen = open.find(p => p.id === e.target.value);
    setScope(chosen && !chosen.teams.some(t => t.id === app.team) ? (chosen.teams.find(t => t.mine) || chosen.teams[0])?.id || chosen.team_id : app.team, chosen ? chosen.id : null);
    render();
  } }, h('option', { value: '' }, open.length ? 'Choose a project' : 'No project access'), open.filter(p => !team.value || p.teams.some(t => t.id === team.value)).map(p => h('option', { value: p.id }, p.name)));
  pick.value = app.project || '';
  return h('div', { class: 'top' }, h('label', { for: 'pick-team' }, 'Team', team), h('label', { for: 'pick-project' }, 'Project', pick));
}

let turn = 0;
async function render() {
  const mine = ++turn;
  const [name = 'overview', ...rest] = path();
  if (name === 'join' && rest[0]) return join(rest[0]);
  if (!app.me) {
    try { await loadMe(); } catch (error) {
      if (/** @type {any} */ (error).status === 401) return gate();
      root.replaceChildren(h('div', { class: 'gate' }, h('div', null, h('h1', null, 'Secure-Token is not available'), note('bad', message(error)), h('button', { type: 'button', onclick: render }, 'Try again'))));
      return;
    }
  }
  if (mine !== turn) return;
  const page = [...PAGES, ...INSIDE].find(p => p[0] === name);
  const entry = name === 'claims' ? 'work' : name;
  const main = h('main', { id: 'main', tabindex: '-1' });
  const side = h('aside', { class: 'side' },
    h('div', { class: 'bar-row' }, h('div', { class: 'brand' }, 'Secure-Token', h('small', null, app.me.organization.name)),
      h('button', { class: 'menu', type: 'button', 'aria-expanded': 'false', onclick: e => e.target.setAttribute('aria-expanded', String(side.classList.toggle('open'))) }, 'Menu')),
    h('nav', { 'aria-label': 'Main' }, PAGES.map(([key, label]) => h('a', { href: '#/' + key, 'aria-current': key === entry ? 'page' : null }, label))),
    h('div', { class: 'who' }, h('div', null, h('strong', null, app.me.user.name || 'Unnamed ' + app.me.user.id.slice(0, 8)), h('div', { class: 'muted' }, role(app.me.user.role))),
      h('button', { type: 'button', onclick: signOut }, 'Sign out')));
  root.replaceChildren(h('div', { class: 'shell' }, side, h('div', null, scopePicker(), main)));
  document.title = (page ? page[1] + ' · ' : '') + 'Secure-Token';
  try {
    main.append(...[page ? await page[2](rest) : empty('This page does not exist.', h('a', { href: '#/overview' }, 'Go to the overview'))].flat());
  } catch (error) { main.replaceChildren(note('bad', message(error))); }
}
app.render = async () => { await loadMe(); await render(); };
window.addEventListener('hashchange', async () => {
  document.querySelectorAll('dialog').forEach(d => d.remove());
  // Access and names may have changed since the last page. render() reports a failure if this did not work.
  if (app.me) await loadMe().catch(() => {});
  await render();
  document.getElementById('main')?.focus({ preventScroll: true });
  scrollTo(0, 0);
});
render();
