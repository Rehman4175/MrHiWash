import assert from 'node:assert/strict';
import { strToU8, zipSync } from 'fflate';
import worker from './worker.js';

const vars = {
  WASHCALL_DRY_RUN: 'true',
  WASHCALL_SCHEDULE_MINUTES: '20',
  WASHCALL_LAST_AUTO_DISPATCH: '',
};
let dispatchCount = 0;
let activeRun = false;
let activeCountRun = false;
let canceledIds = [];

const logZip = new Uint8Array(zipSync({ '0_reset.txt': strToU8('2026-11-30T12:00:00Z ##[group]Run python\n2026-11-30T12:00:00Z [command]/usr/bin/git config --local --unset-all extraheader\n2026-11-30T12:00:00Z [12:00:00] "CONFIG_READY dry_run=%s max_devices=%s speed=%s"\n2026-11-30T12:00:00Z Node.js 20 is deprecated\n2026-11-30T12:00:01Z [12:00:01] STATUS Manual run: starting...\n2026-11-30T12:00:02Z [12:00:02] Chrome ready.\n2026-11-30T12:00:03Z [12:00:03] FAULTED_COUNT 14 total=3207 running=340 free=1733 offline=1118 online=2 source=body\n2026-11-30T12:00:04Z Cleaning up orphan processes\n') }));

globalThis.fetch = async (url, options = {}) => {
  const target = String(url);
  const method = options.method || 'GET';
  const body = options.body ? JSON.parse(options.body) : {};

  if (target.includes('/logs')) {
    if (target.includes('/999')) {
      return new Response(JSON.stringify({ message: 'Not Found' }), { status: 404 });
    }
    return new Response(logZip, { status: 200, headers: { 'Content-Type': 'application/zip' } });
  }
  if (target.includes('/actions/variables/')) {
    const name = target.split('/actions/variables/')[1].split('?')[0];
    if (method === 'GET') {
      if (!(name in vars)) return new Response(JSON.stringify({ message: 'Not Found' }), { status: 404 });
      return new Response(JSON.stringify({ name, value: vars[name] }), { status: 200 });
    }
    if (method === 'PATCH') {
      vars[name] = String(body.value ?? '');
      return new Response('{}', { status: 200 });
    }
    if (method === 'DELETE') {
      delete vars[name];
      return new Response(null, { status: 204 });
    }
  }
  if (target.includes('/actions/variables') && method === 'POST') {
    vars[body.name] = String(body.value ?? '');
    return new Response('{}', { status: 200 });
  }
  if (target.includes('/dispatches') && method === 'POST') {
    dispatchCount += 1;
    return new Response('{}', { status: 200 });
  }
  if (target.includes('/cancel') && method === 'POST') {
    const id = target.split('/runs/')[1].split('/')[0];
    canceledIds.push(id);
    return new Response('{}', { status: 200 });
  }
  if (target.includes('/runs')) {
    const runs = [{ id: 42, status: 'completed', conclusion: 'success', display_title: 'count | dry=true', created_at: new Date().toISOString(), html_url: 'https://example/run' }];
    if (activeCountRun) {
      runs.unshift({ id: 44, status: 'in_progress', conclusion: null, display_title: 'count | dry=true', created_at: new Date().toISOString(), html_url: 'https://example/run' });
    }
    if (activeRun) {
      runs.unshift({ id: 43, status: 'in_progress', conclusion: null, display_title: 'manual | dry=false', created_at: new Date().toISOString(), html_url: 'https://example/run' });
    }
    return new Response(JSON.stringify({ workflow_runs: runs }), { status: 200 });
  }
  return new Response('{}', { status: 200 });
};

const env = { GITHUB_TOKEN: 'TEST', GITHUB_REPO: 'Rehman4175/MrHiWash', WORKFLOW_FILE: 'washcall.yml', REF: 'main' };

async function call(path, options) {
  const res = await worker.fetch(new Request('https://worker.example' + path, options), env);
  const text = await res.text();
  return { status: res.status, data: JSON.parse(text) };
}
const post = (body) => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

assert.equal((await call('/api/health')).data.ok, true);
const startResult = await call('/api/start', post({ mode: 'manual', dry_run: 'false', max_devices: '1' }));
assert.equal(startResult.data.dry_run, false);
assert.equal(startResult.data.speed, 'fast');
assert.equal((await call('/api/status')).data.runs.length, 1);
activeRun = true;
const statusWithReset = await call('/api/status');
assert.equal(statusWithReset.data.runs[0].kind, 'reset');
assert.equal(statusWithReset.data.active_reset, 43);
assert.equal(statusWithReset.data.active_count, null);
const blockedStart = await call('/api/start', post({ mode: 'manual', dry_run: 'false' }));
assert.equal(blockedStart.status, 409);
assert.equal(blockedStart.data.ok, false);
activeRun = false;
activeCountRun = true;
const statusWithCount = await call('/api/status');
assert.equal(statusWithCount.data.runs[0].kind, 'count');
assert.equal(statusWithCount.data.active_reset, null);
assert.equal(statusWithCount.data.active_count, 44);
const startDuringCount = await call('/api/start', post({ mode: 'manual', dry_run: 'true' }));
assert.equal(startDuringCount.status, 200);
assert.equal(startDuringCount.data.ok, true, 'count job must not block a reset run');
activeCountRun = false;
assert.equal((await call('/api/auto', post({ dry_run: false }))).data.dry_run, 'false');
assert.equal(vars.WASHCALL_DRY_RUN, 'false');
assert.equal((await call('/api/schedule', post({ minutes: 60 }))).data.minutes, 60);
assert.equal(vars.WASHCALL_SCHEDULE_MINUTES, '60');
const cleanLog = (await call('/api/log?run_id=42')).data.lines;
assert.equal(cleanLog.length, 3, 'runner setup and cleanup lines must be filtered out');
assert.ok(cleanLog.every(line => !line.includes('##[') && !line.includes('Node.js') && !line.includes('git config')));
assert.ok(cleanLog.some(line => line.includes('FAULTED_COUNT 14')));
assert.ok(cleanLog.every(line => /^\[\d{2}:\d{2}:\d{2}\] /.test(line)), 'original run times must be kept');
assert.ok(cleanLog.every(line => !line.includes('%s')), 'source-code echo lines must be filtered out');
const pendingLog = await call('/api/log?run_id=999');
assert.equal(pendingLog.data.ok, true);
assert.deepEqual(pendingLog.data.lines, []);
const cancelResult = await call('/api/cancel', post({}));
assert.equal(cancelResult.data.ok, true);
assert.equal(cancelResult.data.cancelled, false);

vars.WASHCALL_LAST_AUTO_DISPATCH = '';
let scheduledPromises = [];
worker.scheduled({}, env, { waitUntil: (p) => { scheduledPromises.push(p); } });
await Promise.all(scheduledPromises);
assert.equal(dispatchCount, 4, 'manual, manual-during-count, scheduled auto and count refresh should dispatch');
assert.ok(vars.WASHCALL_LAST_AUTO_DISPATCH);
assert.ok(vars.WASHCALL_LAST_COUNT_REFRESH);

scheduledPromises = [];
worker.scheduled({}, env, { waitUntil: (p) => { scheduledPromises.push(p); } });
await Promise.all(scheduledPromises);
assert.equal(dispatchCount, 4, 'scheduled dispatches should skip before their intervals');

const countDispatch = await call('/api/count', post({}));
assert.equal(countDispatch.data.ok, true);
assert.ok(vars.WASHCALL_COUNT_STARTED);
const duplicateCount = await call('/api/count', post({}));
assert.equal(duplicateCount.data.pending, true);
assert.equal(dispatchCount, 4, 'duplicate count refresh should not dispatch');
const countResult = await call('/api/count');
assert.equal(vars.WASHCALL_COUNT_STARTED, undefined);
assert.equal(vars.WASHCALL_COUNT_RUN_ID, '42');
assert.equal(countResult.data.count, 14);
assert.equal(countResult.data.total, 3207);
assert.equal(countResult.data.running, 340);
assert.equal(countResult.data.pending, false);
const syncCount = await call('/api/count?sync=1');
assert.equal(syncCount.data.ok, true);
assert.equal(syncCount.data.count, 14);

activeRun = true;
activeCountRun = true;
canceledIds = [];
const cancelReset = await call('/api/cancel?kind=reset', post({}));
assert.equal(cancelReset.data.run_id, 43);
assert.equal(cancelReset.data.kind, 'reset');
const cancelCount = await call('/api/cancel?kind=count', post({}));
assert.equal(cancelCount.data.run_id, 44);
assert.equal(cancelCount.data.kind, 'count');
const cancelAll = await call('/api/cancel', post({}));
assert.equal(cancelAll.data.run_id, 43, 'all should prefer the reset run');
activeRun = false;
activeCountRun = false;

const html = await (await worker.fetch(new Request('https://worker.example/'), env)).text();
assert.ok(html.includes('<title>WashCall Control - Online</title>'));
assert.ok(html.includes('LIVE STATUS'));
assert.ok(html.includes('LIVE FAULTED COUNT'));
assert.ok(html.includes('REFRESH COUNT'));
assert.ok(html.includes('id="faultedCount"'));
assert.ok(html.includes('START MANUAL'));
assert.ok(html.includes('START AUTO'));
assert.ok(html.includes('STOP / CANCEL'));
assert.ok(html.includes('TERMINAL'));
assert.ok(html.includes('id="btnRunTerminal"'));
assert.ok(html.includes('id="btnCountTerminal"'));
assert.ok(html.includes('id="countLog"'));
assert.ok(html.includes('1 hour'));
assert.ok(html.includes('SAVE INTERVAL'));
assert.ok(html.includes('Fast mode'));
assert.ok(html.includes('Max devices (0 = all)'));
assert.ok(html.includes('id="max" type="number" min="0" value="0"'));
assert.ok(html.includes('id="dry" type="checkbox" checked'));
const favicon = await worker.fetch(new Request('https://worker.example/favicon.ico'), env);
assert.equal(favicon.status, 204);

console.log('WORKER_SCHEDULE_TERMINAL_TEST_OK', dispatchCount);
