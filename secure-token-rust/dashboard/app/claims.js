// @ts-check
import { get, post, isReviewer } from './api.js';
import { h, live, panel, heading, table, form, button, empty, note, facts, number, tag, when, dialog, id } from './ui.js';

const LABEL = 'Credits are simulated service credits. They are not insurance, money or tokens returned by a provider.';
const WEIGHTS = { tests: 0.4, semantic: 0.3, static_analysis: 0.15, delta: 0.15 };
const FAULT = { model: 'The model’s answer was wrong', platform: 'The platform failed', prompt: 'The request was unclear or wrong', developer_environment: 'The developer’s environment', unknown: 'Cannot tell' };
const ORIGIN = { computed: 'Computed by the gateway', worker: 'Captured by the worker', developer_submitted: 'Submitted by the developer' };

/** @param {string[]} path */
export default ([open]) => (open ? detail(open) : list());

const list = () => [heading('Insurance', LABEL, isReviewer() ? null : h('a', { class: 'button', href: '#/work' }, 'Start protected work')),
  isReviewer() ? null : note('', 'The easy way is ', h('a', { href: '#/work' }, 'Protected work'), '. It compares your files before and after, files the claim and refunds you. You do not copy any IDs. The steps below are for claims with your own test evidence.'),
  live(async () => {
    const rows = await get('/api/claims');
    return panel(isReviewer() ? 'Claims in the organization' : 'Your claims', rows.length ? table([
      { label: 'Claim', cell: c => h('a', { href: '#/claims/' + c.id, class: 'id' }, c.id.slice(0, 8)) }, { label: 'State', cell: c => tag(c.state) }, { label: 'Credited', num: true, cell: c => number(c.credited) },
      { label: 'Filed', cell: c => when(c.submitted_at) }, { label: 'Request', cell: c => id(c.request_id, 'Request ID') }], rows, { caption: 'Claims' })
      : empty(isReviewer() ? 'No claims to review.' : 'You have no claims. File one from a covered request that failed its contract.', isReviewer() ? null : h('a', { href: '#/usage/requests' }, 'Open your requests')));
  }),
  panel('When a request can be claimed', [h('ol', null, [
    'The request was made during protected work, or with an approved contract’s headers. Coverage cannot be added afterwards.', 'It completed, and the model server reported its token usage.', 'The claim is filed within 24 hours, once for each request.',
    'Evidence from before and after the change is comparable: same environment and same workload.', 'Protected work is refunded automatically within the limits an administrator sets. In every other case a reviewer who is not the claimant decides. Any credit comes from the reserve and is recorded once in the ledger.'].map(t => h('li', null, t))),
  h('p', { class: 'muted small' }, 'An IDE chat outside protected work has no contract, so it cannot be claimed. Claims are never approved by the model.')])].filter(Boolean);

/** @param {string} claim */
const detail = claim => live(async () => {
  const c = await get(`/api/claims/${claim}/detail`);
  const evidence = kind => c.evidence.find(e => e.kind === kind);
  const comparable = evidence('delta')?.payload.comparable === true;
  const d = c.decision;
  return [
    heading(`Claim ${c.id.slice(0, 8)}`, h('span', null, `${c.mine ? 'Filed by you' : `Filed by ${c.claimant}`} ${when(c.submitted_at)} · `, h('a', { href: '#/claims' }, 'All claims')), tag(c.state)),
    h('p', { class: 'muted small' }, LABEL),
    c.state === 'submitted' ? note('', 'Waiting for the worker to prepare the evidence. If this does not change, check the worker on the Services page.') : null,
    c.state === 'settlement_blocked' ? note('warn', 'The claim is payable, but the reserve is too low. After an administrator funds the reserve, a reviewer submits the decision again. Nothing has been credited.') : null,
    h('div', { class: 'cols' },
      panel('The claim', [h('p', null, c.statement), c.appeal_statement ? h('p', null, h('strong', null, 'Appeal: '), c.appeal_statement) : null, facts([['Project', c.project || 'None'], ['Request', c.mine ? h('a', { href: '#/usage/requests/' + c.request_id }, c.request_id.slice(0, 8)) : id(c.request_id, 'Request ID')], ['Model', c.model || 'None'],
        ['Tokens debited', number(c.eligible_debit)], ['Credited', number(c.credited)], ['Ledger entry', c.ledger_event ? `${number(c.ledger_event.amount)} tokens, ${when(c.ledger_event.at)}` : 'None']])]),
      panel('The contract', [h('p', null, c.contract.requirements), h('ol', null, (c.contract.criteria || []).map(x => h('li', null, x)))])),
    panel('Evidence', [comparable ? note('good', 'Both snapshots used the same environment and workload, so they can be compared.') : note('warn', evidence('pre') && evidence('post') ? (evidence('delta') ? 'The snapshots used different environments or workloads, so they cannot support a credit.' : 'The snapshots have not been compared yet.') : 'A snapshot is missing. Without both, a finding against the model or platform cannot be credited.'),
      c.evidence.length ? table([{ label: 'Snapshot', cell: e => ({ pre: 'Before', post: 'After', delta: 'Comparison' }[e.kind]) }, { label: 'Origin', cell: e => ORIGIN[e.origin] }, { label: 'Build', cell: e => (e.kind === 'delta' ? '' : e.payload.build_passed === true ? 'Passed' : e.payload.build_passed === false ? 'Failed' : 'Not measured') },
        { label: 'Tests', num: true, cell: e => (e.kind === 'delta' ? '' : `${e.payload.tests_passed} of ${e.payload.tests_total}`) }, { label: 'Captured', cell: e => when(e.captured_at) }, { label: 'Contents', cell: e => button('Open', () => dialog('Evidence', () => h('pre', { tabindex: '0' }, JSON.stringify(e.payload, null, 2))), 'link') }], c.evidence, { caption: 'Evidence' }) : null,
      h('p', { class: 'muted small' }, 'Evidence submitted by the developer is a statement by the claimant. Weigh it that way.')]),
    d ? panel('Decision', [d.quality ? facts([['Fault', FAULT[d.fault]], ['Quality', `${d.quality.score.toFixed(2)}, ${{ pass: 'pass', partial: 'partial', fail: 'fail' }[d.quality.band]}`], ['Confidence', d.quality.confidence.toFixed(2)], ['Decided by', d.automatic ? 'Automatic comparison of the files before and after' : c.reviewer], ['Decided', when(c.resolved_at)], ['Rationale', d.rationale]]) : h('pre', null, JSON.stringify(d, null, 2)),
      c.state === 'review' ? note('warn', 'The last review was not conclusive. Confidence below 0.60 or an unknown fault keeps the claim open.') : null]) : null,
    c.can_review ? panel('Review', review(c, comparable, evidence('post')?.payload)) : null,
    c.can_appeal ? panel('Appeal', [h('p', { class: 'muted' }, 'You can appeal once, within 7 days of the decision.'), form([{ name: 'statement', label: 'What did the review get wrong?', type: 'textarea', required: true, limit: 4000 }], 'Send appeal', async v => { await post(`/api/claims/${claim}/appeal`, v); location.reload(); })]) : null,
  ].filter(Boolean);
});

/** @param {any} c @param {boolean} comparable @param {any} after */
function review(c, comparable, after) {
  const measured = comparable && after.tests_total > 0;
  const out = h('div', { class: 'form', 'aria-live': 'polite' });
  const cap = Math.max(0, Math.min(c.policy.claim_cap, c.policy.monthly_remaining));
  const rating = (name, label, hint, value) => /** @type {any} */ ({ name, label, type: 'number', min: 0, max: 1, step: '0.01', required: true, hint, value, onchange: () => preview() });
  const el = form([
    { name: 'fault', label: 'What caused the failure?', type: 'select', value: 'unknown', options: Object.entries(FAULT), onchange: () => preview() },
    [rating('tests', 'Tests, 0 to 1', measured ? `Taken from the evidence: ${after.tests_passed} of ${after.tests_total}. Your value is ignored.` : 'Share of relevant tests that pass.', measured ? (after.tests_passed / after.tests_total).toFixed(2) : ''), rating('semantic', 'Meets the requirement, 0 to 1', 'Your judgement against the contract.', '')],
    [rating('static_analysis', 'Static analysis, 0 to 1', '1 means no new findings.', ''), rating('delta', 'Change is appropriate, 0 to 1', 'Size and place of the change.', '')],
    rating('confidence', 'Your confidence, 0 to 1', 'Below 0.60 the claim stays open.', ''),
    { name: 'build_failed', label: 'The build fails after the change', type: 'checkbox', value: comparable && after.build_passed === false, onchange: () => preview() }, { name: 'critical_finding', label: 'There is a critical security finding', type: 'checkbox', onchange: () => preview() }, out,
    { name: 'rationale', label: 'Rationale', type: 'textarea', required: true, limit: 4000, hint: 'The claimant reads this.' },
  ], 'Submit decision', async v => {
    const { fault, rationale, ...signals } = v;
    await post(`/api/claims/${c.id}/review`, { fault, rationale, signals });
    location.reload();
  });
  /** Same rule as st-core quality.rs, scoring version 1. The server computes the decision that counts. */
  const preview = () => {
    const get = name => el.elements.namedItem(name);
    const values = ['tests', 'semantic', 'static_analysis', 'delta', 'confidence'].map(n => get(n).value);
    if (values.some(v => v === '')) return out.replaceChildren(h('p', { class: 'muted small' }, 'Fill in the ratings to preview the result.'));
    const [tests, semantic, static_analysis, delta, given] = values.map(Number), fault = get('fault').value;
    const s = { tests: measured ? after.tests_passed / after.tests_total : tests, semantic, static_analysis, delta };
    let q = Object.entries(WEIGHTS).reduce((sum, [k, w]) => sum + w * s[k], 0);
    if (get('build_failed').checked || get('critical_finding').checked || (comparable && after.build_passed === false)) q = Math.min(q, 0.2);
    const payable = ['model', 'platform'].includes(fault);
    const confidence = payable && !comparable ? Math.min(given, 0.59) : given;
    const band = q >= 0.75 ? 'pass' : q >= 0.45 ? 'partial' : 'fail';
    let credit = 0, text;
    if (confidence < 0.6 || fault === 'unknown' || (fault === 'platform' && band === 'pass')) text = 'The claim stays open for another review.';
    else {
      if (fault === 'platform' || (fault === 'model' && band === 'fail')) credit = c.eligible_debit;
      else if (fault === 'model' && band === 'partial') credit = Math.floor(c.eligible_debit * Math.round((1 - q) * 10000) / 10000);
      credit = Math.min(credit, cap);
      text = credit > 0 ? `Credit of ${number(credit)} tokens from the reserve, if the reserve can cover it.` : 'The claim is rejected.';
    }
    out.replaceChildren(h('h3', null, 'Preview'), facts([['Quality', `${Object.entries(WEIGHTS).map(([k, w]) => `${w} × ${s[k].toFixed(2)}`).join(' + ')} = ${q.toFixed(2)}, ${band}`], ['Confidence', confidence.toFixed(2) + (confidence < given ? ', limited because the evidence is not comparable' : '')], ['Limit', `${number(c.eligible_debit)} debited, at most ${number(cap)} for this claim now`], ['Result', text]]));
  };
  preview();
  return el;
}
