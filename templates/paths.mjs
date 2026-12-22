// The one place that resolves every file location (Portable Paths Standard, section 2).
// Copy to paths.mjs in the repository root (adjust REPO_DEPTH when it lives in a folder).
//
// Precedence, highest first: command-line value, environment variable, .env in the repository
// root (the real environment wins), the committed portable_paths.toml ([paths] table of
// KEY = "value" lines), then a neutral default inside the repository.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = import.meta.dirname ?? path.dirname(fileURLToPath(import.meta.url));
// 0 when this file sits in the repository root, 1 for <folder>/paths.mjs, and so on.
export const REPO_DEPTH = 0;
export const REPO_ROOT = path.resolve(HERE, ...Array(REPO_DEPTH).fill('..'));

export class MissingPathError extends Error {}

export function parseEnvText(text) {
  const out = {};
  for (const line of text.split(/\r?\n/)) {
    const s = line.trim();
    if (!s || s.startsWith('#') || !s.includes('=')) continue;
    const i = s.indexOf('=');
    const key = s.slice(0, i).trim().replace(/^export\s+/, '');
    let value = s.slice(i + 1).trim();
    if (value.length >= 2 && value[0] === value.at(-1) && '\'"'.includes(value[0])) value = value.slice(1, -1);
    out[key] = value;
  }
  return out;
}

function readIfFile(name) {
  const p = path.join(REPO_ROOT, name);
  return fs.existsSync(p) ? fs.readFileSync(p, 'utf8') : '';
}

function config() {
  // Flat subset of TOML: KEY = "value" lines under [paths].
  const out = {};
  let inPaths = false;
  for (const line of readIfFile('portable_paths.toml').split(/\r?\n/)) {
    const s = line.trim();
    if (s.startsWith('[')) { inPaths = s === '[paths]'; continue; }
    const m = inPaths && s.match(/^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"(.*)"\s*$/);
    if (m) out[m[1]] = m[2];
  }
  return out;
}

const expand = (p) => (p.startsWith('~') ? path.join(os.homedir(), p.slice(1)) : p);
const anchor = (p) => (path.isAbsolute(expand(p)) ? expand(p) : path.join(REPO_ROOT, p));

export function resolve(name, def = null, cli = null) {
  if (cli) return expand(cli);
  if (process.env[name]) return expand(process.env[name]);
  const dot = parseEnvText(readIfFile('.env'));
  if (dot[name]) return anchor(dot[name]);
  const cfg = config();
  if (cfg[name]) return anchor(cfg[name]);
  return def ? anchor(def) : null;
}

export function require_(name, def = null, cli = null, mustExist = true) {
  const p = resolve(name, def, cli);
  if (p === null || (mustExist && !fs.existsSync(p))) {
    throw new MissingPathError(`${name} is not set or does not exist. Set the environment variable ${name} ` +
      '(see .env.example in the repository root), or pass it on the command line.');
  }
  return p;
}

export const DATA_ROOT = resolve('DATA_ROOT', 'data');
export const OUTPUT_ROOT = resolve('OUTPUT_ROOT', 'outputs');

// Self check without a test framework: returns [] when everything holds, else the failures.
export function selfCheck() {
  const bad = [];
  process.env.PATHS_SELF_CHECK_ROOT = '/from/env';
  if (resolve('PATHS_SELF_CHECK_ROOT', 'data') !== '/from/env') bad.push('env override');
  if (resolve('PATHS_SELF_CHECK_ROOT', 'data', '/from/cli') !== '/from/cli') bad.push('cli override');
  delete process.env.PATHS_SELF_CHECK_ROOT;
  if (resolve('PATHS_SELF_CHECK_ROOT', 'data') !== path.join(REPO_ROOT, 'data')) bad.push('default');
  try { require_('PATHS_SELF_CHECK_MISSING'); bad.push('require did not throw'); }
  catch (e) { if (!e.message.includes('PATHS_SELF_CHECK_MISSING') || !e.message.includes('.env.example')) bad.push('message'); }
  return bad;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const bad = selfCheck();
  console.log(bad.length ? `FAIL: ${bad.join(', ')}` : 'OK');
  process.exit(bad.length ? 1 : 0);
}
