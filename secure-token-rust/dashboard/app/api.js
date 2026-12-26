// @ts-check
// HTTP client. The session lives in an HttpOnly cookie. Keys and tokens are held in memory only.

/** What the signed-in person can see. `secret` is a key shown once in this tab and never stored. */
export const app = {
  /** @type {any} */ me: null,
  /** @type {string|null} */ team: null,
  /** @type {string|null} */ project: null,
  /** @type {{id:string,key:string}|null} */ secret: null,
  /** @type {() => void} */ signedOut: () => {},
  /** Reload the profile and draw the page again. @type {() => Promise<void>} */ render: async () => {},
};

export class ApiError extends Error {
  /** @param {number} status @param {string} message */
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

/** Plain explanations that match the gateway's own status codes. */
const MEANING = {
  401: 'The key or session is not valid. It may have been revoked or expired.',
  402: 'The wallet or task allowance does not cover this reservation.',
  403: 'Your role does not allow this.',
  404: 'Not found, or not shared with you.',
  409: 'The record changed or is in a state that does not allow this. Reload and check it.',
  413: 'That is too large to send.',
  422: 'The server could not read one of the fields.',
  429: 'A rate or daily limit was reached. Limits and wallet shows which one.',
  502: 'The model or embedding service did not complete the request.',
  503: 'A service this needs is unavailable or not configured.',
};

/** @param {number} status @param {string} [detail] */
export function explain(status, detail) {
  const base = MEANING[status] || `The server answered with status ${status}.`;
  if (!detail) return base;
  const text = detail.replace(/^invalid input: /, '');
  const generic = ['insufficient permission', 'record or route not found', 'invalid or revoked credential', 'service unavailable',
    'invalid state or conflicting idempotency key', 'rate or daily budget exceeded', 'no upstream completed this request', 'wallet has insufficient tokens'];
  return generic.includes(text) ? base : text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? '' : '.');
}

/** @param {Response} response */
export async function failure(response) {
  const raw = await response.text().catch(() => '');
  let detail = '';
  try { detail = JSON.parse(raw)?.error?.message || ''; } catch { /* A proxy may answer with HTML. */ }
  return new ApiError(response.status, explain(response.status, detail));
}

/**
 * @param {string} method @param {string} path @param {any} [body]
 * @returns {Promise<any>}
 */
export async function api(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method, cache: 'no-store', credentials: 'same-origin',
      headers: {
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        ...(app.me?.csrf ? { 'X-CSRF-Token': app.me.csrf } : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, 'The gateway did not answer. Check that the laptop is awake and that this device can reach it.');
  }
  if (!response.ok) {
    const error = await failure(response);
    if (response.status === 401 && app.me) app.signedOut();
    throw error;
  }
  const raw = await response.text();
  return raw ? JSON.parse(raw) : null;
}

export const get = path => api('GET', path);
export const post = (path, body = {}) => api('POST', path, body);
export const put = (path, body = {}) => api('PUT', path, body);
export const del = path => api('DELETE', path);

/** @param {Record<string, any>} values */
export const query = values => {
  const entries = Object.entries(values).filter(([, v]) => v !== null && v !== undefined && v !== '');
  return entries.length ? '?' + new URLSearchParams(entries.map(([k, v]) => [k, String(v)])) : '';
};

export async function loadMe() {
  app.me = await get('/api/session');
  const open = app.me.projects.filter(p => p.access);
  const saved = JSON.parse(sessionStorage.getItem('st-scope') || '{}');
  const project = open.find(p => p.id === (app.project || saved.project)) || (open.length === 1 ? open[0] : null);
  app.project = project?.id || null;
  // The chosen team decides whose memory is used. Someone in several teams picks one of them.
  const mine = (project?.teams || []).filter(t => t.mine), wanted = app.team || saved.team;
  app.team = project ? (mine.find(t => t.id === wanted) || mine[0] || project.teams[0])?.id || project.team_id : wanted || null;
}

/** @param {string|null} team @param {string|null} project */
export function setScope(team, project) {
  app.team = team;
  app.project = project;
  sessionStorage.setItem('st-scope', JSON.stringify({ team, project }));
}

export const isAdmin = () => app.me?.user.role === 'org_admin';
export const isReviewer = () => app.me?.user.role === 'reviewer';
/** The chosen team, when the signed-in person is in it. */
export const myTeam = () => project()?.teams.find(t => t.mine && t.id === app.team) || null;
export const project = () => app.me?.projects.find(p => p.id === app.project) || null;

/**
 * Check a base URL the way an IDE will use it, and say which part is wrong.
 * @param {string} input @returns {{ok: true, base: string} | {ok: false, problem: string}}
 */
export function checkBase(input) {
  const bad = problem => /** @type {const} */ ({ ok: false, problem });
  if (!input.trim()) return bad('Enter the base URL.');
  if (/^["'`“”‘’]|["'`“”‘’]$/.test(input.trim())) return bad('Remove the quotation marks around the URL.');
  if (/\s/.test(input.trim())) return bad('The URL contains a space.');
  let url;
  try { url = new URL(input.trim()); } catch { return bad('This is not a complete URL. It should start with http:// or https://.'); }
  if (!['http:', 'https:'].includes(url.protocol)) return bad('The URL must start with http:// or https://.');
  if (url.username || url.password) return bad('Remove the user name or password from the URL. The key goes in its own field.');
  if (url.search || url.hash) return bad('Remove everything after the ? or # in the URL.');
  const path = url.pathname.replace(/\/+$/, '');
  if (/\/v1\/(api\/public\/)?v1$/.test(path)) return bad('The URL contains /v1 twice.');
  if (/\/(chat\/completions|completions|messages|models)$/.test(path)) return bad('Stop at /v1. The IDE adds the rest of the path itself.');
  if (path === '') return bad('This is the dashboard address. Add /v1 for the IDE base URL.');
  if (path !== '/v1' && path !== '/api/public/v1') return bad('The path must be /v1 or /api/public/v1.');
  const local = ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname);
  if (url.protocol === 'http:' && !local) return bad('Use https:// for an address other than this computer.');
  if (url.port === '11434') return bad('Port 11434 is Ollama itself. Use the gateway address so usage and access rules apply.');
  return { ok: true, base: url.origin + path };
}
