// Browser journeys for the dashboard. Started by browser_flow.py, which supplies a disposable stack.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const SHOTS = process.env.ST_TEST_SHOTS;
const SHA = 'a'.repeat(40);
const PAGES = ['overview', 'work', 'work/how', 'people', 'people/members', 'people/invitations', 'people/roles', 'projects', 'keys', 'keys/setup', 'keys/check', 'models', 'usage', 'usage/requests', 'usage/limits',
  'usage/funding', 'memory', 'memory/team', 'memory/group', 'memory/personal', 'memory/map', 'tasks', 'claims', 'services', 'audit'];
const pass = text => console.log('PASS browser: ' + text);

let onFailure = async () => {};
(async () => {
  const { base, key, upstream } = JSON.parse(fs.readFileSync(0, 'utf8'));
  const browser = await chromium.launch();
  const problems = [];
  const pages = [];

  const person = async (name, options = {}) => {
    const context = await browser.newContext({ viewport: { width: 1360, height: 900 }, permissions: ['clipboard-read', 'clipboard-write'], ...options });
    const page = await context.newPage();
    pages.push([name, page]);
    page.setDefaultTimeout(12000);
    page.on('pageerror', e => problems.push(`${name}: ${e.message}`));
    page.on('console', m => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) problems.push(`${name}: ${m.text()}`); });
    return page;
  };
  const go = async (page, path) => {
    await page.goto(`${base}/#/${path}`);
    await page.waitForFunction(() => document.querySelector('#main > *') && !document.querySelector('[aria-busy]'));
  };
  onFailure = async () => { for (const [name, page] of pages) await shot(page, 'failed-' + name).catch(() => {}); };
  const settled = page => page.waitForFunction(() => !document.querySelector('[aria-busy]'));
  const shot = async (page, name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true }); };
  const sees = (page, text, options) => page.getByText(text, options).first().waitFor();
  const box = page => page.locator('dialog[open]').last();
  const closed = page => page.waitForFunction(() => !document.querySelector('dialog[open]'));
  const press = (scope, name) => scope.getByRole('button', { name, exact: true }).click();
  const signIn = async (page, secret) => {
    await page.goto(base + '/');
    await page.getByLabel('Personal key').fill(secret);
    await press(page, 'Sign in');
    await page.locator('#main').waitFor();
  };

  // Sign-in, keyboard only
  const owner = await person('owner');
  await owner.goto(base + '/');
  await owner.getByLabel('Personal key').fill('"' + key + '"');
  await owner.keyboard.press('Enter');
  await sees(owner, 'Remove the quotation marks around the key.');
  await shot(owner, 'sign-in');
  await owner.getByLabel('Personal key').fill('sk-st-' + '0'.repeat(64));
  await owner.keyboard.press('Enter');
  await sees(owner, 'The key or session is not valid');
  await owner.getByLabel('Personal key').fill(key);
  await owner.keyboard.press('Enter');
  await owner.locator('#main').waitFor();
  assert(!(await owner.evaluate(() => JSON.stringify([localStorage, sessionStorage, location.href, document.cookie]))).includes('sk-st-'));
  pass('sign-in, field errors, keyboard submit and no key in browser storage');

  // Administrator sets up real records. Everything starts empty.
  await go(owner, 'usage');
  await sees(owner, /No requests from/);
  await go(owner, 'audit');
  await owner.getByLabel('Name', { exact: true }).fill('Olive');
  await press(owner, 'Save profile');
  await owner.locator('.who').getByText('Olive').waitFor();
  await go(owner, 'people');
  await press(owner, 'Create team');
  await press(box(owner), 'Create team');
  await sees(owner, 'Team name is required.');
  await box(owner).getByLabel('Team name').fill('Payments');
  await press(box(owner), 'Create team');
  await owner.getByRole('link', { name: 'Payments' }).waitFor();
  await go(owner, 'projects');
  await press(owner, 'Create project');
  await box(owner).getByLabel('Project name').fill('Checkout');
  await box(owner).getByLabel('Current commit').fill('abc');
  await press(box(owner), 'Create project');
  await sees(owner, 'Enter the full 40-character commit SHA.');
  await box(owner).getByLabel('Current commit').fill(SHA);
  await press(box(owner), 'Create project');
  await owner.getByRole('heading', { name: 'Checkout', level: 1 }).waitFor();
  await go(owner, 'models');
  await press(owner, 'Register a model');
  for (const [label, value] of [['Alias', 'pilot'], ['Exact model ID on the server', 'fixture'], ['Server name', 'Fixture'], ['Server URL', upstream + '/v1']]) await box(owner).getByLabel(label, { exact: true }).fill(value);
  await press(box(owner), 'Register model');
  await closed(owner);
  await press(owner, 'Check now');
  await box(owner).getByText('4,096 tokens').first().waitFor();
  await owner.keyboard.press('Escape');
  await closed(owner);
  pass('team, project and model set-up with validation, live probe and Escape on dialogs');

  // Invitations
  const invite = async (name, role) => {
    await go(owner, 'people/invitations');
    await press(owner, 'Invite someone');
    await box(owner).getByLabel('Their name').fill(name);
    await box(owner).getByLabel('Role').selectOption(role);
    await box(owner).getByLabel('Starting wallet, in simulated tokens').fill('50000');
    await press(box(owner), 'Create invitation link');
    await sees(owner, 'No email was sent.');
    const link = await box(owner).locator('.secret').innerText();
    if (role === 'developer') await shot(owner, 'invitation-link');
    await press(box(owner), 'Close');
    return link;
  };
  const accept = async (page, link) => {
    await page.goto(link);
    await sees(page, 'It does not add your device to the Tailscale network.');
    await press(page, 'Accept and create my key');
    const secret = await page.locator('.secret').innerText();
    assert(!page.url().includes('st-invite-'));
    await page.getByLabel('I have saved this key').check();
    await press(page, 'Continue to IDE setup');
    await page.getByRole('heading', { name: 'Cline settings' }).waitFor();
    return secret;
  };
  const link = await invite('Asha', 'developer');
  const asha = await person('asha');
  const ashaKey = await accept(asha, link);
  await settled(asha);
  await sees(asha, '4,096 tokens. Set Cline to this value.');
  await shot(asha, 'ide-setup');
  const again = await person('reused link');
  await again.goto(link);
  await sees(again, 'This invitation cannot be used');
  const ravi = await person('ravi');
  await accept(ravi, await invite('Ravi', 'reviewer'));
  await asha.reload();
  await asha.getByRole('heading', { name: 'Cline settings' }).waitFor();
  assert(!(await asha.content()).includes(ashaKey), 'the key must be gone after a reload');
  pass('invitation link, one-time acceptance, key shown once and IDE setup');

  // Connection check
  await go(asha, 'keys/check');
  await asha.getByLabel('Base URL from your IDE').fill(base + '/v1/v1');
  await press(asha, 'Check the address');
  await sees(asha, 'The URL contains /v1 twice.');
  await asha.getByLabel('Key to test').fill(ashaKey);
  await press(asha, 'Run the check');
  await sees(asha, 'File edits and tests');
  const results = await asha.locator('ul.checks > li').evaluateAll(all => all.map(e => [e.className, e.innerText.split('\n')[1] || e.innerText]));
  assert.equal(results.filter(r => r[0] === 'bad').length, 0, JSON.stringify(results));
  assert.equal(results.filter(r => r[0] === 'good').length, 8, JSON.stringify(results));
  await shot(asha, 'connection-check');
  await go(asha, 'usage');
  await asha.locator('.figures dd').getByText(/^30 /).first().waitFor();
  await shot(asha, 'usage');
  await go(asha, 'usage/limits');
  await asha.getByLabel('Prompt size in tokens').fill('30000');
  await press(asha, 'Would this fit?');
  await sees(asha, /would be refused with status 402 by: wallet/);
  await shot(asha, 'limits');
  pass('layered connection check, usage from real requests and a limit forecast');

  // Task: draft, independent review, decision, publication, reuse
  await go(asha, 'tasks');
  await press(asha, 'Write a contract');
  await box(asha).getByLabel('Requirement').fill('Improve the exporter');
  await box(asha).getByLabel('Acceptance criteria, one on each line').fill('Preserve ordering\nDocument the change');
  await press(box(asha), 'Save contract');
  await closed(asha);
  await press(asha, 'Start a task');
  await press(box(asha), 'Create task');
  await asha.getByRole('heading', { name: 'Improve the exporter', level: 1 }).waitFor();
  await press(asha, 'Run');
  await asha.getByRole('heading', { name: 'Waiting for a reviewer' }).waitFor();
  await sees(asha, 'Engineer finished');
  const task = asha.url().split('/').pop();
  await go(ravi, 'overview');
  await ravi.getByRole('link', { name: 'Improve the exporter' }).click();
  for (const c of ['Preserve ordering', 'Document the change']) await ravi.getByLabel(c).check();
  await ravi.getByLabel('What did you check, and what did you see?').fill('Read the draft against both criteria');
  await shot(ravi, 'verification');
  await press(ravi, 'Submit verdict');
  await sees(ravi, 'Reviewer’s evidence:');
  await press(asha, 'Refresh');
  await asha.getByLabel('Reason').fill('Meets both criteria');
  await asha.getByLabel('Members of Payments team can read').fill('tie_rule_73 keep the order of equal timestamps');
  await press(asha, 'Save decision');
  await asha.getByRole('heading', { name: 'Accepted' }).waitFor();
  await asha.getByLabel('Note', { exact: true }).fill('My private reasoning');
  await press(asha, 'Save note');
  await sees(asha, 'Note saved.');
  await shot(asha, 'task');
  await go(ravi, 'memory/team');
  await ravi.getByLabel('Search for').fill('tie_rule_73');
  await press(ravi, 'Search');
  await ravi.locator('main pre').getByText('tie_rule_73').waitFor();
  await ravi.locator('main ul a[href*="memory/document"]').first().click();
  await ravi.getByRole('link', { name: 'An accepted agent task' }).waitFor();
  await shot(ravi, 'memory-document');
  for (const page of [ravi, owner]) for (const place of ['personal', 'team']) { await go(page, 'memory/' + place); assert.equal(await page.getByText('My private reasoning').count(), 0); }
  await go(asha, 'memory/personal');

  await asha.getByRole('region', { name: 'Documents' }).getByRole('link').first().click();
  await sees(asha, 'My private reasoning');
  await go(owner, 'tasks/' + task);
  await sees(owner, 'Your role does not allow this.');
  pass('three-step run, independent review, publication, teammate reuse and private notes');

  // Claim: an ordinary request is not eligible, a covered one is settled once
  await go(asha, 'usage/requests');
  await asha.getByRole('row').filter({ hasText: 'No' }).getByRole('link').first().click();
  await asha.getByRole('heading', { name: 'Coverage' }).waitFor();
  assert.equal(await asha.getByRole('button', { name: 'File a claim' }).count(), 0);
  await shot(asha, 'request-not-covered');
  await go(asha, 'tasks/' + task);
  await asha.locator('a.id[href*="usage/requests"]').first().click();
  await asha.getByRole('heading', { name: 'Coverage' }).waitFor();
  const before = { schema_version: 1, commit_sha: SHA, captured_at: new Date().toISOString(), build_passed: true, tests_passed: 4, tests_total: 4, environment_hash: 'e', workload_hash: 'w', artifact_hash: 'pre', changed_paths: [], log_signatures: [], cpu_millis: null, peak_memory_bytes: null, latency_micros: null };
  for (const [name, json] of [['Attach before', before], ['Attach after', { ...before, build_passed: false, tests_passed: 0, artifact_hash: 'post' }]]) {
    await press(asha, name);
    await box(asha).getByLabel('Snapshot JSON').fill(JSON.stringify(json));
    await press(box(asha), 'Attach evidence');
    await closed(asha);
    await settled(asha);
  }
  await press(asha, 'File a claim');
  await box(asha).getByLabel('What failed, and which criterion does it break?').fill('The build broke');
  await press(box(asha), 'File claim');
  await asha.waitForURL(/#\/claims\//);
  const claim = asha.url().split('/').pop();
  for (let i = 0; i < 20; i++) { await go(ravi, 'overview'); await go(ravi, 'claims/' + claim); if (await ravi.getByRole('heading', { name: 'Review' }).count()) break; await ravi.waitForTimeout(700); }
  await ravi.getByLabel('What caused the failure?').selectOption('model');
  for (const [label, value] of [['Meets the requirement, 0 to 1', '0.1'], ['Static analysis, 0 to 1', '0.1'], ['Change is appropriate, 0 to 1', '0.1'], ['Your confidence, 0 to 1', '0.9']]) await ravi.getByLabel(label).fill(value);
  await ravi.getByLabel('Rationale').fill('The change breaks the build');
  await sees(ravi, 'Credit of 10 tokens from the reserve, if the reserve can cover it.');
  await shot(ravi, 'claim-review');
  await press(ravi, 'Submit decision');
  await ravi.getByRole('heading', { name: 'Decision' }).waitFor();
  await ravi.locator('.tag', { hasText: 'Settled' }).waitFor();
  await go(asha, 'claims');
  await go(asha, 'claims/' + claim);
  await asha.locator('dd').getByText(/^10 tokens,/).waitFor();
  pass('ineligible chat, evidence, review preview that matches the server and one credit');

  // Administrator operations
  await go(owner, 'usage/funding');
  await owner.getByLabel('Account').selectOption({ label: 'Claim reserve, 9,990' });
  await owner.getByLabel('Tokens', { exact: true }).fill('10');
  await owner.getByLabel('Reason', { exact: true }).fill('Top up after the claim');
  await press(owner, 'Move tokens');
  await owner.locator('.figures dd').getByText('10,000', { exact: true }).waitFor();
  await go(owner, 'audit');
  await press(owner, 'Check the chain');
  await sees(owner, 'The chain is intact.');
  await go(owner, 'services');
  await owner.getByRole('row').filter({ hasText: 'Worker' }).getByText('Running').waitFor();
  await sees(owner, 'No runner. Tests are not run automatically');
  pass('audited funding, audit chain and live service state');

  // Token refunds: the files are compared and the tokens come back, with no IDs to copy
  const disk = files => asha.evaluate(files => {
    const missing = () => { throw new DOMException('missing', 'NotFoundError'); };
    const dir = (name, at) => ({ name, getDirectoryHandle: async part => (Object.keys(files).some(f => f.startsWith(at + part + '/')) ? dir(part, at + part + '/') : missing()),
      getFileHandle: async part => (at + part in files ? { getFile: async () => new File([files[at + part]], part) } : missing()) });
    window.showDirectoryPicker = async () => dir('BUSI', '');
    window.disk = files;
  }, files);
  const wallet = async () => (await asha.evaluate(() => fetch('/api/work').then(r => r.json())))[0];
  const say = (extra = {}) => fetch(base + '/v1/chat/completions', { method: 'POST', headers: { Authorization: 'Bearer ' + ashaKey, 'Content-Type': 'application/json', ...extra },
    body: JSON.stringify({ model: 'pilot', stream: true, max_tokens: 100, messages: [{ role: 'user', content: 'Create src/hello.py' }], tools: [{ type: 'function', function: { name: 'editor', parameters: { type: 'object' } } }] }) }).then(r => r.text());
  await go(asha, 'work');
  await disk({ 'README.md': 'hi' });
  await press(asha, 'Choose folder and start');
  await sees(asha, 'What should the AI do? is required.');
  await asha.getByLabel('What should the AI do?').fill('Create src/hello.py that prints Hello from Secure-Token');
  await press(asha, 'Choose folder and start');
  await sees(asha, 'File is required.');
  await asha.getByLabel('File', { exact: true }).fill('C:\\Users\\x\\hello.py');
  await press(asha, 'Choose folder and start');
  await sees(asha, 'Write the path from inside the project folder');
  await asha.getByLabel('File', { exact: true }).fill('src\\hello.py');
  await asha.getByLabel('How will we know it worked?').selectOption({ label: 'This file contains certain text' });
  await asha.getByLabel('Text it must contain').fill('Hello from Secure-Token');
  await shot(asha, 'work-start');
  await press(asha, 'Choose folder and start');
  await sees(asha, 'Refund cover is on');
  await say();
  await asha.locator('.figures dd').getByText('10', { exact: true }).waitFor();
  await shot(asha, 'work-open');
  await press(asha, 'Check the result');
  await box(asha).getByText('It did not work').waitFor();
  await sees(asha, 'Before: no file. After: still no file.');
  await shot(asha, 'work-compare');
  await press(box(asha), 'Finish and get my tokens back');
  await sees(asha, '10 tokens refunded');
  await shot(asha, 'work-refunded');
  assert.deepEqual([(await wallet()).refunded, (await wallet()).state], [10, 'failed']);
  await press(box(asha), 'Close');
  await go(asha, 'claims/' + (await wallet()).claims[0].id);
  await sees(asha, 'Automatic comparison of the files before and after');
  await shot(asha, 'work-claim');
  // An old contract header in the IDE sends the request elsewhere. The page says so instead of saying that nothing arrived.
  const old = await asha.evaluate(async () => { const { rows } = await fetch('/api/requests?scope=mine').then(r => r.json()); return fetch('/api/requests/' + rows[0].id).then(r => r.json()); });
  const team = await asha.evaluate(id => fetch('/api/session').then(r => r.json()).then(me => me.projects.find(p => p.id === id).team_id), old.project_id);
  await go(asha, 'work');
  await disk({ 'README.md': 'hi' });
  await asha.getByLabel('What should the AI do?').fill('Create src/other.py');
  await asha.getByLabel('File', { exact: true }).fill('src/other.py');
  await press(asha, 'Choose folder and start');
  await sees(asha, 'Nothing has arrived yet.');
  await say({ 'x-team-id': team, 'x-project-id': old.project_id, 'x-contract-id': old.contract_id, 'x-contract-version': String(old.contract_version) });
  await sees(asha, 'but not linked to this task');
  await shot(asha, 'work-unlinked');
  await press(asha, 'Check the result');
  await press(box(asha), 'Finish and get my tokens back');
  await box(asha).getByText('but not linked to this task').waitFor();
  await press(box(asha), 'Close');
  // The menu has one entry for refunds and claims, and old addresses still open
  assert.equal(await asha.locator('nav[aria-label=Main]').getByText('Insurance').count(), 0);
  await go(asha, 'claims');
  assert.equal(await asha.locator('nav[aria-label=Main] [aria-current=page]').innerText(), 'Token refunds');
  assert.equal(await asha.locator('.tabs [aria-current=page]').innerText(), 'My claims');
  await shot(asha, 'work-claims');
  await asha.locator('.tabs').getByText('How it works').click();
  await sees(asha, 'How much you get back');
  await shot(asha, 'work-how');
  // A page reload forgets the folder, so it is asked for again. Work that succeeded is not refunded.
  await go(asha, 'work');
  await disk({ 'README.md': 'hi' });
  await asha.getByLabel('What should the AI do?').fill('Create src/hello.py');
  await asha.getByLabel('File', { exact: true }).fill('src/hello.py');
  await press(asha, 'Choose folder and start');
  await sees(asha, 'Refund cover is on');
  await say();
  await asha.reload();
  await sees(asha, 'Refund cover is on');
  await disk({ 'src/hello.py': 'print()' });
  await press(asha, 'Check the result');
  await sees(asha, 'Every check passes, so nothing is refunded.');
  await press(box(asha), 'Finish');
  await closed(asha);
  await sees(asha, 'Worked');
  await shot(asha, 'work-history');
  pass('token refunds: field errors, live count, comparison, refund, reload and a passing result');

  // Every page for every role: no script errors, no sideways scroll on a phone
  const look = async (page, name) => {
    for (const path of PAGES) {
      await go(page, path);
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      assert(wide <= 1, `${name} ${path} scrolls sideways by ${wide}px`);
      const unnamed = await page.evaluate(() => [...document.querySelectorAll('input,select,textarea,button')].filter(e => !e.labels?.length && !e.getAttribute('aria-label') && !e.textContent.trim()).length);
      assert.equal(unnamed, 0, `${name} ${path} has controls without a name`);
      await shot(page, `${name}-${path.replace('/', '-')}`);
    }
  };
  await look(owner, 'desktop');
  for (const page of [asha, ravi]) for (const path of PAGES) await go(page, path);
  const phone = await person('phone', { viewport: { width: 390, height: 844 }, colorScheme: 'dark' });
  await signIn(phone, key);
  await phone.locator('#pick-project').selectOption({ label: 'Checkout' });
  await look(phone, 'phone-dark');
  await press(phone, 'Menu');
  await phone.getByRole('link', { name: 'Services' }).click();
  await phone.getByRole('heading', { name: 'Services', level: 1 }).waitFor();
  pass('all pages for three roles, at desktop and phone width, with named controls');

  // Failure and loss of access
  await owner.route('**/api/teams', r => r.abort());
  await go(owner, 'people');
  await sees(owner, 'The gateway did not answer.');
  await owner.unroute('**/api/teams');
  await press(owner, 'Try again');
  await owner.getByRole('link', { name: 'Payments' }).waitFor();
  await go(asha, 'keys');
  await press(asha, 'Revoke');
  await press(box(asha), 'Revoke key');
  await sees(asha, 'Your session ended. Sign in again to continue.');
  await press(ravi, 'Sign out');
  await ravi.getByLabel('Personal key').waitFor();
  await go(ravi, 'overview').catch(() => {});
  assert.equal(await ravi.locator('#main').count(), 0);
  pass('retry after an outage, revoked key ends the session and sign-out');

  assert.deepEqual(problems, []);
  await browser.close();
})().catch(async error => { console.error(error); await onFailure(); process.exit(1); });
