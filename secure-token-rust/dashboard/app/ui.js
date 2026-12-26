// @ts-check
// Small DOM helpers. All text goes in as text nodes, so stored content can never become markup.
import { ApiError } from './api.js';

/**
 * @param {string} tag @param {Record<string, any>|null} [props] @param {...any} children
 * @returns {any}
 */
export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith('on')) el.addEventListener(name.slice(2), value);
    else if (name === 'class') el.className = value;
    else if (name === 'value') /** @type {any} */ (el).value = value;
    else el.setAttribute(name, value === true ? '' : String(value));
  }
  el.append(...nodes(children));
  return el;
}

/** @param {any[]} children @returns {(Node|string)[]} */
const nodes = children => children.flat(9).filter(c => c !== null && c !== undefined && c !== false).map(c => (c instanceof Node ? c : String(c)));

export const number = value => (value === null || value === undefined ? 'Not recorded' : Number(value).toLocaleString());
export const when = value => (value ? new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'Not recorded');
export const clock = value => new Date(value).toLocaleTimeString();
export const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
const ROLE = { org_admin: 'Administrator', developer: 'Developer', reviewer: 'Reviewer' };
export const role = value => ROLE[value] || value;
export const words = value => String(value).replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());

/** @param {string} text */
export function toast(text) {
  const el = h('div', { class: 'toast' }, text);
  document.getElementById('toasts')?.append(el);
  setTimeout(() => el.remove(), 5000);
}

/** @param {string} text @param {string} [what] */
export async function copy(text, what = 'Copied') {
  try {
    await navigator.clipboard.writeText(text);
    toast(what);
  } catch {
    toast('This browser blocked copying. Select the text and copy it by hand.');
  }
}

/** A short ID with its full value on the clipboard. @param {string|null|undefined} value @param {string} [name] */
export const id = (value, name = 'ID') => (value
  ? h('button', { class: 'link id', type: 'button', title: value, 'aria-label': `Copy ${name} ${value}`, onclick: () => copy(value, `${name} copied`) }, value.slice(0, 8))
  : h('span', { class: 'muted' }, 'None'));

const TONE = {
  good: ['completed', 'approved', 'recorded', 'ready', 'verified', 'accepted', 'settled', 'published', 'active', 'reused', 'complete'],
  warn: ['pending', 'draft', 'queued', 'indexing', 'staging', 'proposed', 'changes_requested', 'degraded', 'review', 'verify', 'submitted', 'appealed', 'revision', 'running', 'publishing', 'settlement_blocked', 'incomplete'],
  bad: ['failed', 'rejected', 'blocked', 'expired', 'stale'],
};
/** @param {string} state @param {string} [text] */
export const tag = (state, text) => h('span', { class: 'tag ' + (Object.keys(TONE).find(t => TONE[t].includes(state)) || '') }, text || words(state));

/** @param {'good'|'warn'|'bad'|''} tone @param {...any} body */
export const note = (tone, ...body) => h('div', { class: 'note ' + tone, role: tone === 'bad' ? 'alert' : null }, ...body);

/** @param {string} title @param {any} body @param {{stamp?: any, actions?: any}} [extra] */
export const panel = (title, body, extra = {}) => h('section', { class: 'panel' },
  h('header', null, h('h2', null, title), extra.stamp ? h('span', { class: 'stamp' }, extra.stamp) : null, extra.actions ? h('div', { class: 'actions' }, extra.actions) : null), body);

/** @param {string} title @param {any} [lead] @param {any} [actions] */
export const heading = (title, lead, actions) => h('div', { class: 'head' }, h('div', null, h('h1', null, title), lead ? h('p', { class: 'muted' }, lead) : null), actions ? h('div', { class: 'actions' }, actions) : null);

/** @param {string} text @param {any} [action] */
export const empty = (text, action) => h('div', { class: 'empty' }, h('p', null, text), action);

/** @param {[string, any][]} rows */
export const facts = rows => h('dl', { class: 'facts' }, rows.filter(r => r[1] !== undefined).map(([k, v]) => [h('dt', null, k), h('dd', null, v)]));

/** @param {[string, any, string?][]} rows */
export const figures = rows => h('dl', { class: 'figures' }, rows.map(([k, v, unit]) => h('div', null, h('dt', null, k), h('dd', null, v, unit ? h('small', null, ' ' + unit) : null))));

/**
 * @param {{label: string, cell: (row: any) => any, num?: boolean}[]} columns @param {any[]} rows
 * @param {{caption: string, foot?: any[]}} options
 */
export const table = (columns, rows, options) => h('div', { class: 'scroll', tabindex: '0', role: 'region', 'aria-label': options.caption },
  h('table', null,
    h('thead', null, h('tr', null, columns.map(c => h('th', { scope: 'col', class: c.num ? 'num' : null }, c.label)))),
    h('tbody', null, rows.map(row => h('tr', null, columns.map(c => h('td', { class: c.num ? 'num' : null }, c.cell(row)))))),
    options.foot ? h('tfoot', null, h('tr', null, options.foot.map((v, i) => h('td', { class: columns[i].num ? 'num' : null }, v)))) : null));

/** @param {{check: string, ok: boolean|null, detail?: any}[]} items */
export const checks = items => h('ul', { class: 'checks' }, items.map(item => {
  const tone = item.ok === null ? 'warn' : item.ok ? 'good' : 'bad';
  const mark = { good: ['✓', 'Yes'], warn: ['?', 'Not recorded'], bad: ['✕', 'No'] }[tone];
  return h('li', { class: tone }, h('span', { class: 'mark', role: 'img', 'aria-label': mark[1] }, mark[0]), h('div', null, item.check, item.detail ? h('div', { class: 'muted small' }, item.detail) : null));
}));

/**
 * Fill a container from the server, with loading, error and retry states.
 * @param {() => Promise<any>} build @returns {any}
 */
export function live(build) {
  const box = h('div', { class: 'form' });
  const run = async () => {
    if (!box.childNodes.length) box.append(h('p', { class: 'muted' }, 'Loading'));
    box.setAttribute('aria-busy', 'true');
    try {
      box.replaceChildren(...nodes([await build()]));
    } catch (error) {
      box.replaceChildren(note('bad', message(error), ' ', h('button', { class: 'link', type: 'button', onclick: run }, 'Try again')));
    }
    box.removeAttribute('aria-busy');
  };
  box.refresh = run;
  run();
  return box;
}

/** @param {any} error */
export function message(error) {
  if (error instanceof ApiError) return error.message;
  console.error(error);
  return error instanceof Error ? error.message : String(error);
}

/** A button that runs an async step once at a time and reports failure. @param {string} text @param {() => any} act @param {string} [kind] */
export function button(text, act, kind) {
  const el = h('button', { type: 'button', class: kind }, text);
  el.addEventListener('click', async () => {
    el.disabled = true;
    try { await act(); } catch (error) { toast(message(error)); }
    el.disabled = false;
  });
  return el;
}

let serial = 0;
/**
 * @typedef {{name: string, label: string, type?: string, value?: any, hint?: any, required?: boolean, options?: [string, string][], min?: number, max?: number, step?: string, limit?: number, check?: (value: string) => string|null, onchange?: (event: Event) => void}} Field
 * @param {Field} f
 */
export function field(f) {
  const key = 'f' + ++serial;
  const about = f.hint ? key + '-hint' : null;
  const props = { id: key, name: f.name, required: f.required, 'aria-describedby': about, onchange: f.onchange, maxlength: f.limit };
  if (f.type === 'checkbox') {
    return h('label', { class: 'check' }, h('input', { ...props, type: 'checkbox', checked: f.value }), h('span', null, f.label, f.hint ? h('span', { class: 'muted small', id: about }, ' ', f.hint) : null));
  }
  let control;
  if (f.type === 'select') {
    control = h('select', props, (f.options || []).map(([v, t]) => h('option', { value: v }, t)));
    if (f.value !== undefined && f.value !== null) control.value = f.value;
  } else if (f.type === 'textarea') control = h('textarea', { ...props, value: f.value ?? '' });
  else control = h('input', { ...props, type: f.type || 'text', value: f.value ?? '', min: f.min, max: f.max, step: f.step, autocomplete: 'off', spellcheck: 'false' });
  return h('div', { class: 'field' }, h('label', { for: key }, f.label), control, f.hint ? h('span', { class: 'hint', id: about }, f.hint) : null, h('span', { class: 'error', id: key + '-error', hidden: true }));
}

/**
 * A form with per-field messages. `send` receives trimmed values.
 * @param {(Field|Field[]|Node)[]} fields @param {string} submit @param {(values: any) => any} send @param {{cancel?: () => void, danger?: boolean}} [extra]
 */
export function form(fields, submit, send, extra = {}) {
  const flat = /** @type {Field[]} */ (fields.flat().filter(f => !(f instanceof Node)));
  const problem = h('div', { hidden: true });
  const go = h('button', { class: extra.danger ? 'danger' : 'main' }, submit);
  const el = h('form', { novalidate: true, onsubmit: async event => {
    event.preventDefault();
    problem.hidden = true;
    const values = {};
    let first = null;
    for (const f of flat) {
      const input = el.elements.namedItem(f.name);
      if (f.type === 'checkbox') { values[f.name] = input.checked; continue; }
      const text = input.value.trim();
      values[f.name] = f.type === 'number' ? (text === '' ? null : Number(text)) : text;
      let wrong = null;
      if (f.required && !text) wrong = `${f.label} is required.`;
      else if (f.type === 'number' && text && (!Number.isFinite(Number(text)) || (f.min !== undefined && Number(text) < f.min) || (f.max !== undefined && Number(text) > f.max)))
        wrong = f.max !== undefined ? `Enter a number from ${f.min ?? 0} to ${f.max}.` : `Enter a number of at least ${f.min ?? 0}.`;
      else if (f.check && text) wrong = f.check(text);
      const error = document.getElementById(input.id + '-error');
      if (error) { error.textContent = wrong || ''; error.hidden = !wrong; }
      input.toggleAttribute('aria-invalid', false);
      if (wrong) { input.setAttribute('aria-invalid', 'true'); first ||= input; }
    }
    if (first) return first.focus();
    go.disabled = true;
    try { await send(values); } catch (error) { problem.replaceChildren(note('bad', message(error))); problem.hidden = false; }
    go.disabled = false;
  } }, fields.map(f => (Array.isArray(f) ? h('div', { class: 'row' }, f.map(field)) : f instanceof Node ? f : field(f))), problem,
  h('div', { class: 'actions' }, go, extra.cancel ? h('button', { type: 'button', onclick: extra.cancel }, 'Cancel') : null));
  return el;
}

/** @param {string} title @param {(close: () => void) => any} build */
export function dialog(title, build) {
  const el = h('dialog', { 'aria-label': title });
  const close = () => { el.close(); el.remove(); };
  el.addEventListener('close', () => el.remove());
  el.append(h('div', { class: 'body' }, h('div', { class: 'head' }, h('h2', null, title), h('button', { type: 'button', class: 'link', onclick: close }, 'Close')), build(close)));
  document.body.append(el);
  el.showModal();
  return close;
}

/** @param {string} title @param {any} text @param {string} act @param {() => any} run */
export const confirm = (title, text, act, run) => dialog(title, close => [typeof text === 'string' ? h('p', null, text) : text, form([], act, async () => { await run(); close(); }, { cancel: close, danger: true })]);

/** @param {string} text @param {string} [name] */
export const code = (text, name = 'Copied') => h('div', { class: 'copyable' }, h('pre', { tabindex: '0' }, text), h('button', { type: 'button', onclick: () => copy(text, name) }, 'Copy'));

/** @param {[string, string][]} items @param {string} current */
export const tabs = (items, current) => h('nav', { class: 'tabs', 'aria-label': 'Sections' }, items.map(([href, text]) => h('a', { href, 'aria-current': href === current ? 'page' : null }, text)));

const SVG = 'http://www.w3.org/2000/svg';
const s = (tag, props, text) => {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(props)) el.setAttribute(k, String(v));
  if (text !== undefined) el.textContent = text;
  return el;
};
const short = v => Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(v);

/** One bar per day, including days with no requests. Drawn at its real width so labels keep their size. @param {{key: string, value: number}[]} rows @param {string} unit */
export function dayChart(rows, unit) {
  const tip = h('div', { class: 'tip', hidden: true });
  const box = h('div', { class: 'chart' }, tip);
  let drawn = 0;
  new ResizeObserver(([entry]) => {
    const width = Math.round(entry.contentRect.width);
    if (!width || width === drawn) return;
    drawn = width;
    box.replaceChildren(bars(rows, unit, width, tip), tip);
  }).observe(box);
  return box;
}

/** @param {{key: string, value: number}[]} rows @param {string} unit @param {number} W @param {HTMLElement} tip */
function bars(rows, unit, W, tip) {
  const H = 190, left = 46, bottom = 24, top = 10;
  const peak = Math.max(...rows.map(r => r.value), 0);
  const step = 10 ** Math.floor(Math.log10(Math.max(peak, 1)));
  const max = Math.max(4, Math.ceil(peak / step) * step);
  const slot = (W - left) / rows.length, width = Math.min(24, Math.max(1, slot - 2));
  const y = v => top + (H - top - bottom) * (1 - v / max);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'group', 'aria-label': `${unit} by day` });
  for (const v of [0, max / 2, max]) {
    svg.append(s('line', { x1: left, x2: W, y1: y(v), y2: y(v) }), s('text', { x: left - 8, y: y(v) + 4, 'text-anchor': 'end' }, short(v)));
  }
  const every = Math.ceil(rows.length / Math.max(1, Math.floor((W - left) / 56)));
  rows.forEach((row, i) => {
    const x = left + slot * i + slot / 2, tall = y(0) - y(row.value), r = Math.min(4, width / 2, tall);
    const hit = s('rect', { class: 'hit', x: left + slot * i, y: top, width: slot, height: H - top - bottom, tabindex: 0, role: 'img', 'aria-label': `${row.key}: ${row.value.toLocaleString()} ${unit}` });
    const show = () => {
      tip.textContent = `${row.key}  ${row.value.toLocaleString()} ${unit}`;
      tip.hidden = false;
      tip.style.left = Math.min(88, Math.max(12, (x / W) * 100)) + '%';
      tip.style.top = ((y(row.value) - 6) / H) * 100 + '%';
    };
    for (const e of ['pointerenter', 'focus']) hit.addEventListener(e, show);
    for (const e of ['pointerleave', 'blur']) hit.addEventListener(e, () => { tip.hidden = true; });
    svg.append(hit);
    if (tall > 0) svg.append(s('path', { class: 'bar', d: `M${x - width / 2},${y(0)}v${-(tall - r)}q0,${-r} ${r},${-r}h${width - 2 * r}q${r},0 ${r},${r}v${tall - r}z` }));
    if (i % every === 0) svg.append(s('text', { x, y: H - 6, 'text-anchor': 'middle' }, row.key.slice(5)));
  });
  return svg;
}

/** Every date in a range, so gaps read as zero and not as missing days. @param {string} from @param {string} to */
export function days(from, to) {
  const out = [];
  for (let d = new Date(from + 'T00:00Z'); d <= new Date(to + 'T00:00Z'); d.setUTCDate(d.getUTCDate() + 1)) out.push(d.toISOString().slice(0, 10));
  return out;
}
