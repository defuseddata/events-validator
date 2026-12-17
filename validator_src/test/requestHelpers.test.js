const test = require('node:test');
const assert = require('node:assert/strict');
const { getDefaultAlias, getWorkspace, isDryRun, isSafeEventName, schemaObjectPath, tagWorkspace } = require('../helpers/requestHelpers.js');

test('no workspace segment means the default workspace', () => {
  for (const path of ['/eventsValidator', '/eventsValidator/', '/', '', '/anything']) {
    assert.deepEqual(getWorkspace({ path }), { workspace: 'default', error: null }, path);
  }
  assert.equal(getWorkspace({}).workspace, 'default');
});

test('workspace is the segment after eventsValidator', () => {
  assert.equal(getWorkspace({ path: '/eventsValidator/team-a' }).workspace, 'team-a');
  assert.equal(getWorkspace({ path: '/eventsValidator/team-a/' }).workspace, 'team-a');
  assert.equal(getWorkspace({ path: '/eventsValidator/demo-a_2' }).workspace, 'demo-a_2');
  assert.equal(getWorkspace({ path: '/v1/eventsValidator/team-b' }).workspace, 'team-b');
});

test('bad workspace names are rejected', () => {
  for (const name of ['Demo', '-x', '_x', 'a b', 'a.b', '..', '%2e%2e', 'x'.repeat(64)]) {
    const r = getWorkspace({ path: `/eventsValidator/${name}` });
    assert.equal(r.workspace, null, name);
    assert.ok(r.error, name);
  }
  assert.ok(getWorkspace({ path: '/eventsValidator/a/b' }).error);
});

test('event names cannot reach into another workspace or climb up', () => {
  for (const ok of ['purchase', 'add_to_cart', 'Page Summary', 'a.b']) assert.equal(isSafeEventName(ok), true, ok);
  for (const bad of ['team-a/purchase', '../x', '..', '.hidden', 'a\\b', 'a\nb', '', 'x'.repeat(201), 123, null, undefined, {}]) {
    assert.equal(isSafeEventName(bad), false, String(bad));
  }
});

test('schema object path: default keeps the bucket root, others get a folder', () => {
  assert.equal(schemaObjectPath('default', 'purchase'), 'purchase.json');
  assert.equal(schemaObjectPath('team-a', 'purchase'), 'team-a/purchase.json');
});

test('workspace is added to rows only for non-default workspaces', () => {
  const rows = [{ event_id: '1' }];
  assert.equal(tagWorkspace(rows, 'default'), rows);
  assert.deepEqual(tagWorkspace(rows, 'team-a'), [{ event_id: '1', workspace: 'team-a' }]);
  assert.deepEqual(rows, [{ event_id: '1' }], 'input rows are not mutated');
});

test('default alias: empty means none, a valid workspace name is the target', () => {
  for (const v of [undefined, null, '', '   ']) assert.deepEqual(getDefaultAlias(v), { target: null, error: null }, String(v));
  assert.deepEqual(getDefaultAlias('demo-b'), { target: 'demo-b', error: null });
  assert.deepEqual(getDefaultAlias(' demo-b '), { target: 'demo-b', error: null });
});

test('default alias: an invalid value is an error, not a silent fallback', () => {
  for (const v of ['default', 'Demo B', '-x', 'a/b', '..', 'x'.repeat(64), 'go ing']) {
    const r = getDefaultAlias(v);
    assert.equal(r.target, null, v);
    assert.ok(r.error, v);
  }
});

test('dry run is switched on only by dry_run=true or 1', () => {
  for (const v of ['true', 'TRUE', ' true ', '1', ['true']]) assert.equal(isDryRun({ query: { dry_run: v } }), true, String(v));
  for (const v of ['false', '0', '', 'yes', undefined, null, 1, true]) assert.equal(isDryRun({ query: { dry_run: v } }), false, String(v));
  assert.equal(isDryRun({}), false);
  assert.equal(isDryRun(undefined), false);
});
