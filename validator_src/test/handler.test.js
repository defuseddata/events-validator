const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

process.env.SCHEMA_BUCKET = 'bucket';
process.env.BQ_DATASET = 'dataset';
process.env.BQ_TABLE = 'table';

// Replace the Google clients with fakes: nothing here touches GCS or BigQuery.
const schemas = new Map();
const loaded = [];
const bqRows = [];
let loadDelay = () => Promise.resolve();

const cloudHelpersPath = require.resolve('../helpers/cloudHelpers.js');
require.cache[cloudHelpersPath] = {
  id: cloudHelpersPath,
  filename: cloudHelpersPath,
  loaded: true,
  exports: {
    BUCKET_NAME: 'bucket',
    BQ_DATASET: 'dataset',
    BQ_TABLE: 'table',
    logValidFieldsFlag: false,
    loadJsonFromGCS: async (name) => {
      loaded.push(name);
      await loadDelay(name);
      return schemas.get(name) ?? null;
    },
    logEventsToBigquery: (rows) => bqRows.push(...rows),
  },
};

const { validateEvent } = require('../index.js');

const SCHEMA = { method: { type: 'string' } };

function call(reqPath, data, query) {
  return new Promise((resolve) => {
    const res = {
      status(code) { this.code = code; return this; },
      send(body) { resolve({ code: this.code, body }); },
    };
    validateEvent({ path: reqPath, body: { data }, query }, res);
  });
}

test.beforeEach(() => {
  schemas.clear();
  loaded.length = 0;
  bqRows.length = 0;
  loadDelay = () => Promise.resolve();
});

test('default workspace reads the schema from the bucket root and writes rows without a workspace', async () => {
  schemas.set('login.json', SCHEMA);
  const r = await call('/eventsValidator', { event_name: 'login', method: 'google' });
  assert.equal(r.code, 200);
  assert.deepEqual(loaded, ['login.json']);
  assert.ok(bqRows.length > 0);
  assert.ok(bqRows.every((row) => !('workspace' in row)));
});

test('a named workspace reads its own folder and tags the rows', async () => {
  schemas.set('team-a/login.json', SCHEMA);
  const r = await call('/eventsValidator/team-a', { event_name: 'login', method: 'google' });
  assert.equal(r.code, 200);
  assert.deepEqual(loaded, ['team-a/login.json']);
  assert.ok(bqRows.every((row) => row.workspace === 'team-a'));
});

test('a schema that exists only in another workspace is not found', async () => {
  schemas.set('team-a/login.json', SCHEMA);
  const r = await call('/eventsValidator/team-b', { event_name: 'login', method: 'google' });
  assert.equal(r.code, 404);
  assert.equal(r.body.status, 'schema_not_found');
  assert.equal(bqRows.length, 0);
});

test('failed validation is logged under the workspace', async () => {
  schemas.set('team-a/login.json', SCHEMA);
  const r = await call('/eventsValidator/team-a', { event_name: 'login', method: 123 });
  assert.equal(r.code, 400);
  assert.equal(r.body.status, 'validation_failed');
  assert.equal(r.body.errorsLogged, 1);
  assert.ok(bqRows.every((row) => row.workspace === 'team-a' && row.status === 'error'));
});

test('an invalid workspace name is rejected before any schema is loaded', async () => {
  const r = await call('/eventsValidator/Bad..Name', { event_name: 'login' });
  assert.equal(r.code, 400);
  assert.equal(r.body.status, 'invalid_request');
  assert.equal(loaded.length, 0);
});

test('an event name cannot read a schema from another workspace', async () => {
  schemas.set('team-a/login.json', SCHEMA);
  for (const reqPath of ['/eventsValidator', '/eventsValidator/team-b']) {
    const r = await call(reqPath, { event_name: 'team-a/login', method: 'x' });
    assert.equal(r.code, 400, reqPath);
  }
  assert.equal(loaded.length, 0);
});

test('concurrent requests do not see each other\'s validation errors', async () => {
  schemas.set('login.json', SCHEMA);
  // Request A (invalid) finishes loading its schema first, then B (valid).
  const order = [];
  loadDelay = () => new Promise((resolve) => order.push(resolve));
  const a = call('/eventsValidator', { event_name: 'login', method: 123 });
  const b = call('/eventsValidator', { event_name: 'login', method: 'google' });
  await new Promise((resolve) => setImmediate(resolve));
  order[0]();
  await a;
  order[1]();
  const [ra, rb] = [await a, await b];
  assert.equal(ra.code, 400);
  assert.equal(rb.code, 200, 'the valid event must not inherit the other request\'s errors');
  const errorRows = bqRows.filter((row) => row.status === 'error');
  assert.equal(errorRows.length, 1);
});

test('dry run: validates against the real schema but writes nothing to BigQuery', async () => {
  schemas.set('login.json', SCHEMA);
  const ok = await call('/eventsValidator', { event_name: 'login', method: 'google' }, { dry_run: 'true' });
  assert.equal(ok.code, 200);
  assert.equal(ok.body.dry_run, true);
  assert.equal(ok.body.workspace, 'default');
  assert.ok(ok.body.wouldLog > 0);
  const bad = await call('/eventsValidator', { event_name: 'login', method: 123 }, { dry_run: '1' });
  assert.equal(bad.code, 400);
  assert.equal(bad.body.status, 'validation_failed');
  assert.ok(bad.body.wouldLog > 0);
  assert.equal(bqRows.length, 0, 'a dry run must not log anything');
});

test('dry run: a missing schema is reported with the workspace that was searched', async () => {
  const r = await call('/eventsValidator/team-a', { event_name: 'nope' }, { dry_run: 'true' });
  assert.equal(r.code, 404);
  assert.equal(r.body.dry_run, true);
  assert.equal(r.body.workspace, 'team-a');
});

test('dry run: request errors have the dry-run shape too', async () => {
  const shape = (r) => Object.keys(r.body).sort().join(',');
  const badWs = await call('/eventsValidator/Bad_WS', { event_name: 'login' }, { dry_run: 'true' });
  assert.equal(badWs.code, 400);
  assert.equal(badWs.body.status, 'invalid_request');
  assert.equal(badWs.body.dry_run, true);
  assert.equal(badWs.body.workspace, null, 'no valid workspace was named');
  assert.equal(badWs.body.wouldLog, 0);
  const badName = await call('/eventsValidator/team-a', { event_name: '../x' }, { dry_run: 'true' });
  assert.equal(badName.code, 400);
  assert.equal(badName.body.workspace, 'team-a');
  const noName = await call('/eventsValidator', { other: 1 }, { dry_run: '1' });
  assert.equal(noName.code, 400);
  assert.equal(noName.body.workspace, 'default');
  for (const r of [badWs, badName, noName]) assert.equal(shape(r), 'dry_run,message,status,workspace,wouldLog');
  assert.equal(loaded.length, 0, 'no schema is loaded for a rejected request');
});

test('a wrong path is reported before any problem with the body', async () => {
  const r = await call('/wrong-path', { other: 1 });
  assert.equal(r.code, 400);
  assert.match(r.body.message, /Unknown path/);
  assert.equal(loaded.length, 0);
});

test('without dry_run, request errors keep the plain shape', async () => {
  const r = await call('/eventsValidator/Bad_WS', { event_name: 'login' });
  assert.equal(r.code, 400);
  assert.deepEqual(Object.keys(r.body).sort(), ['message', 'status']);
});

test('without dry_run (or with another value) events are logged as usual', async () => {
  schemas.set('login.json', SCHEMA);
  for (const query of [undefined, {}, { dry_run: 'false' }, { dry_run: 'yes' }, { dry_run: '' }]) {
    bqRows.length = 0;
    const r = await call('/eventsValidator', { event_name: 'login', method: 'google' }, query);
    assert.equal(r.code, 200, JSON.stringify(query));
    assert.equal(r.body.dry_run, undefined);
    assert.ok(bqRows.length > 0, JSON.stringify(query));
  }
});
