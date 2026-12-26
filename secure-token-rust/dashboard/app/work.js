// @ts-check
import { app, get, post, del, query, project, isAdmin, isReviewer } from './api.js';
import { h, live, panel, heading, tabs, form, field, button, confirm, dialog, note, facts, figures, checks, code, tag, table, empty, number, when, toast } from './ui.js';

const KIND = /** @type {[string, string][]} */ ([['exists', 'This file exists'], ['contains', 'This file contains certain text'], ['changed', 'This file is changed']]);
const LARGEST = 20 * 1024 * 1024;

/** The folder chosen in this tab. Files are read here and only a fingerprint is sent. @type {{name: string, file: (path: string) => Promise<File|null>}|null} */
let folder = null;

/** @param {any} c */
const label = c => ({ exists: `${c.path} exists`, contains: `${c.path} contains “${c.text}”`, changed: `${c.path} is changed` }[c.kind]);
/** The same rule as protected.rs. The server makes the comparison that counts. @param {any} c @param {any} before @param {any} now */
const holds = (c, before, now) => now.exists && (c.kind === 'exists' || (c.kind === 'contains' ? now.matches : !before.exists || before.hash !== now.hash));

/** Ask for the project folder. Read access only. */
async function choose() {
  const picker = /** @type {any} */ (window).showDirectoryPicker;
  if (picker) {
    let root;
    try { root = await picker({ mode: 'read' }); } catch (error) {
      if (/** @type {any} */ (error).name === 'AbortError') throw new Error('No folder was chosen.');
      throw error;
    }
    folder = { name: root.name, file: async path => {
      const parts = path.split('/'), last = parts.pop();
      let at = root;
      try {
        for (const part of parts) at = await at.getDirectoryHandle(part);
        return await (await at.getFileHandle(last)).getFile();
      } catch (error) {
        if (['NotFoundError', 'TypeMismatchError'].includes(/** @type {any} */ (error).name)) return null;
        throw error;
      }
    } };
    return folder;
  }
  // Firefox and Safari hand over a list of files instead of a folder, so it is asked for each time.
  const input = h('input', { type: 'file', webkitdirectory: true, 'aria-label': 'Project folder' });
  const files = await new Promise((done, fail) => {
    input.addEventListener('change', () => done([...input.files]));
    input.addEventListener('cancel', () => fail(new Error('No folder was chosen.')));
    input.click();
  });
  if (!files.length) throw new Error('That folder is empty. Add any file to it, or use Chrome or Edge.');
  const name = files[0].webkitRelativePath.split('/')[0];
  const known = new Map(files.map(f => [f.webkitRelativePath.slice(name.length + 1), f]));
  return { name, file: async path => known.get(path) || null };
}

/** @param {any[]} list @param {{file: (path: string) => Promise<File|null>}} from */
async function read(list, from) {
  if (!crypto.subtle) throw new Error('Open this console through its https address. This browser cannot check files over a plain http address.');
  const out = [];
  for (const c of list) {
    const file = await from.file(c.path);
    if (!file) { out.push({ exists: false, hash: null, matches: false }); continue; }
    if (file.size > LARGEST) throw new Error(`${c.path} is larger than 20 MB. Check a smaller file.`);
    const bytes = await file.arrayBuffer();
    const hash = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(b => b.toString(16).padStart(2, '0')).join('');
    const plain = s => s.replaceAll('\r\n', '\n');
    out.push({ exists: true, hash, matches: c.kind === 'contains' && plain(new TextDecoder().decode(bytes)).includes(plain(c.text)) });
  }
  return out;
}

/** @param {string} path */
const tidy = path => path.trim().replaceAll('\\', '/').replace(/^(\.\/)+/, '');
const inside = v => (/^([a-z]:|[\\/])/i.test(v.trim()) || v.includes('..') ? 'Write the path from inside the project folder, such as src/hello.py.' : null);

/** The title and tabs shared with claims.js. @param {string} at */
export const head = at => [heading('Token refunds', 'If the AI does not do what you asked, you get your tokens back.'),
  tabs([['#/work', 'Get a refund'], ['#/claims', isReviewer() ? 'Claims' : 'My claims'], ['#/work/how', 'How it works']], at)];

/** @param {string[]} path */
export default ([section]) => (section === 'how' ? how() : refund());

const refund = () => [...head('#/work'), live(async () => {
  const all = await get('/api/work');
  const open = all.find(w => w.state === 'open');
  const past = all.filter(w => w !== open);
  return [open ? current(open) : start(), past.length ? history(past) : null].filter(Boolean);
})];

const list = (tag, items) => h(tag, null, items.map(t => h('li', null, t)));
const how = () => [...head('#/work/how'),
  panel('Get a refund, step by step', list('ol', [
    'Say what the AI should do, and how you will know it worked. Then choose your project folder.', 'Paste the prompt into your IDE and let the AI work.', 'Check the result. Your files are compared with how they were before.', 'If it did not work, finish and get your tokens back.'])),
  panel('How much you get back', [table([{ label: 'Checks that pass', cell: r => r[0] }, { label: 'Refund', cell: r => r[1] }], [
    ['Less than 45%', 'All the tokens charged'], ['45% to less than 75%', 'The part that was not done'], ['75% or more', 'None']], { caption: 'Refund by result' }),
  h('p', { class: 'muted small' }, 'An administrator sets the limits. A reviewer decides when a limit is reached, when you declined an edit, or when automatic refunds are off. Each request is refunded once.')]),
  panel('Claims with your own test evidence', [h('p', null, 'Use this for work that a file check cannot judge, such as failing tests. A reviewer decides it.'), list('ol', [
    'Make the request with an approved contract’s headers. Open the contract from the project page.', 'Open the request within 24 hours. It must have completed, and the model must have reported its token usage.',
    'Attach evidence from before and after the change, from the same environment and workload.', 'File the claim. A reviewer who is not you decides it.']),
  h('p', null, h('a', { href: '#/usage/requests' }, 'Open your requests'))]),
  h('p', { class: 'muted small' }, 'Refunds are simulated service credits. They are not insurance, money or tokens returned by a provider. A request made without a refund task or a contract cannot be refunded later.')];

function start() {
  const p = project() || (app.me.projects.filter(x => x.access).length === 1 ? app.me.projects.find(x => x.access) : null);
  if (!p) return empty(app.me.projects.some(x => x.access) ? 'Choose a project at the top of the page first.' : 'You are not a member of a project yet. Ask an administrator to add you.', isAdmin() ? h('a', { href: '#/projects' }, 'Open projects') : null);
  const box = h('div', { class: 'form' });
  const rows = h('div', { class: 'form' });
  /** @type {any[]} */
  const items = [];
  const add = () => {
    const kind = field({ name: 'kind', label: 'How will we know it worked?', type: 'select', options: KIND, onchange: () => { text.hidden = control(kind).value !== 'contains'; } });
    const path = field({ name: 'path', label: 'File', hint: 'From inside your project folder, such as src/hello.py', limit: 300 });
    const text = field({ name: 'text', label: 'Text it must contain', type: 'textarea', limit: 1000 });
    text.hidden = true;
    const item = { kind, path, text };
    const row = h('fieldset', { class: 'form check-row' }, h('div', { class: 'row' }, kind, path), text,
      items.length ? h('div', null, button('Remove this check', () => { items.splice(items.indexOf(item), 1); row.remove(); more.hidden = false; }, 'link')) : null);
    for (const wrap of [path, text]) control(wrap).addEventListener('input', () => problem(wrap, null));
    items.push(item);
    rows.append(row);
    more.hidden = items.length >= 10;
  };
  const control = wrap => wrap.querySelector('select,input,textarea');
  const more = button('Add another check', add, 'link');
  add();
  const problem = (wrap, wrong) => {
    const error = wrap.querySelector('.error');
    error.textContent = wrong || '';
    error.hidden = !wrong;
    control(wrap).toggleAttribute('aria-invalid', !!wrong);
    return wrong;
  };
  box.append(form([
    { name: 'goal', label: 'What should the AI do?', type: 'textarea', required: true, limit: 4000, hint: 'For example: Create src/hello.py that prints a greeting.' },
    rows, h('div', null, more),
  ], 'Choose folder and start', async v => {
    const list = [];
    /** @type {any} */
    let wrong = null;
    for (const item of items) {
      const kind = control(item.kind).value, path = tidy(control(item.path).value), text = control(item.text).value;
      const bad = problem(item.path, path ? inside(control(item.path).value) : 'File is required.') || problem(item.text, kind === 'contains' && !text.trim() ? 'Write the text the file must contain.' : null);
      wrong ||= bad && item;
      list.push({ kind, path, text: kind === 'contains' ? text : null });
    }
    if (wrong) return control(wrong.path).focus();
    const from = await choose();
    const before = await read(list, from);
    await post('/api/work', { project_id: p.id, goal: v.goal, folder: from.name, checks: list, before });
    await app.render();
  }));
  return panel(`Start a task in ${p.name}`, [h('p', { class: 'muted' }, 'Choose the folder you have open in your IDE. Its files stay on your device. Only a fingerprint of the files you name is sent.'), box]);
}

/** @param {any} w */
const prompt = w => `${w.goal}\n\nWhen you are done, all of this must be true:\n${w.checks.map(c => '- ' + label(c)).join('\n')}\n\nUse your file tools to make the change in this workspace. Do not only show the code in the chat.\nIf you cannot do it, stop and tell me the exact error.`;

/** @param {any} w */
function current(w) {
  const meter = live(async () => {
    const now = await get('/api/work/' + w.id);
    if (!now.covering) return note('warn', 'This started more than 12 hours ago, so new requests are no longer covered. Check the result now, or stop it and start again.');
    return [figures([['AI requests covered', number(now.requests), now.running ? `${now.running} running` : ''], ['Tokens charged so far', number(now.charged)]]),
      now.requests ? null : unlinked(await missed(now)) || h('p', { class: 'muted small' }, 'Nothing has arrived yet. Your IDE must use this gateway’s address and your own key. ', h('a', { href: '#/keys/setup' }, 'IDE setup'))];
  });
  const timer = setInterval(() => { if (!meter.isConnected) clearInterval(timer); else if (!document.hidden) meter.refresh(); }, 5000);
  return h('div', { class: 'form' },
    panel('Refund cover is on', [note('good', 'What you ask the AI in your IDE from now on is covered. There are no IDs or headers to copy.'), meter]),
    panel('1. Ask the AI in your IDE', [h('p', { class: 'muted' }, `Open the folder ${w.folder} in your IDE and paste this. In Cline, use Act mode and approve the edit.`), code(prompt(w), 'Prompt copied')]),
    panel('2. When the AI stops, check the result', [h('ul', { class: 'links' }, w.checks.map(c => h('li', null, label(c)))),
      h('div', { class: 'actions' }, button('Check the result', () => compare(w), 'main'),
        button('Stop without a refund', () => confirm('Stop this task?', 'Your requests stay charged and nothing is compared. You can start again at any time.', 'Stop', async () => { await del('/api/work/' + w.id); folder = null; await app.render(); }), 'link'))]));
}

/** @param {any} w */
async function compare(w) {
  /** @type {any} */
  const from = folder?.name === w.folder ? folder : await choose();
  if (from.name !== w.folder) { folder = null; throw new Error(`Choose the same folder as before: ${w.folder}.`); }
  const after = await read(w.checks, from);
  const held = w.checks.map((c, i) => holds(c, w.before[i], after[i]));
  const good = held.filter(Boolean).length, enough = good / held.length >= 0.75;
  dialog(good === held.length ? 'It worked' : enough ? 'Mostly done' : 'It did not work', close => [
    checks(w.checks.map((c, i) => ({ check: label(c), ok: held[i], detail: change(w.before[i], after[i]) }))),
    h('p', null, good === held.length ? 'Every check passes, so nothing is refunded.' : enough ? `${good} of ${held.length} checks pass. Work that passes three quarters of its checks or more is not refunded.`
      : `${good} of ${held.length} checks pass. If the AI has stopped, finish now to ask for ${good ? 'part of ' : ''}your tokens back.`),
    form([], enough ? 'Finish' : 'Finish and get my tokens back', async () => {
      const done = await post(`/api/work/${w.id}/finish`, { after });
      folder = null;
      close();
      await app.render();
      if (done.state === 'failed') await result(done); else toast('Finished. Nothing was refunded, because the work passed.');
    }, { cancel: close })]);
}

/** @param {any} before @param {any} after */
const change = (before, after) => (!before.exists && !after.exists ? 'Before: no file. After: still no file.' : !before.exists ? 'Before: no file. After: the file is there.' : !after.exists ? 'Before: the file was there. After: it is gone.' : before.hash === after.hash ? 'The file is the same as before.' : 'The file was edited.');

const REASON = {
  passed: 'Every check passed, so nothing was refunded.',
  mostly_passed: 'At least three quarters of the checks passed, so nothing was refunded.',
  no_requests: 'No AI request was linked to this task, so there is nothing to refund for it. Your IDE must use this gateway’s address and your own key.',
  nothing_claimable: 'No tokens could be claimed. The requests failed without a charge, or the model did not report its usage.',
  edit_declined: 'The IDE reported that you declined an edit, so a reviewer decides whether the AI was at fault. You do not need to do anything.',
  review: 'A reviewer decides this one. The comparison is already attached, and you do not need to do anything.',
  daily_limit: 'You reached the daily limit for automatic refunds. A reviewer decides the rest.',
  reserve_low: 'The refund is due, but the reserve or the monthly limit cannot cover all of it. An administrator has to add tokens or raise the limit, and then a reviewer confirms it.',
  refunded: 'The comparison showed that the work was not done, so the tokens were returned to your wallet.',
};

/** The person's own requests that arrived during a task but were not linked to it. @param {any} w */
async function missed(w) {
  const { rows } = await get('/api/requests' + query({ scope: 'mine' }));
  return rows.filter(r => r.created_at >= w.opened_at && (!w.closed_at || r.created_at <= w.closed_at));
}

/** @param {any[]} rows */
const unlinked = rows => (rows.length ? note('warn', `${rows.length === 1 ? 'A request' : number(rows.length) + ' requests'} arrived`, rows[0].project ? ` for ${rows[0].project}` : '', ', but not linked to this task. If you sent it from Cline, delete these custom headers and ask again: ',
  h('span', { class: 'mono' }, 'x-contract-id, x-contract-version, x-team-id, x-project-id'), '. ', h('a', { href: '#/usage/requests/' + rows[0].id }, 'Open the request')) : null);

/** @param {any} w */
async function result(w) {
  const lost = w.result?.reason === 'no_requests' ? unlinked(await missed(w)) : null;
  dialog(w.refunded ? `${number(w.refunded)} tokens refunded` : 'Result', () => [
  lost || note(w.refunded ? 'good' : w.state === 'failed' ? 'warn' : '', w.state === 'cancelled' ? 'You stopped this task. Nothing was compared.' : REASON[w.result.reason]),
  h('p', null, w.goal),
  w.result ? checks(w.checks.map((c, i) => ({ check: label(c), ok: w.result.held[i], detail: change(w.before[i], w.after[i]) }))) : null,
  w.result?.model_seen_failing ? h('p', { class: 'muted' }, 'The gateway also saw the AI write a tool command as text instead of running it. A model with better tool support will help.') : null,
  facts([['Charged', number(w.charged) + ' tokens'], ['Refunded', number(w.refunded) + ' tokens'], ['Started', when(w.opened_at)], ['Finished', when(w.closed_at)],
    ['Not refundable', w.result?.not_claimable ? `${w.result.not_claimable} requests without reported usage, or already claimed` : undefined]]),
  w.claims.length ? h('details', null, h('summary', null, w.claims.length === 1 ? 'Details of the claim' : `Details of ${w.claims.length} claims, one for each request`), h('ul', { class: 'links' }, w.claims.map(c => h('li', null, h('a', { href: '#/claims/' + c.id }, `Claim ${c.id.slice(0, 8)}`), ' ', tag(c.state), ` ${number(c.credited)} tokens`)))) : null]);
}

/** @param {any} w */
const outcome = w => (w.state === 'cancelled' ? tag('', 'Stopped') : w.state === 'passed' ? tag('completed', 'Worked') : w.claims.some(c => ['review', 'appealed', 'settlement_blocked'].includes(c.state)) ? tag('review', w.refunded ? 'Part refunded, rest in review' : 'With a reviewer') : w.refunded ? tag('settled', 'Refunded') : tag('failed', 'No refund'));

/** @param {any[]} rows */
const history = rows => panel('Earlier tasks', table([
  { label: 'What you asked', cell: w => button(w.goal.split('\n')[0].slice(0, 90), () => result(w), 'link') },
  { label: 'Result', cell: outcome }, { label: 'Charged', num: true, cell: w => number(w.charged) }, { label: 'Refunded', num: true, cell: w => number(w.refunded) }, { label: 'Started', cell: w => when(w.opened_at) }], rows, { caption: 'Earlier tasks' }));
