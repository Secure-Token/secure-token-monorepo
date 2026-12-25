// @ts-check
import { app, get } from './api.js';
import { h, live, panel, heading, table, note, facts, tag, code, clock, when, number, button } from './ui.js';

const up = (ok, good, bad) => (ok ? tag('active', good || 'Answering') : tag('failed', bad || 'Not answering'));
const off = text => tag('', text || 'Not configured');
const RUNNER = { manual: 'No runner. Tests are not run automatically, and evidence is uploaded by people.', git_metadata: 'Git metadata only. The worker records what changed between commits. It does not run tests or builds.', external: 'External runner. An isolated service runs approved checks.' };

export default () => {
  const view = live(async () => {
    const s = await get('/api/services');
    const m = s.memory, j = s.jobs, w = j?.worker;
    const alive = w && w.age_seconds < 60;
    const rows = [
      ['Gateway API', 'api', tag('active', 'Answering'), `Version ${app.me.deployment.version}`, 'Everything'],
      ['PostgreSQL', 'postgres', up(s.database.reachable), s.database.reachable ? `${s.database.latency_ms} ms, schema version ${j?.migration}` : '', 'Sign-in, limits, ledger, memory text. Nothing works without it.'],
      ['Redis', 'redis', up(s.redis.reachable), s.redis.reachable ? `${s.redis.latency_ms} ms` : '', 'Rate limits. Model requests are refused without it.'],
      ['Worker', 'worker', w ? up(alive, 'Running', 'Silent') : off('Never seen'), w ? (alive ? `Reported ${w.age_seconds} seconds ago` : `Last reported ${when(w.seen_at)}`) : 'No report since the upgrade', 'Claims and snapshots stay queued. Model requests still work.'],
      ...(m ? [...(m.timed_out ? [['Memory services', 'qdrant', tag('failed', 'Timed out'), '', 'Project memory and publishing']] : [
        ...m.collections.map(c => [`Qdrant: ${c.name}`, 'qdrant', up(c.reachable), c.reachable ? `${c.dimensions ?? 'Unknown'} dimensions${c.matches === false ? `, but the model needs ${m.embedding.expected_dimensions}` : ''}` : '', 'Memory search. Model requests still work.']),
        ['Embedding model', 'Ollama on the host', up(m.embedding.reachable), m.embedding.reachable ? `${m.embedding.model}, ${m.embedding.dimensions} dimensions, ${m.embedding.latency_ms} ms` : m.embedding.model, 'Memory search and indexing'],
      ])] : [['Project memory', 'qdrant', off(), '', 'Project memory']]),
      ['Archive', 'S3-compatible store', s.archive ? tag('active', 'Configured') : off(), '', 'Audit export and artifact upload'],
      ['Browser OAuth', 'Identity provider', s.oauth ? tag('active', 'Configured') : off(), '', 'Nothing. People sign in with their key.'],
    ];
    const mismatch = m?.collections?.some(c => c.matches === false);
    return [
      mismatch ? note('bad', 'A Qdrant collection has a different vector size from the embedding model, so its searches fail. Set the model back, or rebuild the memory with the new one. Do not delete the volume before you have a backup.') : null,
      panel('Now', table([{ label: 'Service', cell: r => r[0] }, { label: 'Runs as', cell: r => h('span', { class: 'mono' }, r[1]) }, { label: 'State', cell: r => r[2] }, { label: 'Measured', cell: r => r[3] }, { label: 'What stops if it fails', cell: r => r[4] }], rows, { caption: 'Service health' }), { stamp: `Checked ${clock(s.checked_at)}`, actions: button('Check again', () => view.refresh()) }),
      h('div', { class: 'cols' },
        panel('Background work', j ? [facts([['Claims waiting', number(j.claims_waiting)], ['Snapshots waiting', number(j.snapshots_waiting)], ['Snapshots failed', number(j.snapshots_failed)], ['Notes waiting to publish', number(j.publications_waiting)], ['Oldest waiting', j.oldest_waiting ? when(j.oldest_waiting) : 'Nothing is waiting']]), !alive && (j.claims_waiting || j.snapshots_waiting) ? note('warn', 'Work is waiting and the worker is silent. Start the worker container.') : null] : note('bad', 'The database did not answer, so queues are unknown.')),
        panel('Test runner', [h('p', null, RUNNER[w?.runner_mode] || 'Unknown until the worker reports.'), h('p', { class: 'muted small' }, s.snapshot_jobs_enabled ? 'Members can queue snapshot jobs.' : 'Snapshot jobs are turned off on the API.')]))].filter(Boolean);
  });
  return [heading('Services', 'What runs, what it stores and how to look after it.'), view,
    panel('How the parts connect', [h('pre', { tabindex: '0', 'aria-label': 'Topology' }, `Browser or IDE on this laptop      Other devices on the tailnet
          |                                  |
          |                         Tailscale Serve (HTTPS)
          +---------------+------------------+
                          |
                127.0.0.1:8080  api  ---------->  Ollama on the host, port 11434
                  |      |      |                 (models and embeddings)
             postgres  redis  qdrant
                  |      |
                  worker  ---->  test runner, only if configured`), h('p', { class: 'muted small' }, 'This is the layout in docker-compose.yml. PostgreSQL, Redis and Qdrant publish no ports. The live state is in the table above.')]),
    panel('Stored data', table([{ label: 'Volume', cell: r => h('span', { class: 'mono' }, r[0]) }, { label: 'Holds', cell: r => r[1] }, { label: 'If it is lost', cell: r => r[2] }], [
      ['pg', 'People, hashed keys, ledger, usage, contracts, tasks, notes, memory text, claims, evidence and audit log', 'Everything is lost. Back this up.'], ['qdrant', 'Vectors for project memory', 'Searches return nothing until each record is indexed again from its text.'], ['None, for redis', 'Rate-limit counters and queue signals', 'Counters start again. Nothing else changes.'], ['Ollama’s own folder', 'Model files on the host', 'Pull the models again.'],
    ], { caption: 'Volumes' })),
    panel('Commands for the pilot laptop', [h('p', null, 'Run these in PowerShell from the secure-token-rust folder. They use the pilot’s project name and environment file. The dashboard only shows them. It cannot control Docker.'),
      h('h3', null, 'Start and check'), code("docker compose --env-file ..\\.env.smoke -p secure-token-smoke --profile memory up -d --no-build\ndocker compose --env-file ..\\.env.smoke -p secure-token-smoke --profile memory ps\n(Invoke-WebRequest http://127.0.0.1:8080/health/ready -UseBasicParsing).StatusCode"),
      h('h3', null, 'Back up the database'), code("$stamp = Get-Date -Format yyyyMMdd-HHmmss\nNew-Item -ItemType Directory -Force \"$HOME\\secure-token-backups\" | Out-Null\ndocker compose --env-file ..\\.env.smoke -p secure-token-smoke exec -T postgres sh -c 'pg_dump -U $POSTGRES_USER -d $POSTGRES_DB -Fc -f /tmp/st.dump'\ndocker compose --env-file ..\\.env.smoke -p secure-token-smoke cp postgres:/tmp/st.dump \"$HOME\\secure-token-backups\\$stamp.dump\"\ndocker compose --env-file ..\\.env.smoke -p secure-token-smoke exec -T postgres rm /tmp/st.dump"),
      h('h3', null, 'Read recent logs'), code('docker compose --env-file ..\\.env.smoke -p secure-token-smoke logs --tail 100 api worker'),
      note('warn', 'Never add -v to docker compose down. It deletes the volumes above. Restore and rollback steps are in docs/dashboard/operations.md.')])];
};
