import fs from 'node:fs/promises';
import { chromium } from '@playwright/test';

const base = 'http://127.0.0.1:4173';
const out = '/output';
const revision = process.env.TV5_QA_REVISION ?? 'working-tree-candidate';
const tree = process.env.TV5_QA_TREE ?? 'pending-commit';
const main = process.env.TV5_QA_MAIN ?? '7bc13cc8c97a98d628be963cacaf6650329d5a4d';
const accountA = { id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', login_name: 'visual-client-one', role: 'CLIENT' };
const accountB = { id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', login_name: 'visual-client-two', role: 'CLIENT' };
const listingId = '11111111-1111-4111-8111-111111111111';
const jobA = '33333333-3333-4333-8333-333333333361';
const jobFailed = '33333333-3333-4333-8333-333333333362';
const jobB = '33333333-3333-4333-8333-333333333371';
const artifactIds = { result: '44444444-4444-4444-8444-444444444441', attempt: '44444444-4444-4444-8444-444444444442', worker: '44444444-4444-4444-8444-444444444443', key: '44444444-4444-4444-8444-444444444444' };
const completedAt = '2026-12-01T10:03:00.000000Z';
const makeJob = (id, status, failureReason = null) => ({
  id, listing_id: listingId, worker_id: artifactIds.worker, gpu_count: 1, duration_seconds: 3600,
  status, failure_reason: failureReason, submitted_at: '2026-12-01T09:00:00.000000Z',
  started_at: '2026-12-01T09:01:00.000000Z', terminal_at: completedAt,
});
const jobsA = [makeJob(jobA, 'COMPLETED'), makeJob(jobFailed, 'FAILED', 'WORKER_FAULT')];
const jobsB = [makeJob(jobB, 'COMPLETED')];
const viewports = [
  { width: 1440, height: 900 }, { width: 1280, height: 800 }, { width: 768, height: 1024 },
  { width: 390, height: 844 }, { width: 360, height: 800 }, { width: 681, height: 900 }, { width: 700, height: 900 },
];
const screens = [
  { name: 'client-dashboard', hash: '#/' },
  { name: 'my-jobs', hash: '#/jobs' },
  { name: 'job-details', hash: `#/jobs/${jobA}` },
  { name: 'job-history', hash: '#/history' },
];
let mode = 'normal';
let pendingOrder = 0;
const disputeCounts = new Map();
const tokens = new Map();
const disputeAudit = [];
const requestFailures = [];
const pageErrors = [];
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const json = (route, status, body) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
const ownerForRequest = (request) => tokens.get(request.headers().authorization?.replace(/^Bearer /, '')) ?? accountA;
const jobsForOwner = (owner) => owner.id === accountA.id ? jobsA : jobsB;
const dispute = (jobId, current, reason) => ({
  id: '55555555-5555-4555-8555-555555555551', job_id: jobId,
  status: current ? 'RESOLVED' : 'OPEN', decision: current ? 'UPHELD' : null,
  reason, filed_at: '2026-12-01T10:02:00.000000Z',
  resolved_at: current ? '2026-12-01T12:00:00.000000Z' : null,
  decision_reason: current ? 'Synthetic review fixture' : null,
});

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: viewports[0], deviceScaleFactor: 1 });
const page = await context.newPage();
page.on('pageerror', (error) => pageErrors.push(String(error)));
page.on('requestfailed', (request) => requestFailures.push({ url: request.url(), error: request.failure()?.errorText }));
await page.route('http://localhost:8000/api/v1/**', async (route) => {
  const request = route.request();
  const url = new URL(request.url());
  const path = url.pathname;
  const method = request.method();
  if (path === '/api/v1/auth/login' && method === 'POST') {
    const login = request.postDataJSON().login_name;
    const user = login === accountB.login_name ? accountB : accountA;
    const token = `visual-session-${login}`;
    tokens.set(token, user);
    return json(route, 200, { access_token: token, token_type: 'Bearer', expires_in: 900, user });
  }
  if (path === '/api/v1/auth/me' && method === 'GET') return json(route, 200, ownerForRequest(request));
  if (path === '/api/v1/auth/logout' && method === 'POST') return route.fulfill({ status: 204, body: '' });
  if (path === '/api/v1/gpu-listings' && method === 'GET') return json(route, 200, { items: [], next_cursor: null });
  if (path === '/api/v1/jobs' && method === 'GET') {
    if (mode === 'loading') await sleep(1000);
    if (mode === 'error') return json(route, 503, { error: { code: 'DEPENDENCY_UNAVAILABLE', message: 'private mock detail omitted' } });
    const owner = ownerForRequest(request);
    let items = mode === 'empty' ? [] : jobsForOwner(owner);
    const status = url.searchParams.get('status');
    if (status) items = items.filter((item) => item.status === status);
    return json(route, 200, { items, next_cursor: null });
  }
  const disputeMatch = /^\/api\/v1\/jobs\/([0-9a-f-]+)\/dispute$/.exec(path);
  if (disputeMatch && method === 'GET') {
    const owner = ownerForRequest(request);
    disputeAudit.push({ owner: owner.login_name, jobId: disputeMatch[1], authPresent: Boolean(request.headers().authorization) });
    if (owner.id !== accountA.id || mode === 'not-found') {
      return json(route, 404, { error: { code: 'DISPUTE_NOT_FOUND', message: 'mock not found' } });
    }
    const key = `${owner.id}:${disputeMatch[1]}`;
    const call = (disputeCounts.get(key) ?? 0) + 1;
    disputeCounts.set(key, call);
    if (mode === 'pending') {
      pendingOrder += 1;
      const order = pendingOrder;
      await sleep(order === 1 ? 900 : 80);
      try {
        return json(route, 200, dispute(disputeMatch[1], order !== 1, order === 1 ? 'Stale pending result' : 'Current pending result'));
      } catch {
        return;
      }
    }
    const current = call > 1;
    return json(route, 200, dispute(disputeMatch[1], current, current ? 'Synthetic provider evidence reviewed' : 'Synthetic capacity dispute'));
  }
  const signedMatch = /^\/api\/v1\/jobs\/([0-9a-f-]+)\/signed-result$/.exec(path);
  if (signedMatch && method === 'GET') {
    return json(route, 200, {
      verified: true, accepted_at: completedAt, signature: `${'a'.repeat(85)}A`, signature_encoding: 'base64url-no-padding',
      payload: { schema_version: '1', result_id: artifactIds.result, job_id: signedMatch[1], attempt_id: artifactIds.attempt,
        worker_id: artifactIds.worker, listing_id: listingId, outcome: 'SUCCESS', failure_reason: null,
        result_digest: `sha256:${'a'.repeat(64)}`, finished_at: completedAt, key_id: artifactIds.key },
    });
  }
  const jobMatch = /^\/api\/v1\/jobs\/([0-9a-f-]+)$/.exec(path);
  if (jobMatch && method === 'GET') {
    const owner = ownerForRequest(request);
    const selected = jobsForOwner(owner).find((item) => item.id === jobMatch[1]);
    if (!selected) return json(route, 404, { error: { code: 'JOB_NOT_FOUND' } });
    return json(route, 200, selected);
  }
  return json(route, 404, { error: { code: 'NOT_FOUND' } });
});

await page.goto(`${base}/#/`);
await page.getByLabel('Tên đăng nhập').fill(accountA.login_name);
await page.getByLabel('Mật khẩu').fill('visual-only-password');
await page.getByRole('button', { name: 'Đăng nhập' }).click();
await page.getByRole('heading', { name: 'Client Dashboard' }).waitFor();
const browserName = await page.evaluate(() => navigator.userAgent);
const layout = [];
for (const viewport of viewports) {
  await page.setViewportSize(viewport);
  for (const screen of screens) {
    await page.evaluate((hash) => { window.location.hash = hash; }, screen.hash);
    if (screen.name === 'job-details') await page.getByRole('heading', { name: 'Job details' }).waitFor();
    else if (screen.name === 'job-history') await page.getByRole('heading', { name: 'Job History' }).waitFor();
    else if (screen.name === 'my-jobs') await page.getByRole('heading', { name: 'My Jobs' }).waitFor();
    else await page.getByRole('heading', { name: 'Client Dashboard' }).waitFor();
    await page.waitForTimeout(150);
    const metrics = await page.evaluate(() => ({
      viewport: { width: innerWidth, height: innerHeight },
      document: { width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight },
      bodyWidth: document.body.scrollWidth,
    }));
    layout.push({ screen: screen.name, ...metrics, horizontalOverflow: metrics.document.width > viewport.width || metrics.bodyWidth > viewport.width });
    await page.screenshot({ path: `${out}/${screen.name}-${viewport.width}x${viewport.height}.png`, fullPage: true });
  }
}

await page.setViewportSize(viewports[0]);
await page.evaluate((hash) => { window.location.hash = hash; }, '#/history');
const firstRow = page.locator('.job-history__list li').first();
await firstRow.getByRole('button', { name: 'Check dispute status' }).click();
await page.getByText(/Persisted dispute record/).waitFor();
const panelId = `job-dispute-${jobA}`;
const panelStateOpen = await page.evaluate((id) => {
  const panel = document.getElementById(id);
  const button = document.querySelector(`[aria-controls="${id}"]`);
  const row = panel?.closest('li');
  const identity = row?.querySelector('.job-history__identity');
  const toggle = row?.querySelector('.job-history__dispute > button');
  return {
    ariaExpanded: button?.getAttribute('aria-expanded'), hidden: panel?.hasAttribute('hidden'),
    statusAnnouncements: panel?.querySelectorAll('[role="status"]').length,
    identityTop: identity?.getBoundingClientRect().top, toggleTop: toggle?.getBoundingClientRect().top,
  };
}, panelId);
if (panelStateOpen.ariaExpanded !== 'true' || panelStateOpen.hidden !== false || panelStateOpen.statusAnnouncements !== 1) throw new Error('Expanded panel accessibility/visibility state mismatch');
if (Math.abs(panelStateOpen.identityTop - panelStateOpen.toggleTop) > 2) throw new Error('Expanded desktop row content is not top aligned');
await page.screenshot({ path: `${out}/job-history-dispute-open-1440x900.png`, fullPage: true });
const focusSequence = [];
await page.locator('body').click({ position: { x: 4, y: 4 } });
for (let i = 0; i < 28; i += 1) {
  await page.keyboard.press('Tab');
  const focus = await page.evaluate(() => ({
    tag: document.activeElement?.tagName, text: (document.activeElement?.textContent ?? '').trim().replace(/\s+/g, ' ').slice(0, 70),
    label: document.activeElement?.getAttribute('aria-label'),
    visibleRing: document.activeElement ? getComputedStyle(document.activeElement).outlineStyle !== 'none' : false,
  }));
  focusSequence.push(focus);
  if (focus.text === 'Hide dispute status') break;
}
await page.getByRole('button', { name: 'Refresh dispute status' }).click();
await page.getByText('Synthetic provider evidence reviewed').waitFor();
await page.screenshot({ path: `${out}/job-history-dispute-refreshed-1440x900.png`, fullPage: true });
await page.getByRole('button', { name: 'Hide dispute status' }).click();
if (await page.locator(`#${panelId}`).isVisible()) throw new Error('Collapse did not hide the dispute panel');
await firstRow.getByRole('button', { name: 'Check dispute status' }).click();
await page.getByText(/Persisted dispute record/).waitFor();
if (disputeAudit.filter((entry) => entry.jobId === jobA).length !== 3) throw new Error('Unexpected duplicate dispute request count before pending flow');

// Exercise an actual browser request abort/reopen race; the deterministic RTL test separately asserts AbortSignal.aborted.
await page.getByRole('button', { name: 'Hide dispute status' }).click();
mode = 'pending';
pendingOrder = 0;
const beforePending = disputeAudit.length;
await firstRow.getByRole('button', { name: 'Check dispute status' }).click();
for (let attempt = 0; attempt < 50 && disputeAudit.length < beforePending + 1; attempt += 1) await sleep(10);
await page.waitForTimeout(30);
await page.getByRole('button', { name: 'Hide dispute status' }).click();
await firstRow.getByRole('button', { name: 'Check dispute status' }).click();
await page.getByText('Current pending result').waitFor();
await page.waitForTimeout(950);
if (await page.getByText('Stale pending result').count()) throw new Error('Late response replaced the reopened dispute result');
if (disputeAudit.length !== beforePending + 2) throw new Error('Pending reopen did not issue exactly one replacement request');
const pendingState = await page.evaluate((id) => ({
  expanded: document.querySelector(`[aria-controls="${id}"]`)?.getAttribute('aria-expanded'),
  hidden: document.getElementById(id)?.hasAttribute('hidden'),
}), panelId);

const expandedLayout = [];
for (const viewport of viewports) {
  await page.setViewportSize(viewport);
  await page.waitForTimeout(100);
  const state = await page.evaluate((id) => ({
    width: innerWidth, documentWidth: document.documentElement.scrollWidth, bodyWidth: document.body.scrollWidth,
    ariaExpanded: document.querySelector(`[aria-controls="${id}"]`)?.getAttribute('aria-expanded'),
    panelHidden: document.getElementById(id)?.hasAttribute('hidden'),
  }), panelId);
  expandedLayout.push({ ...state, horizontalOverflow: state.documentWidth > viewport.width || state.bodyWidth > viewport.width });
  await page.screenshot({ path: `${out}/job-history-dispute-expanded-${viewport.width}x${viewport.height}.png`, fullPage: true });
}

await page.getByRole('button', { name: 'Đăng xuất' }).click();
await page.getByLabel('Tên đăng nhập').waitFor();
await page.getByLabel('Tên đăng nhập').fill(accountB.login_name);
await page.getByLabel('Mật khẩu').fill('visual-only-password');
await page.getByRole('button', { name: 'Đăng nhập' }).click();
await page.getByRole('button', { name: 'Đăng xuất' }).waitFor();
await page.evaluate((hash) => { window.location.hash = hash; }, '#/history');
await page.getByText(jobB).waitFor();
if (await page.getByText(jobA).count()) throw new Error('Owner isolation failed: prior Client Job remained visible');
mode = 'not-found';
await page.getByRole('button', { name: 'Check dispute status' }).click();
await page.getByText('No visible dispute record exists for this Job.').waitFor();
await page.screenshot({ path: `${out}/job-history-client-two-not-found-1440x900.png`, fullPage: true });
await page.getByRole('button', { name: 'Refresh dispute status' }).click();
await page.getByText('No visible dispute record exists for this Job.').waitFor();

const dashboardStates = [];
for (const [state, expected, filename] of [
  ['loading', 'Loading your Jobs…', 'loading'],
  ['empty', 'No Jobs are available in this view yet.', 'empty'],
  ['error', null, 'error'],
]) {
  mode = state;
  await page.evaluate((hash) => { window.location.hash = hash; }, '#/history');
  await page.getByRole('heading', { name: 'Job History' }).waitFor();
  await page.evaluate((hash) => { window.location.hash = hash; }, '#/');
  if (expected) await page.getByText(expected).waitFor(); else await page.getByRole('alert').waitFor();
  await page.screenshot({ path: `${out}/client-dashboard-${filename}-1440x900.png`, fullPage: true });
  dashboardStates.push(state);
  if (state === 'loading') await sleep(1200);
}

const manifest = {
  revision, tree, baseMain: main,
  browser: browserName,
  data: 'Synthetic deterministic Client accounts, Jobs and dispute projections through Playwright route mocks; no live customer data or native backend acceptance.',
  viewports, screens: screens.map(({ name }) => name), layout, expandedLayout,
  panelStateOpen, pendingState, focusSequence, dashboardStates,
  ownerIsolation: { secondClient: accountB.login_name, visibleJob: jobB, priorOwnerJobHidden: true, disputeAudit },
  requestFailures, pageErrors,
};
await fs.writeFile(`${out}/manifest.json`, JSON.stringify(manifest, null, 2));
await browser.close();
const overflow = [...layout, ...expandedLayout].filter((entry) => entry.horizontalOverflow);
if (overflow.length) throw new Error(`Horizontal overflow: ${JSON.stringify(overflow)}`);
if (pageErrors.length) throw new Error(`Browser page errors: ${JSON.stringify(pageErrors)}`);
console.log(JSON.stringify({ screenshots: layout.length + expandedLayout.length + 6, overflow, panelStateOpen, pendingState, focusCount: focusSequence.length, ownerIsolation: manifest.ownerIsolation, requestFailures, pageErrors, manifest: `${out}/manifest.json` }, null, 2));
