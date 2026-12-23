// Helpers for routing a request to a workspace (a separate set of schemas).
//
// Path shape: POST /eventsValidator[/<workspace>]
// No workspace segment means the "default" workspace, which keeps the layout
// that existed before workspaces (schemas at the bucket root).

const DEFAULT_WORKSPACE = 'default';
const ROUTE_SEGMENT = 'eventsValidator';
const WORKSPACE_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;

/**
 * Read the workspace from the request path.
 * @returns {{workspace: string, error: null} | {workspace: null, error: string}}
 */
function getWorkspace(req) {
  const path = typeof req?.path === 'string' ? req.path : '';
  const segments = path.split('/').filter(Boolean);
  const routeIdx = segments.indexOf(ROUTE_SEGMENT);

  // API Gateway forwards /eventsValidator with a constant address, so the function sees "/": the
  // default workspace. Any other path without the route segment is not a route of this API; it is
  // refused instead of being served silently by the default workspace.
  if (routeIdx === -1) {
    if (segments.length === 0) return { workspace: DEFAULT_WORKSPACE, error: null };
    return { workspace: null, error: 'Unknown path: use /eventsValidator or /eventsValidator/<workspace>' };
  }

  const rest = segments.slice(routeIdx + 1);
  if (rest.length === 0) return { workspace: DEFAULT_WORKSPACE, error: null };
  if (rest.length > 1) return { workspace: null, error: 'Invalid workspace path' };
  if (!WORKSPACE_RE.test(rest[0])) {
    return {
      workspace: null,
      error: 'Invalid workspace name: use lowercase letters, digits, "-" and "_" (max 63 characters)',
    };
  }
  return { workspace: rest[0], error: null };
}

/**
 * The event name becomes part of a storage object name, so it must not be able
 * to point into another workspace's folder ("other-ws/purchase") or climb up.
 */
function isSafeEventName(name) {
  return (
    typeof name === 'string' &&
    name.length > 0 &&
    name.length <= 200 &&
    !/[/\\\u0000-\u001f]/.test(name) &&
    !name.startsWith('.')
  );
}

/** Object name of a schema inside the schema bucket. */
function schemaObjectPath(workspace, eventName) {
  return workspace === DEFAULT_WORKSPACE ? `${eventName}.json` : `${workspace}/${eventName}.json`;
}

/**
 * Dry run (`?dry_run=true`): validate against the real schema and report the result, but write
 * nothing to BigQuery. Lets a sender (or an upgrade script) check routing and schemas without
 * adding rows to production data. Only the exact values `true` and `1` switch it on.
 */
function isDryRun(req) {
  const value = req?.query?.dry_run;
  const v = Array.isArray(value) ? value[0] : value;
  return typeof v === 'string' && ['true', '1'].includes(v.trim().toLowerCase());
}

/**
 * Add the workspace to BigQuery rows. The default workspace is left out on
 * purpose: its rows stay identical to the ones written before workspaces, and a
 * NULL workspace is read as "default".
 */
function tagWorkspace(entries, workspace) {
  if (workspace === DEFAULT_WORKSPACE) return entries;
  return entries.map((entry) => ({ ...entry, workspace }));
}

module.exports = { DEFAULT_WORKSPACE, getWorkspace, isDryRun, isSafeEventName, schemaObjectPath, tagWorkspace };
