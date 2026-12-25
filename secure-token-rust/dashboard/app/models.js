// @ts-check
import { get, post, put, isAdmin } from './api.js';
import { h, live, panel, heading, table, form, dialog, button, empty, note, facts, number, tag, when, clock } from './ui.js';

const known = v => (v === null || v === undefined ? 'Not reported' : number(v) + ' tokens');

export default () => {
  const view = live(async () => {
    const rows = await get('/api/models');
    const probe = async m => {
      const r = await post(`/api/models/${m.server_id}/${encodeURIComponent(m.alias)}/probe`);
      dialog(`${m.alias} right now`, () => [r.reachable ? note('good', `The server answered in ${r.latency_ms} ms.`) : note('bad', 'The server did not answer within 6 seconds. Check that Ollama is running and reachable from the API container.'),
        facts([['Model ID', r.upstream_model], ['Listed by the server', r.listed === null ? 'Unknown' : r.listed ? 'Yes' : 'No. Pull the model or correct its ID.'],
          ['Loaded in memory', r.warm === null ? 'Not reported' : r.warm ? 'Yes' : 'No. The first request will be slow.'], ['Context in use', known(r.context.loaded)],
          ['Context configured', known(r.context.configured)], ['Context the model was trained for', known(r.context.trained_maximum)], ['Largest output the gateway allows', known(r.gateway_output_limit)]]),
        h('p', { class: 'muted small' }, `Checked ${clock(r.checked_at)}. The context in use is the real limit. The trained figure is only what the model could support with a different setup and more memory.`)]);
    };
    const edit = m => dialog(`Edit ${m.alias}`, close => form([
      { name: 'enabled', label: 'Available to members', type: 'checkbox', value: m.enabled },
      [{ name: 'priority', label: 'Priority', type: 'number', value: m.priority, required: true, min: -1000, hint: 'Lower is tried first.' }, { name: 'quality', label: 'Quality, 0 to 1', type: 'number', min: 0, max: 1, step: '0.01', value: m.quality, required: true, hint: 'Your own rating. Automatic routing prefers 0.75 and above.' }],
      { name: 'cost_per_million', label: 'Rate in micro-units per token', type: 'number', min: 0, value: m.cost_per_million, required: true, hint: 'Used for routing and task cost caps. Keep 0 for a local model. It is not a provider price.' },
      { name: 'task_tags', label: 'Task tags', value: m.task_tags.join(', '), hint: 'Separated by commas. Automatic routing knows code, test, refactor and explain.' },
    ], 'Save model', async v => { await put(`/api/admin/models/${m.server_id}/${encodeURIComponent(m.alias)}`, { ...v, task_tags: v.task_tags.split(',').map(t => t.trim()).filter(Boolean) }); close(); view.refresh(); }, { cancel: close }));
    const add = () => dialog('Register a model', close => [note('', 'The server’s origin must already be in ST_MODEL_ORIGINS on the API. The gateway refuses any other address.'), form([
      [{ name: 'alias', label: 'Alias', required: true, hint: 'The model ID people enter in their IDE.' }, { name: 'upstream_model', label: 'Exact model ID on the server', required: true, hint: 'As printed by ollama list.' }],
      [{ name: 'name', label: 'Server name', required: true }, { name: 'base_url', label: 'Server URL', required: true, hint: 'From Docker, Ollama on Windows is http://host.docker.internal:11434/v1', check: x => (/\/v1\/?$/.test(x) ? null : 'The URL must end in /v1.') }],
      { name: 'secret_name', label: 'Secret name', hint: 'Only if the server needs a key. The name of a MODEL_KEY_ variable, never the key itself.', check: x => (/^MODEL_KEY_[A-Z0-9_]+$/.test(x) ? null : 'Enter a variable name that starts with MODEL_KEY_.') },
      [{ name: 'quality', label: 'Quality, 0 to 1', type: 'number', min: 0, max: 1, step: '0.01', value: 0.75, required: true }, { name: 'priority', label: 'Priority', type: 'number', value: 10, min: -1000, required: true }],
    ], 'Register model', async v => { await post('/api/admin/models', { ...v, secret_name: v.secret_name || null }); close(); view.refresh(); }, { cancel: close })]);
    return panel('Registered models', rows.length ? table([
      { label: 'Alias', cell: m => m.alias }, { label: 'Model on the server', cell: m => h('span', { class: 'mono' }, m.upstream_model) }, { label: 'Server', cell: m => [m.server, m.base_url ? h('div', { class: 'muted small mono' }, m.base_url) : null] },
      { label: 'State', cell: m => (m.enabled ? tag('active', 'Available') : tag('', 'Off')) }, { label: 'Priority', num: true, cell: m => m.priority }, { label: 'Quality', num: true, cell: m => m.quality }, { label: 'Rate', num: true, cell: m => (m.cost_per_million ? m.cost_per_million.toLocaleString() : 'None') },
      { label: 'Last attempt', cell: m => (m.last_attempt ? [{ selected: 'Answered', retryable: 'Busy or failing', rejected: 'Refused', unreachable: 'Unreachable' }[m.last_attempt.status] || m.last_attempt.status, h('div', { class: 'muted small' }, when(m.last_attempt.at))] : 'Never used') },
      { label: 'Actions', cell: m => h('div', { class: 'actions' }, m.enabled ? button('Check now', () => probe(m), 'link') : null, isAdmin() ? button('Edit', () => edit(m), 'link') : null) },
    ], rows, { caption: 'Models' }) : empty(isAdmin() ? 'No model is registered. Register the one Ollama serves.' : 'No model is available yet.'), { actions: isAdmin() ? button('Register a model', add, 'main') : null });
  });
  return [heading('Models', 'Aliases people use in an IDE, and the servers behind them.'), view,
    panel('How the gateway chooses', h('p', null, 'A named alias uses that model, and falls back to another server with the same alias if one is busy. The alias “auto” picks by task tag, then quality, then rate, then priority, and stays with one model during a session unless a switch saves enough. Rates are configured units. They are not provider prices and nothing is billed.'))];
};
