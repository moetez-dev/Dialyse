'use strict';

/*
 * QA E2E complet PFA-Dialyse avec enregistrement vidéo Playwright.
 *
 * Ce script est un harness de test, pas du code applicatif. Il :
 *  - utilise uniquement un compte QA temporaire et l'environnement DEMO-01 ;
 *  - ne modifie aucun seuil et ne contourne aucune authentification ;
 *  - ne journalise jamais les mots de passe, cookies ou tokens ;
 *  - produit des captures, logs réseau assainis et un état de run corrélable.
 */

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const playwrightPath = process.env.PLAYWRIGHT_CORE_PATH
  || path.join(process.env.TEMP || '', 'opencode', 'pw', 'node_modules', 'playwright-core');
const { chromium, request } = require(playwrightPath);

const WEB = process.env.QA_WEB_URL || 'http://localhost:3000';
const API = process.env.QA_API_URL || 'http://localhost:8000';
const OUT = process.env.QA_OUT_DIR || path.join(process.cwd(), 'artifacts', 'e2e-full-test');
const SHOTS = path.join(OUT, 'screenshots');
const LOGS = path.join(OUT, 'logs');
const RAW_VIDEO_DIR = path.join(OUT, 'video-raw');
const RUN_TAG = new Date().toISOString().replace(/[-:.TZ]/g, '').slice(0, 14);
const RUN_VIDEO_DIR = path.join(RAW_VIDEO_DIR, RUN_TAG);

const ADMIN_USER = requiredEnv('QA_ADMIN_USER');
const ADMIN_PASSWORD = requiredEnv('QA_ADMIN_PASSWORD');
const TECH_USER = requiredEnv('QA_TECH_USER');
const TECH_PASSWORD = requiredEnv('QA_TECH_PASSWORD');
const SYNTHETIC_IMAGE = path.join(process.cwd(), 'data', 'evaluation', 'synthetic', 'synth_05.jpg');

for (const dir of [OUT, SHOTS, LOGS, RAW_VIDEO_DIR, RUN_VIDEO_DIR]) {
  fs.mkdirSync(dir, { recursive: true });
}

const networkLogPath = path.join(LOGS, 'network.jsonl');
const results = [];
const state = {
  run_tag: RUN_TAG,
  started_at: new Date().toISOString(),
  web_url: WEB,
  api_url: API,
  usernames: { admin: ADMIN_USER, technician: TECH_USER },
  run_ids: {},
  session: {},
  thresholds: {},
  counts: {},
  mqtt_capture: path.join(LOGS, 'mqtt-capture.raw.log'),
};

let browser;
let context;
let page;
let anonContext;
let currentTest = null;
let consoleErrors = [];
let pageErrors = [];

function requiredEnv(name) {
  const value = process.env[name];
  if (!value) throw new Error(`Variable d'environnement absente : ${name}`);
  return value;
}

function nowIso() {
  return new Date().toISOString();
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function sanitizeText(value) {
  return String(value || '')
    .replace(/sessionid=[^;\s]+/gi, 'sessionid=[redacted]')
    .replace(/csrfmiddlewaretoken[=:]\s*[^\s,;}]+/gi, 'csrfmiddlewaretoken=[redacted]')
    .replace(/Bearer\s+[A-Za-z0-9._~+/=-]+/gi, 'Bearer [redacted]')
    .replace(/[A-Fa-f0-9]{32,}/g, '[redacted-hex]');
}

function sanitizeValue(value, depth = 0) {
  if (depth > 6) return '[depth-limit]';
  if (value === null || value === undefined) return value;
  if (typeof value === 'string') {
    if (value.length > 1200) return `${value.slice(0, 1200)}…[truncated]`;
    return sanitizeText(value);
  }
  if (typeof value === 'number' || typeof value === 'boolean') return value;
  if (Array.isArray(value)) return value.slice(0, 50).map((item) => sanitizeValue(item, depth + 1));
  if (typeof value === 'object') {
    const out = {};
    for (const [key, item] of Object.entries(value)) {
      if (/password|passwd|secret|token|session|cookie|csrf|authorization/i.test(key)) {
        out[key] = '[redacted]';
      } else if (/image_b64|base64/i.test(key)) {
        out[key] = '[redacted-base64]';
      } else {
        out[key] = sanitizeValue(item, depth + 1);
      }
    }
    return out;
  }
  return String(value);
}

function writeJson(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, `${JSON.stringify(sanitizeValue(value), null, 2)}\n`, 'utf8');
}

function appendJsonLine(file, value) {
  fs.appendFileSync(file, `${JSON.stringify(sanitizeValue(value))}\n`, 'utf8');
}

function check(label, pass, detail = '') {
  const entry = { label, pass: Boolean(pass), detail: sanitizeText(detail) };
  if (currentTest) currentTest.checks.push(entry);
  if (!pass) {
    throw new Error(`Assertion échouée : ${label}${detail ? ` — ${detail}` : ''}`);
  }
  return entry;
}

function assertEqual(label, actual, expected) {
  return check(label, Object.is(actual, expected), `attendu=${JSON.stringify(expected)} réel=${JSON.stringify(actual)}`);
}

function assertApprox(label, actual, expected, tolerance = 0.15) {
  const ok = Number.isFinite(Number(actual)) && Math.abs(Number(actual) - Number(expected)) <= tolerance;
  return check(label, ok, `attendu≈${expected} réel=${actual}`);
}

function assertIncludes(label, haystack, needle) {
  return check(label, String(haystack || '').includes(String(needle)), `${needle} absent de ${String(haystack || '').slice(0, 300)}`);
}

function assertIncludesCI(label, haystack, needle) {
  // innerText applique text-transform : les libellés rendus en majuscules
  // (ex. « MESURES DE DÉMONSTRATION ») ne doivent pas faire échouer un test
  // sur la casse alors que le contenu est bien présent.
  const hay = String(haystack || '').toLocaleLowerCase('fr');
  const needleLc = String(needle || '').toLocaleLowerCase('fr');
  return check(label, hay.includes(needleLc), `${needle} absent de ${String(haystack || '').slice(0, 300)}`);
}

class BlockedError extends Error {
  constructor(message) {
    super(message);
    this.blocked = true;
  }
}

async function runTest(id, title, fn) {
  const started = Date.now();
  const test = {
    id,
    title,
    status: 'RUNNING',
    started_at: nowIso(),
    duration_ms: 0,
    checks: [],
    evidence: {},
    screenshots: [],
    error: null,
  };
  results.push(test);
  currentTest = test;
  console.log(`\n=== ${id} — ${title} ===`);
  try {
    await fn(test);
    test.status = 'PASS';
  } catch (error) {
    test.status = error instanceof BlockedError ? 'BLOCKED' : 'FAIL';
    test.error = sanitizeText(error.stack || error.message || error);
    console.error(`[${test.status}] ${id}: ${sanitizeText(error.message || error)}`);
    if (page && !page.isClosed()) {
      const failureShot = path.join(SHOTS, `failure-${id.toLowerCase()}.png`);
      try {
        await page.screenshot({ path: failureShot, fullPage: false });
        test.screenshots.push(failureShot);
      } catch {
        /* la capture d'échec ne doit pas masquer l'échec réel */
      }
    }
  } finally {
    test.duration_ms = Date.now() - started;
    test.finished_at = nowIso();
    currentTest = null;
    writeJson(path.join(LOGS, 'results.partial.json'), {
      run_tag: RUN_TAG,
      started_at: state.started_at,
      updated_at: nowIso(),
      tests: results,
    });
    console.log(`[${test.status}] ${id} (${(test.duration_ms / 1000).toFixed(1)} s)`);
  }
}

function addSkipped(id, title, reason) {
  results.push({
    id,
    title,
    status: 'SKIPPED',
    started_at: nowIso(),
    finished_at: nowIso(),
    duration_ms: 0,
    checks: [{ label: 'Test non exécuté', pass: true, detail: reason }],
    evidence: { reason },
    screenshots: [],
    error: null,
  });
  console.log(`[SKIPPED] ${id} — ${reason}`);
}

async function shot(name, locator = null) {
  if (locator) {
    try {
      await locator.scrollIntoViewIfNeeded({ timeout: 5000 });
    } catch {
      /* capture quand même */
    }
  }
  await page.waitForTimeout(350);
  const file = path.join(SHOTS, name);
  await page.screenshot({ path: file, fullPage: false, animations: 'disabled' });
  if (currentTest) currentTest.screenshots.push(file);
  return file;
}

async function goto(url) {
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
  await page.waitForTimeout(500);
}

function waitForResponse(pathPart, method = null, timeout = 30000) {
  return page.waitForResponse((response) => {
    try {
      const url = new URL(response.url());
      const methodOk = !method || response.request().method() === method;
      return methodOk && url.pathname.includes(pathPart);
    } catch {
      return false;
    }
  }, { timeout });
}

function pickUser(value) {
  const user = value?.data || value?.user || value || {};
  const role = user.role && typeof user.role === 'object' ? user.role.name : user.role;
  return {
    username: user.username || null,
    role: role || null,
    first_login: user.first_login ?? null,
  };
}

function summarizeMeasurement(m) {
  if (!m) return null;
  return {
    id: m.id,
    session_id: m.session_id,
    machine_id: m.machine_id,
    patient: m.patient,
    timestamp: m.timestamp,
    received_at: m.received_at,
    message_id: m.message_id,
    metrics: m.metrics,
    source: m.source,
    status: m.status,
    status_validation: m.status_validation,
    extraction_status: m.extraction_status,
    extraction_source: m.extraction_source,
    extraction_model: m.extraction_model,
    extraction_latency_ms: m.extraction_latency_ms,
    alert_count: m.alert_count,
    is_demo: m.is_demo,
  };
}

function summarizeAlert(a) {
  if (!a) return null;
  return {
    id: a.id,
    measurement_id: a.measurement_id,
    session_id: a.session_id,
    machine_id: a.machine_id,
    patient: a.patient,
    level: a.level,
    severity: a.severity,
    message: a.message,
    parameter: a.parameter,
    measured_value: a.measured_value,
    unit: a.unit,
    threshold: a.threshold,
    threshold_type: a.threshold_type,
    reference: a.reference,
    status: a.status,
    origin: a.origin,
    timestamp: a.timestamp,
    is_demo: a.is_demo,
  };
}

function summarizeApi(pathname, body) {
  if (!body || typeof body !== 'object') return body === undefined ? null : sanitizeValue(body);
  const data = body.data !== undefined ? body.data : body;
  try {
    if (pathname.includes('/api/login/')) {
      return { success: body.success, user: pickUser(body) };
    }
    if (pathname.includes('/api/profile/')) {
      return { success: body.success, user: pickUser(body) };
    }
    if (pathname.includes('/api/demo/overview/')) {
      return {
        success: body.success,
        environment: {
          ready: data.environment?.ready,
          machine_id: data.environment?.machine_id,
          patient_label: data.environment?.patient_label,
          session_id: data.environment?.session_id,
        },
        session: data.session ? {
          id: data.session.id,
          status: data.session.status,
          patient: data.session.patient,
          notes: data.session.notes,
          measurements_count: data.session.measurements_count,
          alerts_count: data.session.alerts_count,
          thresholds: data.session.thresholds,
        } : null,
        counts: {
          machines: data.machines?.length,
          measurements: data.measurements?.length,
          alerts: data.alerts?.length,
          events: data.events?.length,
        },
        demo_machines: (data.machines || []).filter((m) => m.machine_id === 'DEMO-01').map((m) => ({
          machine_id: m.machine_id,
          status: m.status,
          is_demo: m.is_demo,
          active_patient: m.active_session?.patient,
        })),
        latest_measurement: summarizeMeasurement(data.latest_measurement),
        dashboard: data.dashboard,
        capabilities: data.capabilities,
        last_update: data.last_update,
      };
    }
    if (pathname.includes('/api/demo/telemetry/')) {
      return {
        success: body.success,
        run_id: data.run_id,
        message_id: data.message_id,
        scenario: data.scenario,
        status: data.status,
        topic: data.topic,
        machine_id: data.machine_id,
        session_id: data.session_id,
        submitted_values: data.submitted_values,
      };
    }
    if (pathname.includes('/api/demo/image/')) {
      return {
        success: body.success,
        run_id: data.run_id,
        message_id: data.message_id,
        status: data.status,
        topic: data.topic,
        machine_id: data.machine_id,
        session_id: data.session_id,
        image: data.image,
      };
    }
    if (/\/api\/demo\/runs\/[^/]+\//.test(pathname)) {
      return {
        success: body.success,
        run_id: data.run_id,
        status: data.status,
        measurement: summarizeMeasurement(data.measurement),
        alerts: (data.alerts || []).map(summarizeAlert),
        events: (data.events || []).map((e) => ({
          id: e.id,
          event_type: e.event_type,
          component: e.component,
          severity: e.severity,
          message: e.message,
          correlation_id: e.correlation_id,
          details: e.details,
          created_at: e.created_at,
        })),
      };
    }
    if (pathname.includes('/api/demo/history/')) {
      return {
        success: body.success,
        machine_id: data.machine_id,
        counts: data.counts,
        measurements: (data.measurements || []).map(summarizeMeasurement),
        alerts: (data.alerts || []).map(summarizeAlert),
        events: (data.events || []).map((e) => ({
          id: e.id,
          event_type: e.event_type,
          component: e.component,
          severity: e.severity,
          message: e.message,
          correlation_id: e.correlation_id,
          details: e.details,
          created_at: e.created_at,
        })),
      };
    }
    if (pathname.includes('/api/monitoring/live/')) {
      return {
        success: body.success,
        kpis: data.kpis,
        active_alerts_count: data.active_alerts_count,
        active_patients_count: data.active_patients_count,
        last_update: data.last_update,
        sessions: (data.sessions || []).map((s) => ({
          seance_id: s.seance_id,
          patient: s.patient,
          machine: s.machine,
          status: s.status,
          has_valid_measurement: s.has_valid_measurement,
          source: s.source,
          timestamp: s.timestamp,
          metrics: s.metrics,
          validation_status: s.validation_status,
          extraction_status: s.extraction_status,
        })),
        alerts: (data.alerts || []).map((a) => ({
          id: a.id,
          niveau: a.niveau,
          severity: a.severity,
          status: a.status,
          parameter: a.parameter,
          value: a.value,
          unit: a.unit,
          reference: a.reference,
          patient: a.patient,
          machine: a.machine,
          session_id: a.session_id,
          timestamp: a.timestamp,
          origin: a.origin,
        })),
      };
    }
    if (pathname.includes('/api/dashboard/')) {
      return { success: body.success, kpis: body.kpis };
    }
    if (pathname.includes('/api/supervisor/health/')) {
      return {
        success: body.success,
        data: data,
      };
    }
    if (pathname.includes('/api/monitoring/')) {
      return {
        success: body.success,
        kpis: data.kpis,
        measurement: data.measurement ? {
          machine_id: data.measurement.machine_id,
          patient: data.measurement.patient,
          PA: data.measurement.PA,
          Pv: data.measurement.PV,
          Qb: data.measurement.Qb,
        } : null,
        alerts_count: data.alerts?.length,
      };
    }
    if (body.success === false || body.error) {
      return { success: body.success, error: body.error || body.message };
    }
    return { success: body.success, keys: Object.keys(body).slice(0, 20), data_keys: data && typeof data === 'object' ? Object.keys(data).slice(0, 20) : null };
  } catch (error) {
    return { summarization_error: sanitizeText(error.message) };
  }
}

function recordApiCall(entry) {
  appendJsonLine(networkLogPath, { at: nowIso(), ...entry });
}

async function installNetworkObservers() {
  page.on('response', async (response) => {
    try {
      const url = new URL(response.url());
      if (!url.pathname.startsWith('/api/')) return;
      const contentType = response.headers()['content-type'] || '';
      let body = null;
      if (contentType.includes('application/json')) {
        try {
          body = await response.json();
        } catch {
          body = null;
        }
      }
      recordApiCall({
        source: 'browser',
        method: response.request().method(),
        path: url.pathname,
        url: `${url.origin}${url.pathname}`,
        status: response.status(),
        summary: summarizeApi(url.pathname, body),
      });
    } catch (error) {
      recordApiCall({ source: 'browser', error: sanitizeText(error.message) });
    }
  });
  page.on('pageerror', (error) => {
    pageErrors.push({ at: nowIso(), message: sanitizeText(error.message) });
  });
  page.on('console', (message) => {
    if (message.type() === 'error') {
      consoleErrors.push({ at: nowIso(), text: sanitizeText(message.text()) });
    }
  });
}

async function directApi(method, pathOrUrl, options = {}) {
  const { data = undefined, anonymous = false, record = true } = options;
  const url = /^https?:\/\//.test(pathOrUrl) ? pathOrUrl : `${API}${pathOrUrl}`;
  const client = anonymous ? anonContext : context.request;
  const response = await client.fetch(url, {
    method,
    data,
    headers: { Accept: 'application/json' },
    failOnStatusCode: false,
    timeout: 30000,
  });
  const contentType = response.headers()['content-type'] || '';
  let body = null;
  if (contentType.includes('application/json')) {
    try {
      body = await response.json();
    } catch {
      body = null;
    }
  }
  const pathname = new URL(url).pathname;
  if (record) {
    recordApiCall({
      source: anonymous ? 'anonymous-direct' : 'session-direct',
      method,
      path: pathname,
      url,
      status: response.status(),
      summary: summarizeApi(pathname, body),
    });
  }
  return { status: response.status(), body, headers: response.headers(), url };
}

function apiData(body) {
  return body && Object.prototype.hasOwnProperty.call(body, 'data') ? body.data : body;
}

async function getOverview() {
  const response = await directApi('GET', '/api/demo/overview/');
  check('GET /api/demo/overview/ répond 200', response.status === 200, `HTTP ${response.status}`);
  return apiData(response.body);
}

async function getHistory(limit = 100) {
  const response = await directApi('GET', `/api/demo/history/?limit=${limit}`);
  check(`GET /api/demo/history/?limit=${limit} répond 200`, response.status === 200, `HTTP ${response.status}`);
  return apiData(response.body);
}

async function waitForRun(runId, timeoutMs = 135000) {
  const deadline = Date.now() + timeoutMs;
  let last = null;
  while (Date.now() < deadline) {
    const response = await directApi('GET', `/api/demo/runs/${encodeURIComponent(runId)}/`);
    if (response.status !== 200) {
      throw new Error(`GET run ${runId} a répondu HTTP ${response.status}`);
    }
    last = apiData(response.body);
    if (last.status === 'completed') return last;
    if (last.status === 'failed') {
      const failure = (last.events || []).find((event) => String(event.severity).toUpperCase() === 'ERROR');
      throw new Error(`Run ${runId} en échec : ${failure?.message || 'événement ERROR sans message'}`);
    }
    await sleep(1500);
  }
  throw new Error(`Run ${runId} non terminé dans le délai de ${Math.round(timeoutMs / 1000)} s`);
}

async function waitForLoginGate() {
  await page.getByRole('heading', { name: 'Connexion requise', exact: true }).waitFor({ timeout: 30000 });
  await page.locator('#demo-username').waitFor({ state: 'visible', timeout: 10000 });
}

async function waitForDemoWorkspace() {
  await page.getByRole('heading', { name: /Parcours interactif/i }).waitFor({ timeout: 30000 });
  await page.getByText(/DEMO-01 prête|Environnement à préparer/).first().waitFor({ timeout: 30000 });
  // Le panneau de l'étape 1 n'est rendu qu'une fois /api/demo/overview/ chargé.
  // Sans cette attente, un clic sur le rail peut viser le squelette de
  // chargement : le titre de l'étape change mais son contenu reste absent.
  await page.getByRole('button', { name: /Continuer vers les machines/ }).waitFor({ timeout: 30000 });
}

async function waitForHeading(title) {
  await page.getByRole('heading', { level: 2, name: title, exact: true }).waitFor({ timeout: 15000 });
}

async function clickRail(title) {
  // Ne pas ancrer au debut : les etapes non encore validees affichent leur
  // numero dans le nom accessible ("5 Telemtrie normale", "10 Securite...").
  const rail = page.locator('aside').first();
  await rail.getByRole('button', { name: new RegExp(escapeRegExp(title)) }).first().click();
  await page.waitForTimeout(300);
}

async function clickNext() {
  await page.getByRole('button', { name: /Étape suivante/ }).click();
  await page.waitForTimeout(300);
}

async function clickPrevious() {
  await page.getByRole('button', { name: /Précédent/ }).click();
  await page.waitForTimeout(300);
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

async function loginWithForm(username, password, { expectDenied = false } = {}) {
  await page.locator('#demo-username').fill(username);
  await page.locator('#demo-password').fill(password);
  const responsePromise = waitForResponse('/api/login/', 'POST', 30000);
  await page.getByRole('button', { name: 'Se connecter', exact: true }).click();
  const response = await responsePromise;
  check('POST /api/login/ répond 200', response.status() === 200, `HTTP ${response.status()}`);
  if (expectDenied) {
    await page.getByRole('heading', { name: /Rôle non autorisé/i }).waitFor({ timeout: 20000 });
  } else {
    await waitForDemoWorkspace();
  }
  return response;
}

async function logoutFromDemo() {
  const button = page.getByRole('button', { name: 'Déconnexion', exact: true }).first();
  await button.click();
  await waitForLoginGate();
}

async function sessionCookieCount() {
  const cookies = await context.cookies(WEB);
  return cookies.filter((cookie) => cookie.name === 'sessionid' && cookie.value).length;
}

function runMeasurements(history, runId) {
  return (history.measurements || []).filter((measurement) => measurement.message_id === runId);
}

function openCriticalAlerts(overview, parameter = null) {
  return (overview.alerts || []).filter((alert) => {
    const status = String(alert.status || '').toUpperCase();
    const level = String(alert.level || '').toUpperCase();
    const isCritical = ['HIGH', 'RED', 'CRITIQUE', 'CRITICAL', 'SEVERE'].includes(level) || alert.severity === 'critical';
    const statusOpen = ['NEW', 'ACK', 'IN_PROGRESS'].includes(status);
    const sameParameter = !parameter || alert.parameter === parameter;
    return isCritical && statusOpen && sameParameter;
  });
}

async function main() {
  if (!fs.existsSync(SYNTHETIC_IMAGE)) {
    throw new Error(`Image synthétique absente : ${SYNTHETIC_IMAGE}`);
  }

  const executablePath = path.join(
    process.env.LOCALAPPDATA || '',
    'ms-playwright',
    'chromium-1248',
    'chrome-win64',
    'chrome.exe',
  );
  check('Chromium Playwright présent', fs.existsSync(executablePath), executablePath);

  browser = await chromium.launch({ headless: true, executablePath });
  context = await browser.newContext({
    viewport: { width: 1920, height: 1080 },
    recordVideo: { dir: RUN_VIDEO_DIR, size: { width: 1920, height: 1080 } },
    locale: 'fr-FR',
    timezoneId: 'Europe/Paris',
    colorScheme: 'light',
  });
  anonContext = await request.newContext({ timeout: 30000 });
  page = await context.newPage();
  await installNetworkObservers();
  state.video_raw_dir = RUN_VIDEO_DIR;
  writeJson(path.join(LOGS, 'run-state.json'), state);

  await runTest('T01_ACCUEIL', 'Accueil et accès à /demo/', async (test) => {
    await goto(`${WEB}/`);
    await page.waitForTimeout(700);
    const title = await page.title();
    check('Titre de la page contient PFA-Dialyse', /PFA-Dialyse/i.test(title), title);
    await page.getByRole('heading', { level: 1, name: /Surveiller douze postes/i }).waitFor({ timeout: 15000 });
    check('Hero de la page d’accueil visible', true);
    const heroText = await page.locator('body').innerText();
    check(
      'Aperçu du hero explicitement marqué illustratif',
      /Aperçu illustratif/i.test(heroText) && /n['’]est pas connecté à des patients réels/i.test(heroText),
      'disclaimer « Aperçu illustratif » présent',
    );

    const accessLinks = page.getByRole('link', { name: 'Accéder à la plateforme', exact: true });
    const demoLinks = page.getByRole('link', { name: /Lancer la démonstration/i });
    check('Bouton d’accès plateforme présent', (await accessLinks.count()) >= 2, `count=${await accessLinks.count()}`);
    check('Bouton de démonstration présent', (await demoLinks.count()) >= 2, `count=${await demoLinks.count()}`);
    check('Lien accès pointe vers /connexion/', String(await accessLinks.first().getAttribute('href')).includes('/connexion'), await accessLinks.first().getAttribute('href'));
    check('Lien démonstration pointe vers /demo/', String(await demoLinks.first().getAttribute('href')).includes('/demo'), await demoLinks.first().getAttribute('href'));

    await shot('01-accueil.png', page.getByRole('heading', { level: 1, name: /Surveiller douze postes/i }));
    const navigation = page.waitForURL(/\/demo\/?$/, { timeout: 30000 });
    await demoLinks.first().click();
    await navigation;
    await page.waitForTimeout(600);
    await waitForLoginGate();
    check('URL /demo/ chargée', /\/demo\/?$/.test(new URL(page.url()).pathname), page.url());
    check('Formulaire de connexion visible', await page.locator('#demo-username').isVisible(), 'username visible');
    const passwordType = await page.locator('#demo-password').getAttribute('type');
    assertEqual('Champ mot de passe masqué', passwordType, 'password');
    await shot('01-demo-connexion.png', page.getByRole('heading', { name: 'Connexion requise', exact: true }));
    test.evidence = { title, access_links: await accessLinks.count(), demo_links: await demoLinks.count() };
  });

  await runTest('T02_LOGIN', 'Authentification et identité de session', async (test) => {
    await page.locator('#demo-username').fill(ADMIN_USER);
    await page.locator('#demo-password').fill('mauvais-mot-de-passe-e2e');
    const badResponsePromise = waitForResponse('/api/login/', 'POST', 30000);
    await page.getByRole('button', { name: 'Se connecter', exact: true }).click();
    const badResponse = await badResponsePromise;
    assertEqual('Mauvais mot de passe refusé en HTTP 401', badResponse.status(), 401);
    const alert = page.getByRole('alert').filter({ hasText: /incorrect/i }).first();
    await alert.waitFor({ timeout: 10000 });
    assertIncludes('Message de refus explicite', await alert.innerText(), 'incorrect');
    await shot('02-login-refuse.png', alert);

    await page.locator('#demo-password').fill(ADMIN_PASSWORD);
    const goodResponsePromise = waitForResponse('/api/login/', 'POST', 30000);
    await page.getByRole('button', { name: 'Se connecter', exact: true }).click();
    const goodResponse = await goodResponsePromise;
    assertEqual('Connexion QA Admin acceptée', goodResponse.status(), 200);
    await waitForDemoWorkspace();
    assertEqual('Cookie de session présent après connexion', await sessionCookieCount(), 1);

    const profileResponse = await directApi('GET', '/api/profile/');
    assertEqual('GET /api/profile/ répond 200', profileResponse.status, 200);
    const profile = pickUser(profileResponse.body);
    assertEqual('Identité de session = compte QA Admin', profile.username, ADMIN_USER);
    assertEqual('Rôle de session = Admin', profile.role, 'Admin');
    check('Session non en première connexion', profile.first_login === false, JSON.stringify(profile));
    const headerText = await page.locator('header').innerText();
    assertIncludes('Identité visible dans l’en-tête', headerText, ADMIN_USER);
    assertIncludes('Rôle Admin visible dans l’en-tête', headerText, 'Admin');
    await shot('02-login-succes.png', page.getByRole('heading', { name: /Parcours interactif/i }));
    test.evidence = { username: ADMIN_USER, role: profile.role, first_login: profile.first_login, cookie_present: true };
    state.session.admin_profile = profile;
  });

  await runTest('T03_MACHINES', 'Environnement, machines et données Django', async (test) => {
    await page.getByRole('button', { name: /Continuer vers les machines/ }).click();
    await waitForHeading('Machines');
    const overview = await getOverview();
    state.overview_start = overview;
    state.thresholds.start = JSON.stringify(overview.session?.thresholds || {});
    state.session.demo_id = overview.environment?.session_id;
    state.session.demo_machine = overview.environment?.machine_id;

    const env = overview.environment || {};
    check('Environnement DEMO prêt', env.ready === true, JSON.stringify(env.ready));
    assertEqual('Machine serveur = DEMO-01', env.machine_id, 'DEMO-01');
    assertIncludes('Patient de démonstration', env.patient_label, 'DÉMONSTRATION');
    check('Séance active présente', Boolean(overview.session?.id), JSON.stringify(overview.session?.id));
    assertEqual('Séance serveur = séance de l’environnement', overview.session?.id, env.session_id);
    assertEqual('Statut de séance = en cours', overview.session?.status, 'en cours');
    assertIncludes('Marquage de séance simulée', overview.session?.notes, 'DÉMONSTRATION');
    const demoMachines = (overview.machines || []).filter((machine) => machine.machine_id === 'DEMO-01');
    assertEqual('Une seule machine DEMO-01 retournée', demoMachines.length, 1);
    assertEqual('DEMO-01 marquée is_demo', demoMachines[0]?.is_demo, true);
    assertIncludes('Séance active rattachée à DEMO-01', demoMachines[0]?.active_session?.patient, 'DÉMONSTRATION');
    assertEqual('Capacité démo Admin', overview.capabilities?.can_run_demo, true);
    assertEqual('Rôle retourné par Django = Admin', overview.capabilities?.role, 'Admin');

    const machinesResponse = await directApi('GET', '/api/machines/');
    assertEqual('GET /api/machines/ répond 200', machinesResponse.status, 200);
    assertIncludes('DEMO-01 présente dans /api/machines/', JSON.stringify(machinesResponse.body), 'DEMO-01');

    const table = page.locator('table').first();
    await table.getByText('DEMO-01', { exact: true }).waitFor({ timeout: 10000 });
    assertIncludes('Table UI contient le patient de démonstration', await table.innerText(), 'DÉMONSTRATION');
    assertIncludes('UI affiche DEMO-01 prête', await page.locator('body').innerText(), 'DEMO-01 prête');
    await shot('03-machines.png', page.getByRole('heading', { level: 2, name: 'Machines', exact: true }));
    test.evidence = {
      environment: env,
      session: { id: overview.session?.id, status: overview.session?.status, patient: overview.session?.patient },
      demo_machine: demoMachines[0],
    };
    state.counts.history_before = await getHistory(100);
  });

  await runTest('T03B_SEANCE', 'Séance active et seuils inchangés', async (test) => {
    await clickNext();
    await waitForHeading('Séance');
    const overview = await getOverview();
    assertIncludes('Patient DÉMONSTRATION affiché', await page.locator('main').innerText(), 'Patient DÉMONSTRATION');
    assertIncludes('Marquage démonstration affiché', await page.locator('main').innerText(), 'DÉMONSTRATION');
    assertIncludes('Statut en cours affiché', await page.locator('main').innerText(), 'en cours');
    assertEqual('Seuils identiques au début du test', JSON.stringify(overview.session?.thresholds || {}), state.thresholds.start);
    check('Seuils cliniques non modifiés', JSON.stringify(overview.session?.thresholds || {}) === state.thresholds.start, 'comparaison stricte');
    test.evidence = {
      session: {
        id: overview.session?.id,
        patient: overview.session?.patient,
        status: overview.session?.status,
        thresholds: overview.session?.thresholds,
      },
      thresholds_unchanged: true,
    };
    await shot('03-seance.png', page.getByRole('heading', { level: 2, name: 'Séance', exact: true }));
  });

  await runTest('T04_SURVEILLANCE', 'Surveillance temps réel et cohérence API/UI', async (test) => {
    await clickRail('Surveillance');
    await waitForHeading('Surveillance');
    const overview = await getOverview();
    const latest = overview.latest_measurement;
    check('Mesure la plus récente disponible', Boolean(latest), JSON.stringify(latest?.message_id));
    const mainText = await page.locator('main').innerText();
    assertIncludes('Dernière mesure affichée dans la surveillance', mainText, latest?.message_id);
    assertIncludes('Provenance de la mesure affichée', mainText, latest?.source || '');
    // Portee a <main> : Next.js injecte un role="alert" technique (route
    // announcer, 1x1 px dans un shadow DOM) que Playwright percevrait sinon.
    const visibleErrors = page.locator('main [role="alert"]:visible');
    check('Aucune erreur de chargement visible', (await visibleErrors.count()) === 0, `alerts=${await visibleErrors.count()}`);

    const liveResponse = await directApi('GET', '/api/monitoring/live/');
    assertEqual('GET /api/monitoring/live/ répond 200', liveResponse.status, 200);
    const live = apiData(liveResponse.body);
    const demoSession = (live.sessions || []).find((session) => session.machine === 'DEMO-01');
    check('Surveillance clinique contient DEMO-01', Boolean(demoSession), JSON.stringify((live.sessions || []).map((s) => s.machine)));
    assertIncludes('Surveillance clinique contient le patient démo', demoSession?.patient, 'DÉMONSTRATION');
    assertEqual('Même séance que le demo overview', demoSession?.seance_id, overview.session?.id);
    if (latest?.metrics?.PA != null && demoSession?.metrics?.PA != null) {
      assertApprox('PA cohérente entre demo overview et surveillance', demoSession.metrics.PA, latest.metrics.PA, 0.01);
    }
    await shot('04-surveillance.png', page.getByRole('heading', { level: 2, name: 'Surveillance', exact: true }));
    test.evidence = {
      latest_measurement: summarizeMeasurement(latest),
      live_kpis: live.kpis,
      demo_session: demoSession,
    };
    state.latest_before_actions = latest;
  });

  await runTest('T05_TELEMETRIE_NORMALE', 'Télémétrie normale : HTTP, MQTT, listener, DB et UI', async (test) => {
    await clickRail('Télémétrie normale');
    await waitForHeading('Télémétrie normale');
    const button = page.getByRole('button', { name: 'Envoyer une mesure normale', exact: true });
    await button.waitFor({ state: 'visible' });
    const responsePromise = waitForResponse('/api/demo/telemetry/', 'POST', 30000);
    await button.click();
    const response = await responsePromise;
    assertEqual('POST /api/demo/telemetry/ répond 202', response.status(), 202);
    const queued = apiData(await response.json());
    check('Run normal identifié', /^demo-telemetry-normal-/.test(queued.run_id), queued.run_id);
    assertEqual('Scénario normal', queued.scenario, 'normal');
    assertEqual('Topic MQTT serveur DEMO-01', queued.topic, 'dialysis/machine/DEMO-01');
    assertEqual('Machine du run = DEMO-01', queued.machine_id, 'DEMO-01');
    assertEqual('Séance du run = séance démo', queued.session_id, state.session.demo_id);
    assertApprox('Valeur PA soumise = 120', queued.submitted_values?.PA, 120, 0.01);
    assertApprox('Valeur Qb soumise = 260', queued.submitted_values?.Qb, 260, 0.01);
    state.run_ids.normal = queued.run_id;
    writeJson(path.join(LOGS, 'normal-queued.json'), queued);

    const completed = await waitForRun(queued.run_id, 45000);
    assertEqual('Run normal terminé', completed.status, 'completed');
    const measurement = completed.measurement;
    check('Mesure normale persistée et relue', Boolean(measurement), JSON.stringify(measurement?.id));
    assertEqual('message_id normal conservé', measurement.message_id, queued.run_id);
    assertEqual('Source normale conservée', measurement.source, 'DEMO_TELEMETRY_NORMAL');
    assertEqual('Validation normale VALIDATED', measurement.status_validation, 'VALIDATED');
    for (const [key, expected] of Object.entries({ PA: 120, Qb: 260, PV: 150, PTM: 40, UF_rate: 300, UF: 800, Heparin: 500 })) {
      assertApprox(`Mesure normale ${key}`, measurement.metrics?.[key], expected, 0.2);
    }
    assertEqual('Aucune alerte sur la mesure normale', (completed.alerts || []).length, 0);

    await page.getByText('Mesure relue en base', { exact: false }).first().waitFor({ timeout: 30000 });
    await page.getByText('Source : DEMO_TELEMETRY_NORMAL', { exact: false }).waitFor({ timeout: 15000 });
    await page.getByText(/Mesure normale persistée/i).waitFor({ timeout: 15000 });
    const mainText = await page.locator('main').innerText();
    assertIncludes('PA 120 visible dans le résultat', mainText, '120');
    assertIncludes('Qb 260 visible dans le résultat', mainText, '260');

    const history = await getHistory(100);
    const matches = runMeasurements(history, queued.run_id);
    assertEqual('Une seule mesure persistée pour ce run normal', matches.length, 1);
    assertEqual('Pas de doublon message_id normal', new Set(matches.map((m) => m.message_id)).size, 1);
    state.measurements = { ...(state.measurements || {}), normal: summarizeMeasurement(matches[0]) };
    state.counts.after_normal = history.counts;
    await shot('05-telemetrie-normale.png', page.getByText('Source : DEMO_TELEMETRY_NORMAL', { exact: false }).first());
    test.evidence = {
      http_status: response.status(),
      queued,
      completed: { status: completed.status, measurement: summarizeMeasurement(measurement), alerts: completed.alerts },
      history_duplicate_count: matches.length,
    };
  });

  await runTest('T06_ALERTE_CRITIQUE', 'Alerte critique : seuils déterministes, cooldown et historique', async (test) => {
    await clickRail('Alerte critique');
    await waitForHeading('Alerte critique');
    const beforeOverview = await getOverview();
    const openBefore = openCriticalAlerts(beforeOverview, 'PA');
    state.open_critical_before = openBefore.map(summarizeAlert);

    const button = page.getByRole('button', { name: 'Simuler une alerte critique', exact: true });
    const responsePromise = waitForResponse('/api/demo/telemetry/', 'POST', 30000);
    await button.click();
    const response = await responsePromise;
    assertEqual('POST critique répond 202', response.status(), 202);
    const queued = apiData(await response.json());
    check('Run critique identifié', /^demo-telemetry-critical-/.test(queued.run_id), queued.run_id);
    assertEqual('Scénario critique', queued.scenario, 'critical');
    assertEqual('Topic critique DEMO-01', queued.topic, 'dialysis/machine/DEMO-01');
    assertApprox('PA critique soumise = 240', queued.submitted_values?.PA, 240, 0.01);
    state.run_ids.critical = queued.run_id;
    writeJson(path.join(LOGS, 'critical-queued.json'), queued);

    const completed = await waitForRun(queued.run_id, 45000);
    assertEqual('Run critique terminé', completed.status, 'completed');
    const measurement = completed.measurement;
    check('Mesure critique persistée', Boolean(measurement), JSON.stringify(measurement?.id));
    assertEqual('message_id critique conservé', measurement.message_id, queued.run_id);
    assertEqual('Source critique conservée', measurement.source, 'DEMO_TELEMETRY_CRITICAL');
    assertApprox('Mesure critique PA = 240', measurement.metrics?.PA, 240, 0.2);
    assertEqual('Validation critique VALIDATED', measurement.status_validation, 'VALIDATED');

    const createdAlerts = (completed.alerts || []).filter((alert) => alert.parameter === 'PA');
    const afterOverview = await getOverview();
    const openAfter = openCriticalAlerts(afterOverview, 'PA');
    const alertMode = createdAlerts.length > 0 ? 'created' : 'cooldown_existing';
    state.alert_mode = alertMode;
    if (createdAlerts.length > 0) {
      const alert = createdAlerts[0];
      assertEqual('Alerte critique créée', alert.severity, 'critical');
      assertEqual('Alerte rattachée à la mesure critique', alert.measurement_id, measurement.id);
      assertEqual('Alerte rattachée à la séance démo', alert.session_id, state.session.demo_id);
      assertEqual('Alerte rattachée à DEMO-01', alert.machine_id, 'DEMO-01');
      assertApprox('Alerte critique valeur PA = 240', alert.measured_value, 240, 0.2);
      assertApprox('Seuil critique PA = 200', alert.threshold, 200, 0.01);
      assertEqual('Type de seuil critique max', alert.threshold_type, 'critical_max');
      assertIncludes('Référence de seuil critique', alert.reference, '200');
      assertEqual('Alerte critique ouverte', alert.status, 'NEW');
      const alertsForMeasurement = openAfter.filter(
        (candidate) => String(candidate.measurement_id) === String(measurement.id),
      );
      assertEqual('Une seule alerte critique PA ouverte pour cette mesure', alertsForMeasurement.length, 1);
      await page.getByText(/alerte critique déjà ouverte|alerte réellement créée|alerte critique persistée/i).first().waitFor({ timeout: 20000 });
      assertIncludes('Avertissement critique UI', await page.locator('main').innerText(), '240');
      state.alerts = { ...(state.alerts || {}), critical: summarizeAlert(alert) };
    } else {
      check('Cooldown actif avec alerte critique déjà ouverte', openAfter.length >= 1, `open=${openAfter.length}`);
      check('Aucune nouvelle alerte critique créée pendant le cooldown', createdAlerts.length === 0, `created=${createdAlerts.length}`);
      await page.getByText(/Cooldown de 15 min actif/i).waitFor({ timeout: 20000 });
      assertIncludes('Alerte existante documentée dans l’UI', await page.locator('main').innerText(), 'Seuil');
      state.alerts = { ...(state.alerts || {}), critical_existing: summarizeAlert(openAfter[0]) };
    }
    const openCriticalByMeasurement = {};
    for (const candidate of openAfter) {
      const key = String(candidate.measurement_id || candidate.id);
      openCriticalByMeasurement[key] = (openCriticalByMeasurement[key] || 0) + 1;
    }
    check(
      'Aucune mesure ne porte deux alertes critiques PA ouvertes',
      Object.values(openCriticalByMeasurement).every((count) => count <= 1),
      JSON.stringify(openCriticalByMeasurement),
    );
    assertEqual('Nombre de mesures critiques pour ce run = 1', runMeasurements(await getHistory(100), queued.run_id).length, 1);
    await page.getByText('Mesure relue en base', { exact: false }).first().waitFor({ timeout: 30000 });
    const mainText = await page.locator('main').innerText();
    assertIncludes('Source critique visible', mainText, 'DEMO_TELEMETRY_CRITICAL');
    assertIncludes('PA 240 visible dans le résultat critique', mainText, '240');

    const history = await getHistory(100);
    const criticalMeasurement = runMeasurements(history, queued.run_id);
    assertEqual('Une seule mesure critique historisée', criticalMeasurement.length, 1);
    const historyAlertIds = new Set((history.alerts || []).map((alert) => alert.id));
    if (alertMode === 'created') {
      assertEqual('Alerte critique visible dans l’historique API', historyAlertIds.has(createdAlerts[0].id), true);
    } else {
      check('Alerte critique existante visible dans l’historique API', historyAlertIds.size >= 1, `alerts=${historyAlertIds.size}`);
    }
    state.counts.after_critical = history.counts;
    await shot('06-alerte-critique.png', page.getByText(/Cooldown de 15 min actif|Source : DEMO_TELEMETRY_CRITICAL/).first());
    test.evidence = {
      http_status: response.status(),
      queued,
      measurement: summarizeMeasurement(measurement),
      alert_mode: alertMode,
      created_alerts: createdAlerts.map(summarizeAlert),
      open_critical_before: openBefore.map(summarizeAlert),
      open_critical_after: openAfter.map(summarizeAlert),
      history_alert_count: history.counts?.alerts,
    };
  });

  await runTest('T07_OCR', 'OCR réel sur upload JPEG synth_05.jpg', async (test) => {
    await clickRail('OCR image');
    await waitForHeading('OCR image');
    const fileInput = page.locator('input[type="file"]');
    await fileInput.waitFor({ state: 'attached' });
    const fileSize = fs.statSync(SYNTHETIC_IMAGE).size;
    const responsePromise = waitForResponse('/api/demo/image/', 'POST', 60000);
    await fileInput.setInputFiles(SYNTHETIC_IMAGE);
    const response = await responsePromise;
    assertEqual('POST /api/demo/image/ répond 202', response.status(), 202);
    const queued = apiData(await response.json());
    check('Run OCR identifié', /^demo-image-/.test(queued.run_id), queued.run_id);
    assertEqual('Topic image DEMO-01', queued.topic, 'dialysis/machine/DEMO-01');
    assertEqual('Upload JPEG accepté', queued.image?.content_type, 'image/jpeg');
    assertIncludes('Nom de fichier uploadé', queued.image?.filename, 'synth_05.jpg');
    assertEqual('Taille uploadée = fichier réel', queued.image?.size_bytes, fileSize);
    assertEqual('Source image upload', queued.image?.source, 'DEMO_IMAGE_UPLOAD');
    state.run_ids.image = queued.run_id;
    writeJson(path.join(LOGS, 'ocr-queued.json'), queued);

    const completed = await waitForRun(queued.run_id, 150000);
    assertEqual('Run OCR terminé', completed.status, 'completed');
    const measurement = completed.measurement;
    check('Mesure OCR persistée', Boolean(measurement), JSON.stringify(measurement?.id));
    assertEqual('message_id OCR conservé', measurement.message_id, queued.run_id);
    assertEqual('Source OCR = upload démo', measurement.source, 'DEMO_IMAGE_UPLOAD');
    assertEqual('Extraction OCR OK', measurement.extraction_status, 'OK');
    check('Modèle OCR renseigné', Boolean(measurement.extraction_model), measurement.extraction_model);
    check('Source d’extraction renseignée', Boolean(measurement.extraction_source), measurement.extraction_source);
    check('Latence OCR mesurée', Number(measurement.extraction_latency_ms) > 0, String(measurement.extraction_latency_ms));
    assertApprox('OCR PA = 209.3', measurement.metrics?.PA, 209.3, 0.2);
    assertApprox('OCR PV = 199.8', measurement.metrics?.PV, 199.8, 0.2);
    assertApprox('OCR Qb = 246.4', measurement.metrics?.Qb, 246.4, 0.2);
    assertApprox('OCR UF_rate = 1036.3', measurement.metrics?.UF_rate, 1036.3, 0.5);

    await page.getByText(/Image traitée par le pipeline OCR/i).waitFor({ timeout: 30000 });
    await page.getByText(/Extraction OK/i).waitFor({ timeout: 15000 });
    await page.getByText('Source : DEMO_IMAGE_UPLOAD', { exact: false }).waitFor({ timeout: 15000 });
    check('Aperçu de l’image uploadée visible', await page.locator('img[alt*="Aperçu"]').isVisible(), 'aperçu');
    const history = await getHistory(100);
    const matches = runMeasurements(history, queued.run_id);
    assertEqual('Une seule mesure OCR persistée', matches.length, 1);
    assertEqual('Pas de doublon message_id OCR', new Set(matches.map((m) => m.message_id)).size, 1);
    state.measurements = { ...(state.measurements || {}), ocr: summarizeMeasurement(matches[0]) };
    state.counts.after_ocr = history.counts;
    await shot('07-ocr.png', page.getByText(/Extraction OK/i).first());
    test.evidence = {
      http_status: response.status(),
      queued,
      measurement: summarizeMeasurement(measurement),
      reference_values: { PA: 209.3, PV: 199.8, Qb: 246.4, UF_rate: 1036.3 },
      history_duplicate_count: matches.length,
    };
  });

  await runTest('T07C_AGENTS', 'Découverte et exécution réelle des six agents', async (test) => {
    const listResponse = await directApi('GET', '/api/agents/');
    assertEqual('GET /api/agents/ répond 200', listResponse.status, 200);
    const discovery = apiData(listResponse.body);
    const agents = discovery.agents || [];
    const health = discovery.health || {};
    assertEqual('Les six agents sont enregistrés', agents.length, 6);
    assertEqual('Santé globale des agents = OK', health.status, 'OK');
    assertEqual('Aucun agent en erreur', health.agents_error, 0);
    check(
      'Chaque agent expose un nom, un libellé et une version',
      agents.every((agent) => agent.name && agent.label && agent.version),
      agents.map((agent) => agent.name).join(', '),
    );
    assertEqual(
      'Santé détaillée des six agents disponible',
      (health.agents || []).length,
      6,
    );

    const anonymousRun = await directApi('POST', '/api/agents/validation/run/', {
      anonymous: true,
      data: { data: { pa: 120 } },
    });
    assertEqual('Exécution d’agent refusée aux anonymes', anonymousRun.status, 401);

    const runResponse = await directApi('POST', '/api/agents/validation/run/', {
      data: {
        data: {
          pa: 120,
          pv: 120,
          qb: 250,
          ptm: 100,
          uf_volume: 1500,
          uf_rate: 500,
          heparin: 1000,
        },
        use_ai: false,
      },
    });
    assertEqual('POST /api/agents/validation/run/ répond 200', runResponse.status, 200);
    const runData = apiData(runResponse.body);
    assertEqual('Agent exécuté = measurement_validation', runData.agent, 'measurement_validation');
    assertEqual('Statut d’exécution = OK', runData.status, 'OK');
    assertEqual(
      'Validation réelle = VALIDATED',
      runData.output?.validation_status,
      'VALIDATED',
    );
    check(
      'Corrélation générée côté serveur',
      Boolean(runData.correlation_id) && runData.correlation_id !== 'forced',
      runData.correlation_id,
    );

    const unknownResponse = await directApi('POST', '/api/agents/does-not-exist/run/', {
      data: { data: { pa: 120 } },
    });
    assertEqual('Agent inconnu = 404', unknownResponse.status, 404);

    test.evidence = {
      agents: agents.map((agent) => ({
        name: agent.name,
        label: agent.label,
        version: agent.version,
      })),
      health,
      validation_run: {
        agent: runData.agent,
        status: runData.status,
        validation_status: runData.output?.validation_status,
        correlation_id: runData.correlation_id,
      },
      unknown_agent_http: unknownResponse.status,
    };
    await shot('07c-agents.png', page.getByRole('heading', { level: 2, name: 'OCR image', exact: true }));
  });

  addSkipped(
    'T07B_IA_INDISPONIBLE',
    'OCR avec service IA indisponible',
    'Non exécuté : le service IA partagé est sain et l’arrêter modifierait l’environnement commun. Aucun mode d’injection d’échec non destructif n’est configuré. Aucune réponse serveur n’a été simulée.',
  );

  await runTest('T08_HISTORIQUE', 'Historique des mesures, alertes et événements', async (test) => {
    await clickRail('Historique');
    await waitForHeading('Historique');
    const history = await getHistory(100);
    const mainText = await page.locator('main').innerText();
    for (const [kind, runId] of Object.entries(state.run_ids)) {
      const matches = runMeasurements(history, runId);
      assertEqual(`Run ${kind} présent une seule fois dans l’historique`, matches.length, 1);
      assertIncludes(`Source ${kind} visible dans l’historique UI`, mainText, matches[0].source);
    }
    check('Historique contient au moins une alerte', (history.alerts || []).length >= 1, `count=${(history.alerts || []).length}`);
    const eventTypes = new Set((history.events || []).map((event) => event.event_type));
    check('Événements techniques historisés', eventTypes.size > 0, JSON.stringify([...eventTypes]));
    assertIncludes('Événement ACQUISITION/MQTT visible', await page.locator('main').innerText(), 'ACQUISITION');
    assertIncludes('Événement VALIDATION visible', await page.locator('main').innerText(), 'VALIDATION');
    check('Identifiants de mesure UUID valides', (history.measurements || []).every((m) => /^[0-9a-f-]{36}$/i.test(m.id)), 'uuid');
    check('Dates de mesure présentes', (history.measurements || []).every((m) => Boolean(m.timestamp)), 'timestamps');
    state.history_final = history;
    test.evidence = {
      counts: history.counts,
      run_ids: state.run_ids,
      measurement_ids: (history.measurements || []).slice(0, 10).map((m) => ({ id: m.id, message_id: m.message_id, source: m.source, PA: m.metrics?.PA })),
      alert_ids: (history.alerts || []).slice(0, 10).map((a) => ({ id: a.id, parameter: a.parameter, level: a.level, status: a.status })),
      event_types: [...eventTypes],
    };
    await shot('08-historique.png', page.getByRole('heading', { level: 2, name: 'Historique', exact: true }));
  });

  await runTest('T09_DASHBOARD', 'Tableau de bord et indicateurs calculés', async (test) => {
    await clickRail('Tableau de bord');
    await waitForHeading('Tableau de bord');
    const overview = await getOverview();
    const dashboard = overview.dashboard;
    const dashboardResponse = await directApi('GET', '/api/dashboard/');
    assertEqual('GET /api/dashboard/ répond 200', dashboardResponse.status, 200);
    const kpis = dashboardResponse.body?.kpis || {};
    assertEqual('Séances actives cohérentes', kpis.active_sessions, dashboard.active_sessions);
    assertEqual('Patients suivis cohérents', kpis.patients_count, dashboard.patients_count);
    assertEqual('Machines disponibles cohérentes', kpis.available_machines, dashboard.available_machines);
    assertEqual('Total machines cohérent', kpis.total_machines, dashboard.machines_total);
    check('Mesures démo comptées', dashboard.demo_measurements >= 3, `demo_measurements=${dashboard.demo_measurements}`);
    check('Série PA calculée depuis la base', Array.isArray(dashboard.demo_series), `points=${dashboard.demo_series?.length}`);
    const mainText = await page.locator('main').innerText();
    for (const label of ['Séances en cours', 'Alertes ouvertes', 'Machines disponibles', 'Mesures démo', 'Alertes démo', 'Patients suivis']) {
      assertIncludes(`KPI UI présent : ${label}`, mainText, label);
    }
    const chart = page.getByRole('img', { name: /Évolution réelle de la pression artérielle/i });
    if ((dashboard.demo_series || []).length >= 2) {
      await chart.waitFor({ timeout: 10000 });
      check('Graphique PA réel affiché', true, `points=${dashboard.demo_series.length}`);
    } else {
      await page.getByText(/Pas encore assez de mesures pour tracer une tendance/i).waitFor({ timeout: 10000 });
      check('État vide du graphique documenté', true);
    }
    const healthResponse = await directApi('GET', '/api/supervisor/health/');
    assertEqual('GET /api/supervisor/health/ répond 200', healthResponse.status, 200);
    state.dashboard = { demo: dashboard, clinical: kpis };
    test.evidence = {
      demo_dashboard: dashboard,
      clinical_kpis: kpis,
      health_status: healthResponse.body?.data?.status || healthResponse.body?.status,
    };
    await shot('09-dashboard.png', page.getByRole('heading', { level: 2, name: 'Tableau de bord', exact: true }));
  });

  await runTest('T11_PARCOURS_COMPLET', 'Parcours guidé complet, précédent/suivant et état final', async (test) => {
    await clickRail('Connexion');
    await waitForHeading('Connexion');
    check('Parcours redémarré à l’étape 1', await page.getByText('Étape 1 sur 10', { exact: false }).isVisible(), 'étape 1');
    const previous = page.getByRole('button', { name: /Précédent/ });
    check('Précédent désactivé à la première étape', await previous.isDisabled(), 'disabled');
    await shot('11-parcours-00-connexion.png', page.getByRole('heading', { level: 2, name: 'Connexion', exact: true }));

    await clickNext();
    await waitForHeading('Machines');
    assertIncludes('Étape Machines vérifiée', await page.locator('main').innerText(), 'DEMO-01');
    await clickPrevious();
    await waitForHeading('Connexion');
    check('Bouton Précédent fonctionnel', true, 'retour à Connexion');
    await clickNext();
    await waitForHeading('Machines');

    const steps = [
      ['Séance', 'DÉMONSTRATION', null],
      ['Surveillance', 'Message :', null],
      ['Télémétrie normale', 'Source : DEMO_TELEMETRY_NORMAL', 'Mesure relue en base'],
      ['Alerte critique', 'Source : DEMO_TELEMETRY_CRITICAL', null],
      ['OCR image', 'Source : DEMO_IMAGE_UPLOAD', 'Extraction OK'],
      ['Historique', 'Mesures de démonstration', null],
      ['Tableau de bord', 'Mesures démo', null],
      ['Sécurité & limites', 'Compte connecté', null],
    ];
    for (let index = 0; index < steps.length; index += 1) {
      const [heading, expectedText, optionalText] = steps[index];
      await clickNext();
      await waitForHeading(heading);
      const text = await page.locator('main').innerText();
      assertIncludesCI(`Étape ${heading} contient la preuve attendue`, text, expectedText);
      if (optionalText) assertIncludesCI(`Étape ${heading} contient ${optionalText}`, text, optionalText);
      if (heading === 'Alerte critique') {
        check('Alerte critique ou cooldown documenté', /Cooldown de 15 min actif|alerte critique|Alerte critique/i.test(text), 'texte critique');
      }
      if (heading === 'OCR image') {
        check('Valeurs OCR affichées dans l’étape', /209[,.]3|Extraction OK/.test(text), 'OCR');
      }
      const number = String(index + 2).padStart(2, '0');
      await shot(`11-parcours-${number}-${heading.toLowerCase().replace(/[^a-z0-9]+/g, '-')}.png`, page.getByRole('heading', { level: 2, name: heading, exact: true }));
    }

    const next = page.getByRole('button', { name: /Étape suivante/ });
    check('Étape suivante désactivée à la dernière étape', await next.isDisabled(), 'disabled');
    const endOverview = await getOverview();
    assertEqual('Seuils toujours identiques après le parcours', JSON.stringify(endOverview.session?.thresholds || {}), state.thresholds.start);
    assertEqual('Une seule machine DEMO-01 après le parcours', (endOverview.machines || []).filter((m) => m.machine_id === 'DEMO-01').length, 1);
    assertEqual('Toujours une seule séance active démo', (endOverview.session?.id === state.session.demo_id ? 1 : 0), 1);
    state.thresholds.end = JSON.stringify(endOverview.session?.thresholds || {});
    test.evidence = {
      steps_verified: ['Connexion', 'Machines', 'Séance', 'Surveillance', 'Télémétrie normale', 'Alerte critique', 'OCR image', 'Historique', 'Tableau de bord', 'Sécurité & limites'],
      thresholds_unchanged: state.thresholds.start === state.thresholds.end,
      final_session: endOverview.session?.id,
      final_machine_count: (endOverview.machines || []).filter((m) => m.machine_id === 'DEMO-01').length,
    };
  });

  await runTest('T11B_RESPONSIVE', 'Responsive mobile 390×844', async (test) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(700);
    const currentHeading = await page.getByRole('heading', { level: 2 }).first().innerText();
    check('Titre visible en mobile', Boolean(currentHeading), currentHeading);
    const metrics = await page.evaluate(() => ({
      innerWidth: window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      bodyScrollWidth: document.body.scrollWidth,
    }));
    check('Pas de débordement horizontal global', metrics.scrollWidth <= metrics.innerWidth + 2, JSON.stringify(metrics));
    check('Largeur mobile effective 390 px', metrics.innerWidth === 390, JSON.stringify(metrics));
    await shot('11-responsive-390x844.png', page.getByRole('heading', { level: 2 }).first());
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.waitForTimeout(500);
    test.evidence = { viewport: '390x844', metrics, heading: currentHeading };
  });

  await runTest('T04B_SURVEILLANCE_CLINIQUE', 'Page clinique de surveillance', async (test) => {
    await goto(`${WEB}/monitoring/surveillance/`);
    await page.getByRole('heading', { name: 'Surveillance', exact: true }).waitFor({ timeout: 30000 });
    await page.getByText(/Temps réel · \d+s/).waitFor({ timeout: 30000 });
    const cadenceMatch = (await page.locator('body').innerText()).match(/Temps réel · (\d+)s/);
    const cadenceSeconds = cadenceMatch ? Number(cadenceMatch[1]) : null;
    check(
      'Cadence temps réel dans la plage 5-60 s',
      cadenceSeconds !== null && cadenceSeconds >= 5 && cadenceSeconds <= 60,
      `cadence=${cadenceSeconds}s`,
    );
    const bodyText = await page.locator('body').innerText();
    for (const label of ['Sessions actives', 'Machines disponibles', 'Alertes critiques', 'Avertissements', 'Patients stables', 'Patients sous surveillance', 'Alertes actives']) {
      assertIncludes(`Composant surveillance : ${label}`, bodyText, label);
    }
    check('Flux temps réel non interrompu', !bodyText.includes('Flux interrompu'), 'temps réel');
    const liveResponse = await directApi('GET', '/api/monitoring/live/');
    assertEqual('API surveillance clinique répond 200', liveResponse.status, 200);
    const live = apiData(liveResponse.body);
    const session = (live.sessions || []).find((s) => s.machine === 'DEMO-01');
    check('Séance DEMO-01 visible en clinique', Boolean(session), JSON.stringify((live.sessions || []).map((s) => s.machine)));
    assertIncludes('Patient démo visible en clinique', session?.patient, 'DÉMONSTRATION');
    check('Aucune erreur visible sur la page clinique', (await page.locator('main [role="alert"]:visible').count()) === 0, 'alerts=0');
    test.evidence = { live_kpis: live.kpis, demo_session: session };
    await shot('12-surveillance-clinique.png', page.getByRole('heading', { name: 'Surveillance', exact: true }));
  });

  await runTest('T09B_DASHBOARD_CLINIQUE', 'Page clinique du tableau de bord et santé', async (test) => {
    await goto(`${WEB}/monitoring/dashboard/`);
    await page.getByRole('heading', { name: 'Tableau de bord', exact: true }).waitFor({ timeout: 30000 });
    await page.getByText('État de la plateforme', { exact: false }).waitFor({ timeout: 30000 });
    await page.getByText('Séances en direct', { exact: false }).waitFor({ timeout: 30000 });
    const bodyText = await page.locator('body').innerText();
    for (const label of ['Séances en cours', "Séances aujourd'hui", 'Alertes ouvertes', 'Générateurs disponibles', 'Patients suivis']) {
      assertIncludes(`KPI dashboard clinique : ${label}`, bodyText, label);
    }
    const dashboardResponse = await directApi('GET', '/api/dashboard/');
    assertEqual('API dashboard clinique répond 200', dashboardResponse.status, 200);
    const healthResponse = await directApi('GET', '/api/supervisor/health/');
    assertEqual('API santé superviseur répond 200', healthResponse.status, 200);
    const health = apiData(healthResponse.body);
    check('Contrôles de santé présents', Array.isArray(health.checks) && health.checks.length > 0, `checks=${health.checks?.length}`);
    check('Aucune erreur visible sur le dashboard clinique', (await page.locator('main [role="alert"]:visible').count()) === 0, 'alerts=0');
    test.evidence = { kpis: dashboardResponse.body?.kpis, health: health };
    await shot('13-dashboard-clinique.png', page.getByRole('heading', { name: 'Tableau de bord', exact: true }));
  });

  await runTest('T10_SECURITE', 'Sécurité, permissions, déconnexion et retour protégé', async (test) => {
    await goto(`${WEB}/demo/`);
    await waitForDemoWorkspace();
    await clickRail('Sécurité & limites');
    await waitForHeading('Sécurité & limites');
    // Le contenu de l'étape peut suivre le titre d'un tick : attendre la
    // preuve réelle (compte connecté) évite de lire le squelette précédent.
    await page.getByText('Compte connecté', { exact: false }).waitFor({ timeout: 15000 });
    const securityText = await page.locator('main').innerText();
    assertIncludes('Compte connecté affiché dans la sécurité', securityText, ADMIN_USER);
    assertIncludes('Rôle Admin affiché dans la sécurité', securityText, 'Admin');

    const probesPromise = waitForResponse('/api/monitoring/', 'GET', 30000);
    await page.getByRole('button', { name: /Exécuter les sondes d’accès|Exécuter les sondes/ }).click();
    await probesPromise;
    await page.getByText(/4\/4 sonde/).waitFor({ timeout: 30000 });
    const passRows = await page.locator('table tbody tr').filter({ hasText: 'PASS' }).count();
    assertEqual('Quatre sondes d’accès PASS', passRows, 4);
    const securityTableText = await page.locator('table').innerText();
    for (const value of ['401', '200']) assertIncludes(`Statut HTTP visible dans les sondes (${value})`, securityTableText, value);
    await shot('10-sondes-securite.png', page.getByRole('heading', { level: 2, name: 'Sécurité & limites', exact: true }));

    const anonChecks = [
      ['GET', '/api/demo/overview/', 401],
      ['POST', '/api/demo/telemetry/', 401],
      ['GET', '/api/monitoring/live/', 401],
      ['GET', '/api/monitoring/', 401],
      ['GET', '/api/dashboard/', 401],
    ];
    for (const [method, path, expected] of anonChecks) {
      const response = await directApi(method, path, {
        anonymous: true,
        data: method === 'POST' ? { scenario: 'normal' } : undefined,
      });
      assertEqual(`Anonyme ${method} ${path} = ${expected}`, response.status, expected);
    }
    const adminOverview = await directApi('GET', '/api/demo/overview/');
    assertEqual('Admin /api/demo/overview/ = 200', adminOverview.status, 200);
    const adminMonitoring = await directApi('GET', '/api/monitoring/');
    assertEqual('Admin /api/monitoring/ = 200', adminMonitoring.status, 200);

    await logoutFromDemo();
    assertEqual('Cookie session supprimé après déconnexion', await sessionCookieCount(), 0);
    const afterLogout = await directApi('GET', '/api/demo/overview/');
    assertEqual('API démo inaccessible après déconnexion', afterLogout.status, 401);
    await shot('10-deconnexion.png', page.getByRole('heading', { name: 'Connexion requise', exact: true }));

    await goto(`${WEB}/monitoring/surveillance/`);
    await page.waitForURL(/\/connexion\/?/, { timeout: 30000 });
    const protectedText = await page.locator('body').innerText();
    check('Page protégée non accessible anonyme', !protectedText.includes('Patients sous surveillance'), 'redirection /connexion');
    assertIncludes('Redirection vers la connexion', protectedText, 'Connexion');
    await shot('10-page-protegee-redirigee.png', page.getByRole('heading', { name: 'Connexion', exact: true }));

    await goto(`${WEB}/demo/`);
    await waitForLoginGate();
    await loginWithForm(TECH_USER, TECH_PASSWORD, { expectDenied: true });
    const techText = await page.locator('body').innerText();
    assertIncludes('Technicien refusé sur la démonstration', techText, 'Rôle non autorisé');
    const techOverview = await directApi('GET', '/api/demo/overview/');
    assertEqual('Technicien /api/demo/overview/ = 403', techOverview.status, 403);
    const techMonitoring = await directApi('GET', '/api/monitoring/');
    assertEqual('Technicien /api/monitoring/ = 403', techMonitoring.status, 403);
    await shot('10-technicien-refuse.png', page.getByRole('heading', { name: /Rôle non autorisé/i }));

    await goto(`${WEB}/monitoring/surveillance/`);
    await page.getByRole('heading', { name: 'Accès refusé', exact: true }).waitFor({ timeout: 30000 });
    assertIncludes('Accès refusé 403 visible', await page.locator('body').innerText(), '403');
    await shot('10-technicien-page-refusee.png', page.getByRole('heading', { name: 'Accès refusé', exact: true }));

    // La page 403 générique n'expose pas le bouton de déconnexion ; on revient
    // sur la page de refus de la démonstration, qui propose bien ce contrôle.
    await goto(`${WEB}/demo/`);
    await page.getByRole('heading', { name: /Rôle non autorisé/i }).first().waitFor({ timeout: 30000 });
    await logoutFromDemo();
    assertEqual('Session technicien supprimée', await sessionCookieCount(), 0);
    const finalAnon = await directApi('GET', '/api/demo/overview/');
    assertEqual('Accès anonyme final refusé', finalAnon.status, 401);
    await goto(`${WEB}/connexion/`);
    await page.getByRole('heading', { name: 'Connexion', exact: true }).waitFor({ timeout: 30000 });
    await shot('10-fin-anonyme.png', page.getByRole('heading', { name: 'Connexion', exact: true }));
    test.evidence = {
      probes: '4/4 PASS',
      anonymous_checks: anonChecks.map(([method, path, expected]) => ({ method, path, expected })),
      admin_access: { overview: adminOverview.status, monitoring: adminMonitoring.status },
      logout: { cookie_removed: true, overview: afterLogout.status },
      technician: { demo_denied: true, overview: techOverview.status, monitoring: techMonitoring.status },
      final_anonymous: finalAnon.status,
    };
  });

  const currentVideo = page.video();
  const videoPath = currentVideo ? await currentVideo.path().catch(() => null) : null;
  await page.close();
  await context.close();
  await browser.close();
  await anonContext.dispose();

  state.finished_at = nowIso();
  const summary = {
    total: results.length,
    pass: results.filter((test) => test.status === 'PASS').length,
    fail: results.filter((test) => test.status === 'FAIL').length,
    blocked: results.filter((test) => test.status === 'BLOCKED').length,
    skipped: results.filter((test) => test.status === 'SKIPPED').length,
  };
  state.summary = summary;
  state.console_errors = consoleErrors;
  state.page_errors = pageErrors;
  state.video_path = videoPath;
  state.results = results;
  writeJson(path.join(LOGS, 'results.json'), {
    run_tag: RUN_TAG,
    started_at: state.started_at,
    finished_at: state.finished_at,
    summary,
    tests: results,
  });
  writeJson(path.join(LOGS, 'run-state.json'), state);
  console.log(`\nRésumé : ${JSON.stringify(summary)}`);
  console.log(`Vidéo brute : ${videoPath}`);
  if (summary.fail > 0 || summary.blocked > 0) process.exitCode = 2;
}

main().catch(async (error) => {
  const message = sanitizeText(error.stack || error.message || error);
  console.error(`Erreur fatale du harness : ${message}`);
  try {
    if (context) await context.close();
    if (browser) await browser.close();
    if (anonContext) await anonContext.dispose();
  } catch {
    /* rien de plus à faire */
  }
  state.finished_at = nowIso();
  state.fatal_error = message;
  writeJson(path.join(LOGS, 'run-state.json'), state);
  writeJson(path.join(LOGS, 'results.json'), {
    run_tag: RUN_TAG,
    started_at: state.started_at,
    finished_at: state.finished_at,
    summary: {
      total: results.length,
      pass: results.filter((test) => test.status === 'PASS').length,
      fail: results.filter((test) => test.status === 'FAIL').length,
      blocked: results.filter((test) => test.status === 'BLOCKED').length,
      skipped: results.filter((test) => test.status === 'SKIPPED').length,
    },
    fatal_error: message,
    tests: results,
  });
  process.exit(1);
});
