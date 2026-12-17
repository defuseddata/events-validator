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

async function withAlias(value, fn) {
  const before = process.env.DEFAULT_WORKSPACE_TARGET;
  if (value === undefined) delete process.env.DEFAULT_WORKSPACE_TARGET;
  else process.env.DEFAULT_WORKSPACE_TARGET = value;
  try {
    await fn();
  } finally {
    if (before === undefined) delete process.env.DEFAULT_WORKSPACE_TARGET;
    else process.env.DEFAULT_WORKSPACE_TARGET = before;
  }
}

test('alias: default requests are served from the target workspace and rows are tagged with it', async () => {
  schemas.set('team-a/login.json', SCHEMA);
  await withAlias('team-a', async () => {
    for (const reqPath of ['/eventsValidator', '/eventsValidator/default']) {
      loaded.length = 0;
      bqRows.length = 0;
      const r = await call(reqPath, { event_name: 'login', method: 'google' });
      assert.equal(r.code, 200, reqPath);
      assert.deepEqual(loaded, ['team-a/login.json'], reqPath);
      assert.ok(bqRows.length > 0 && bqRows.every((row) => row.workspace === 'team-a'), reqPath);
    }
  });
});

test('alias: the bucket root is not read while an alias is set', async () => {
  schemas.set('login.json', SCHEMA);
  await withAlias('team-a', async () => {
    const r = await call('/eventsValidator', { event_name: 'login', method: 'google' });
    assert.equal(r.code, 404);
    assert.deepEqual(loaded, ['team-a/login.json']);
  });
});

test('alias: other workspaces are unaffected', async () => {
  schemas.set('team-b/login.json', SCHEMA);
  await withAlias('team-a', async () => {
    const r = await call('/eventsValidator/team-b', { event_name: 'login', method: 'google' });
    assert.equal(r.code, 200);
    assert.deepEqual(loaded, ['team-b/login.json']);
    assert.ok(bqRows.every((row) => row.workspace === 'team-b'));
  });
});

test('alias: no alias (unset or empty) keeps the bucket root', async () => {
  schemas.set('login.json', SCHEMA);
  for (const value of [undefined, '']) {
    loaded.length = 0;
    await withAlias(value, async () => {
      const r = await call('/eventsValidator', { event_name: 'login', method: 'google' });
      assert.equal(r.code, 200);
      assert.deepEqual(loaded, ['login.json']);
    });
  }
});

test('alias: an invalid value fails loudly and loads nothing', async () => {
  schemas.set('login.json', SCHEMA);
  for (const value of ['default', 'Demo B']) {
    loaded.length = 0;
    await withAlias(value, async () => {
      const r = await call('/eventsValidator', { event_name: 'login', method: 'google' });
      assert.equal(r.code, 500, value);
      assert.equal(r.body.status, 'misconfigured');
      assert.equal(loaded.length, 0);
      assert.equal(bqRows.length, 0);
    });
  }
});

test('alias: an event name still cannot reach into another workspace', async () => {
  schemas.set('team-a/login.json', SCHEMA);
  await withAlias('team-a', async () => {
    const r = await call('/eventsValidator', { event_name: 'team-a/login', method: 'x' });
    assert.equal(r.code, 400);
    assert.equal(loaded.length, 0);
  });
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

test('dry run reports the workspace that served the request, also through the alias', async () => {
  schemas.set('team-a/login.json', SCHEMA);
  await withAlias('team-a', async () => {
    const r = await call('/eventsValidator', { event_name: 'login', method: 'google' }, { dry_run: 'true' });
    assert.equal(r.code, 200);
    assert.equal(r.body.workspace, 'team-a');
    assert.deepEqual(loaded, ['team-a/login.json']);
    assert.equal(bqRows.length, 0);
  });
});

test('dry run: a missing schema is reported with the workspace that was searched', async () => {
  const r = await call('/eventsValidator/team-a', { event_name: 'nope' }, { dry_run: 'true' });
  assert.equal(r.code, 404);
  assert.equal(r.body.dry_run, true);
  assert.equal(r.body.workspace, 'team-a');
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
