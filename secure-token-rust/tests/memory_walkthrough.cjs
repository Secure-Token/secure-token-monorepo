// Collaborative memory in a real browser, on real stores. Started by `memory_flow.py --browser`.
// Team plan, group note, private work, prepared run, cited memory, shared outcome, then revoked access.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const SHOTS = process.env.ST_TEST_SHOTS;
const pass = text => console.log('PASS browser: ' + text);
const pages = [];
let failed = async () => {};

(async () => {
  const who = JSON.parse(fs.readFileSync(0, 'utf8'));
  const browser = await chromium.launch();
  const problems = [];
  const person = async (name, options = {}) => {
    const context = await browser.newContext({ viewport: { width: 1360, height: 900 }, ...options });
    const page = await context.newPage();
    pages.push([name, page]);
    page.setDefaultTimeout(12000);
    page.on('pageerror', e => problems.push(`${name}: ${e.message}`));
    page.on('console', m => { if (m.type() === 'error' && !/Failed to load resource|Tick the box to confirm/.test(m.text())) problems.push(`${name}: ${m.text()}`); });
    return page;
  };
  const shot = async (page, name) => { await page.evaluate(() => document.getElementById('toasts')?.replaceChildren()).catch(() => {}); if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true }); };
  failed = async () => { for (const [name, page] of pages) await shot(page, 'failed-' + name).catch(() => {}); };
  const settled = page => page.waitForFunction(() => document.querySelector('#main > *') && !document.querySelector('[aria-busy]'));
  const go = async (page, path) => { await page.goto('about:blank'); await page.goto(`${who.base}/#/${path}`); await settled(page); };
  const sees = (page, text, options) => page.getByText(text, options).first().waitFor();
  const box = page => page.locator('dialog[open]').last();
  const closed = page => page.waitForFunction(() => !document.querySelector('dialog[open]'));
  const press = (scope, name) => scope.getByRole('button', { name, exact: true }).first().click();
  const enter = async (name, options) => {
    const page = await person(name, options);
    await page.goto(who.base + '/');
    await page.getByLabel('Personal key').fill(who[name.split(' ')[0]]);
    await page.keyboard.press('Enter');
    await page.locator('#main').waitFor();
    if (await page.locator('#pick-project').inputValue() === '') await page.locator('#pick-project').selectOption({ label: 'Checkout' });
    await settled(page);
    return page;
  };
  const write = async (page, kind, title, body, extra = async () => {}) => {
    await press(page, 'Write a document');
    await box(page).getByLabel('Type').selectOption(kind);
    await box(page).getByLabel('Title').fill(title);
    await box(page).getByLabel('Text', { exact: true }).fill(body);
    await extra(box(page));
    await press(box(page), 'Save');
    await page.getByRole('heading', { name: title, level: 1 }).waitFor();
    await settled(page);
    return page.url().split('/').pop();
  };
  const find = async (page, words) => { await page.getByLabel('Search for').fill(words); await press(page, 'Search'); };

  const [bob, ana, rev, cy] = [await enter('bob'), await enter('ana'), await enter('rev'), await enter('cy')];

  // A team plan, imported from a file, reviewed by the lead
  await go(bob, 'memory/team');
  await sees(bob, 'Members of Backend team');
  await sees(bob, 'Backend has no documents for this project yet.');
  await shot(bob, 'memory-team-empty');
  await press(bob, 'Write a document');
  await press(box(bob), 'Save');
  await sees(bob, 'Title is required.');
  const file = (name, text) => ({ name, mimeType: 'text/plain', buffer: Buffer.from(text) });
  await box(bob).getByLabel('Import a file').setInputFiles(file('plan.pdf', 'x'));
  await sees(bob, 'Only Markdown and plain text files can be imported.');
  await box(bob).getByLabel('Import a file').setInputFiles({ ...file('plan.md', ''), buffer: Buffer.from([0xff, 0xfe, 0x00]) });
  await sees(bob, 'The file is not UTF-8 text.');
  await box(bob).getByLabel('Import a file').setInputFiles(file('plan.md', '# Refund plan\n\nRetries must stop after 5 attempts. plan_marker is the feature flag.'));
  await bob.waitForFunction(() => document.querySelector('dialog [name=title]').value === 'Refund plan');
  await box(bob).getByLabel('Type').selectOption('plan');
  await shot(bob, 'memory-write');
  await press(box(bob), 'Save');
  await bob.getByRole('heading', { name: 'Refund plan', level: 1 }).waitFor();
  const plan = bob.url().split('/').pop();
  await sees(bob, 'Waiting for a team lead to approve it.');
  assert.equal(await bob.getByRole('button', { name: 'Review', exact: true }).count(), 0, 'an author cannot approve their own plan');
  await go(ana, 'memory/team');
  await ana.getByRole('link', { name: 'Refund plan' }).first().click();
  await press(ana, 'Review');
  await box(ana).getByLabel('Reason').fill('Matches what we agreed');
  await press(box(ana), 'Save review');
  await sees(ana, 'Reviewed by');
  await closed(ana);
  for (let i = 0; i < 20 && !(await ana.locator('#main .tag', { hasText: /^Indexed$/ }).count()); i++) { await ana.waitForTimeout(400); await go(ana, 'memory/document/' + plan); }
  await shot(ana, 'memory-document');
  await go(cy, 'memory/document/' + plan);
  await sees(cy, 'Not found, or not shared with you.');
  await go(cy, 'memory/team');
  await sees(cy, 'Frontend team');
  assert.equal(await cy.getByText('Refund plan').count(), 0);
  pass('a team plan is imported, reviewed by the lead, and invisible to the other team');

  // A group note and a private note
  await go(bob, 'memory/group');
  await sees(bob, 'Members of Refund squad');
  const blocker = await write(bob, 'blocker', 'Sandbox is down', 'The group_marker sandbox blocks refund testing.');
  await go(bob, 'memory/group');
  await shot(bob, 'memory-group');
  await go(bob, 'memory/personal');
  await sees(bob, 'Only you');
  const note = await write(bob, 'note', 'My reading', 'I suspect private_marker in the retry loop for refunds.');
  await sees(bob, 'Only models inside your network');
  for (const page of [ana, rev, cy]) { await go(page, 'memory/document/' + note); await sees(page, 'Not found, or not shared with you.'); }
  const owner = await enter('owner');
  for (const id of [note, blocker]) { await go(owner, 'memory/document/' + id); await sees(owner, 'Not found, or not shared with you.'); }
  await go(rev, 'memory/group');
  await sees(rev, 'You are not in a feature group in this project.');
  await go(bob, 'memory/personal');
  await find(bob, 'private_marker');
  await bob.locator('main pre').getByText('private_marker').first().waitFor();
  await shot(bob, 'memory-personal');
  pass('group and private notes stay with their readers, and an administrator sees neither');

  // Prepare and run a task
  await go(bob, 'tasks');
  await press(bob, 'Write a contract');
  await box(bob).getByLabel('Requirement').fill('Fix refund retries in src/pay.rs. Retries must stop after 9 attempts.');
  await box(bob).getByLabel('Acceptance criteria, one on each line').fill('Retries are limited');
  await press(box(bob), 'Save contract');
  await closed(bob);
  await press(bob, 'Start a task');
  await box(bob).getByLabel('Memory to work with').selectOption({ label: 'Backend team and Refund squad' });
  await press(box(bob), 'Create task');
  await bob.getByRole('heading', { name: 'Context prepared' }).waitFor();
  await settled(bob);
  await sees(bob, 'Context prepared.');
  for (const text of ['Refund plan', 'Sandbox is down']) await bob.getByRole('region', { name: 'Memory items' }).getByText(text).waitFor();
  await sees(bob, /5 attempts/);
  assert.equal(await bob.getByText('private_marker').count(), 0);
  await shot(bob, 'context-prepared');
  await bob.getByLabel('What should run').selectOption('engineer');
  await press(bob, 'Run');
  await bob.getByRole('heading', { name: 'Waiting for a reviewer' }).waitFor();
  await bob.getByRole('heading', { name: 'Memory used' }).waitFor();
  const task = bob.url().split('/').pop();
  await bob.getByRole('region', { name: 'Memory items' }).getByRole('link', { name: 'Refund plan' }).waitFor();
  await shot(bob, 'memory-used');
  await bob.getByRole('link', { name: 'How this context was prepared' }).click();
  await bob.getByRole('heading', { name: 'Order of preparation' }).waitFor();
  const steps = await bob.locator('#main ol > li').allInnerTexts();
  const at = text => steps.findIndex(s => s.startsWith(text));
  assert(at('Read project') < at('Read team') && at('Read team') < at('Read feature-group') && at('Read feature-group') < at('Read the request') && at('Read the request') < at('Wrote down') && at('Wrote down') < at('Sent'), steps.join('|'));
  await shot(bob, 'context-order');
  await bob.getByRole('link', { name: 'Refund plan' }).first().click();
  await bob.getByRole('heading', { name: 'Refund plan', level: 1 }).waitFor();
  pass('a run shows its context before it starts, and the cited memory and order after');

  // The reviewer is outside the group, so the requester writes a summary for them
  await go(rev, 'tasks/' + task);
  await sees(rev, 'This draft is not open to you');
  assert.equal(await rev.getByRole('button', { name: 'Submit verdict' }).count(), 0);
  await go(bob, 'tasks/' + task);
  await bob.getByLabel('Text for reviewers').fill('Limits retries and adds a test for the limit.');
  await press(bob, 'Save summary');
  await sees(bob, 'Tick the box to confirm.');
  await bob.getByLabel('Every reviewer in this project may read this text').check();
  await press(bob, 'Save summary');
  await sees(bob, /Saving again replaces it/);
  await go(rev, 'tasks/' + task);
  await sees(rev, 'Limits retries and adds a test for the limit.');
  await shot(rev, 'review-summary');
  await rev.getByLabel('Retries are limited').check();
  await rev.getByLabel('What did you check, and what did you see?').fill('The summary covers the limit');
  await press(rev, 'Submit verdict');
  await settled(rev);
  await go(bob, 'tasks/' + task);
  await bob.getByLabel('Reason', { exact: true }).fill('Good');
  await bob.getByLabel('Only you can read').fill('Check the retry loop first next time');
  await bob.getByLabel('Members of Refund squad can read').fill('outcome_marker: the limit lives in src/pay.rs');
  await bob.getByLabel('Members of Backend team can read').fill('Refund retries are limited to 5');
  await shot(bob, 'save-outcome');
  await press(bob, 'Save decision');
  await bob.getByRole('heading', { name: 'Accepted' }).waitFor();
  await go(ana, 'memory/group');
  await find(ana, 'outcome_marker');
  await ana.locator('main pre').getByText('outcome_marker').waitFor();
  await go(rev, 'memory/team');
  assert.equal(await rev.getByText('Refund retries are limited to 5').count(), 0, 'waits for a group member');
  await go(ana, 'memory/personal');
  assert.equal(await ana.getByText('Check the retry loop first').count(), 0);
  await go(bob, 'memory/personal');
  await sees(bob, 'Accepted');
  await shot(bob, 'work-history');
  pass('an outsider reviews a prepared summary, and one acceptance saves to three chosen audiences');

  // Share a private note as a separate copy
  await go(bob, 'memory/document/' + note);
  await press(bob, 'Share a copy');
  await box(bob).getByLabel('Who will read it').selectOption({ label: 'Members of Refund squad' });
  await box(bob).getByLabel('Text', { exact: true }).fill('Look at the retry loop: shared_marker.');
  await press(box(bob), 'Preview');
  await box(bob).getByRole('heading', { name: 'Check what they will read' }).waitFor();
  assert.equal(await box(bob).getByText('private_marker').count(), 0);
  await shot(bob, 'share-preview');
  await press(box(bob), 'Share this text');
  await sees(bob, 'Tick the box to confirm.');
  await box(bob).getByLabel('I checked this text and I may share it with these people').check();
  await press(box(bob), 'Share this text');
  await bob.waitForURL(url => !url.href.endsWith(note));
  await bob.locator('pre.text').getByText('shared_marker').waitFor();
  // Withdraw and delete are different things
  await go(bob, 'memory/group');
  const doomed = await write(bob, 'note', 'Temporary', 'doomed_marker');
  await press(bob, 'Withdraw');
  await press(box(bob), 'Withdraw');
  await sees(bob, 'Withdrawn. It is kept for its readers');
  await press(bob, 'Delete permanently');
  await sees(bob, 'cannot be recovered here');
  await press(box(bob), 'Delete permanently');
  await bob.waitForURL(/memory\/group$/);
  await go(bob, 'memory/document/' + doomed);
  await sees(bob, 'Not found, or not shared with you.');
  pass('sharing previews the exact text, and withdrawing and deleting do what they say');

  // Every new page on a phone, with the keyboard, and without sideways scrolling
  const phone = await enter('bob on a phone', { viewport: { width: 390, height: 844 }, colorScheme: 'dark' });
  for (const path of ['memory', 'memory/team', 'memory/group', 'memory/personal', 'memory/map', 'memory/document/' + plan, 'tasks/' + task]) {
    await go(phone, path);
    const wide = await phone.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert(wide <= 1, `${path} scrolls sideways by ${wide}px`);
    const unnamed = await phone.evaluate(() => [...document.querySelectorAll('input,select,textarea,button')].filter(e => !e.labels?.length && !e.getAttribute('aria-label') && !e.textContent.trim()).length);
    assert.equal(unnamed, 0, `${path} has controls without a name`);
    await shot(phone, 'phone-' + path.replace(/\/[0-9a-f-]{36}$/, '').replace('/', '-'));
  }
  await go(bob, 'memory/team');
  await bob.getByRole('button', { name: 'Write a document' }).focus();
  await bob.keyboard.press('Enter');
  await box(bob).waitFor();
  await bob.keyboard.press('Escape');
  await closed(bob);
  pass('the memory pages work on a phone and from the keyboard');

  // Vectors down: the page says so. Then the group membership ends.
  await bob.route('**/scoped-search', async r => { const answer = await r.fetch(); const body = await answer.json(); await r.fulfill({ json: { ...body, search: 'unavailable' } }); });
  await find(bob, 'plan_marker');
  await sees(bob, 'Search by meaning did not answer');
  await bob.unroute('**/scoped-search');
  await bob.route('**/api/projects/*/documents*', r => r.abort());
  await go(bob, 'memory/team');
  await sees(bob, 'The gateway did not answer.');
  await bob.unroute('**/api/projects/*/documents*');
  await go(owner, 'projects/' + who.project);
  await owner.locator('.tag', { hasText: 'Bob' }).getByRole('button', { name: 'Remove' }).first().click();
  await owner.waitForFunction(() => ![...document.querySelectorAll('.tag')].some(t => t.textContent.includes('Bob')));
  await shot(owner, 'project-teams');
  await go(bob, 'memory/document/' + blocker);
  await sees(bob, 'Not found, or not shared with you.');
  await go(bob, 'memory/group');
  await sees(bob, 'You are not in a feature group in this project.');
  await go(bob, 'tasks/' + task);
  await sees(bob, 'It was written from memory you can no longer read.');
  assert.equal(await bob.getByRole('heading', { name: 'Draft', exact: true }).count(), 0);
  await shot(bob, 'access-ended');
  await go(bob, 'memory/document/' + plan);
  await bob.getByRole('heading', { name: 'Refund plan', level: 1 }).waitFor();
  pass('leaving the group ends access to its notes and to drafts built from them, and team memory stays');

  assert.deepEqual(problems, []);
  await browser.close();
})().catch(async error => { console.error(error); await failed(); process.exit(1); });
