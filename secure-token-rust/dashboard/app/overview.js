// @ts-check
import { app, get, query, isAdmin, isReviewer } from './api.js';
import { h, live, panel, heading, figures, number, clock, dayChart, days, empty, tag, table, note, zone } from './ui.js';

export default () => {
  const wide = isAdmin() || app.me.leads.length;
  return [
    heading(app.me.user.name ? `Hello, ${app.me.user.name}` : 'Overview', app.me.organization.name),
    live(async () => {
      const limits = await get('/api/limits' + query({ project: app.project }));
      const mine = limits.checks.find(c => c.id === 'user_daily');
      return panel('Your allowance today', [
        figures([
          ['Available', number(limits.available), 'tokens'], ['Held by running requests', number(limits.pending), 'tokens'],
          ['Used today', number(mine.used), `of ${number(mine.limit)}`]]),
        limits.available <= 0 ? note('warn', 'Your wallet has nothing available, so model requests will be refused with status 402. An administrator can add simulated tokens.') : null,
        h('p', { class: 'muted small' }, `The daily window resets at ${clock(limits.resets_at)} (${zone}), which is midnight UTC. `, h('a', { href: '#/usage/limits' }, 'See every limit')),
      ], { stamp: `Checked ${clock(limits.generated_at)}` });
    }),
    h('div', { class: 'cols' },
      live(async () => {
        const report = await get('/api/reports/usage' + query({ scope: wide ? 'permitted' : 'mine', project: app.project }));
        const by = Object.fromEntries(report.rows.map(r => [r.key, r.input_tokens + r.output_tokens]));
        return panel('Tokens, last 14 days', [
          report.total.requests ? dayChart(days(report.from, report.to).map(key => ({ key, value: by[key] || 0 })), 'tokens') : empty('No requests in the last 14 days.', h('a', { href: '#/keys/setup' }, 'Connect your IDE')),
          report.total.requests ? h('p', { class: 'muted small' }, `${number(report.total.requests)} requests by ${{ own: 'you', led_teams: 'you and the teams you lead', organization: 'everyone in the organization' }[report.access]}${app.project ? ' in this project' : ''}. Days are UTC. `, h('a', { href: '#/usage' }, 'Open the report')) : null,
        ], { stamp: `Updated ${clock(report.generated_at)}` });
      }),
      live(async () => {
        const [tasks, claims] = await Promise.all([get('/api/tasks' + query({ project: app.project })), get('/api/claims')]);
        const waiting = [
          ...tasks.filter(t => (t.mine ? ['ready', 'review', 'revision', 'blocked'] : ['verify']).includes(t.state)).map(t => [`#/tasks/${t.id}`, t.requirements, t.mine ? t.state : 'verify', t.mine ? { ready: 'Ready to run', review: 'Your decision', revision: 'Needs a revision', blocked: 'Blocked' }[t.state] : 'Needs your verification']),
          ...claims.filter(c => isReviewer() && ['review', 'appealed', 'settlement_blocked'].includes(c.state)).map(c => [`#/claims/${c.id}`, `Claim ${c.id.slice(0, 8)}`, c.state, undefined]),
        ];
        return panel('Waiting for you', waiting.length
          ? h('ul', { class: 'links' }, waiting.slice(0, 8).map(([href, text, state, label]) => h('li', null, h('a', { href }, text), tag(state, label))))
          : empty('Nothing needs your decision.'));
      })),
    panel('Your projects', app.me.projects.some(p => p.access)
      ? table([
        { label: 'Project', cell: p => h('a', { href: '#/projects/' + p.id }, p.name) }, { label: 'Team', cell: p => p.team },
        { label: 'Current commit', cell: p => h('span', { class: 'id' }, p.current_commit.slice(0, 12)) }, { label: 'People', num: true, cell: p => p.members },
      ], app.me.projects.filter(p => p.access), { caption: 'Projects you can open' })
      : empty(isAdmin() ? 'No projects yet. A project links usage and memory to one repository.' : 'You are not a member of a project yet. Ask an administrator to add you.', isAdmin() ? h('a', { class: 'button', href: '#/projects' }, 'Create a project') : null)),
  ];
};
