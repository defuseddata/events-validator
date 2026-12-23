
const functions = require('@google-cloud/functions-framework');
const { resetLogs } = require('./helpers/loggingHelpers.js');
const { v4: uuidv4 } = require('uuid');

const { checkWithSchema } = require('./helpers/validationHelpers.js');
const { logPassed } = require('./helpers/loggingHelpers.js');
const { errorLogEntries, validLogEntries, validFieldsEntries } = require('./helpers/loggingHelpers.js');
const { loadJsonFromGCS, logEventsToBigquery, BQ_DATASET, BQ_TABLE, BUCKET_NAME  } = require('./helpers/cloudHelpers.js');
const { getWorkspace, isDryRun, isSafeEventName, schemaObjectPath, tagWorkspace } = require('./helpers/requestHelpers.js');

const eventNameAttrEnv = process.env.EVENT_NAME_ATTRIBUTE;
const eventNameAttribute = (eventNameAttrEnv ? eventNameAttrEnv.trim() : 'event_name');

const eventDataPathEnv = process.env.EVENT_DATA_PATH;
const eventDataPath = eventDataPathEnv === undefined ? 'data' : eventDataPathEnv.trim();


exports.validateEvent = (req, res) => {
  const eventId = uuidv4();

  const body = req?.body || {};
  const eventData = getByPath(body, eventDataPath);

  // Every answer to a dry run has the same shape, errors included: status, message (if any),
  // dry_run, the workspace that served it (null when the path names no valid workspace) and how
  // many rows would have been logged. A script that checks an installation parses one format.
  const dryRun = isDryRun(req);
  const { workspace, error: workspaceError } = getWorkspace(req);
  const reply = (code, payload, wouldLog = 0) => res.status(code).send(dryRun
    ? { status: payload.status, ...(payload.message && { message: payload.message }), dry_run: true, workspace, wouldLog }
    : payload);

  if (!BUCKET_NAME || !BQ_DATASET || !BQ_TABLE) {
    console.error('Missing GCP configuration:\n', 'Bucket:', BUCKET_NAME, 'Dataset:', BQ_DATASET, 'Table:', BQ_TABLE);
    return reply(400, { status: 'config_error', message: 'Function configuration is incomplete' });
  }
  // The path is checked before the body: a request sent to the wrong address should be told so,
  // not asked to fix a payload that may be fine.
  if (workspaceError) {
    console.error('Invalid workspace in request path:', req.path);
    return reply(400, { status: 'invalid_request', message: workspaceError });
  }
  if (!req.body) {
    console.error('Invalid request body. No body present.');
    return reply(400, { status: 'invalid_request', message: 'No request body present' });
  }
  if (!eventData || typeof eventData !== 'object') {
    console.error('Invalid request body. No event data present. Data expected at:', eventDataPath || '(root)');
    console.log('received:');
    console.dir(req.body, { depth: 1 });
    return reply(400, { status: 'invalid_request', message: `No event data found at path: ${eventDataPath || '(root)'}` });
  }

  const eventName = getByPath(eventData, eventNameAttribute);
  if (!eventName) {
    console.error(`Invalid request body.\nMissing: eventNameAttribute "${eventNameAttribute}" in payload.`);
    return reply(400, { status: 'invalid_request', message: `Missing eventNameAttribute "${eventNameAttribute}" in payload` });
  }

  if (!isSafeEventName(eventName)) {
    console.error('Invalid event name:', eventName);
    return reply(400, { status: 'invalid_request', message: 'Invalid event name' });
  }

  loadJsonFromGCS(schemaObjectPath(workspace, eventName))
    .then((masterSchema) => {
      if (!masterSchema) {
        console.error('No valid schema found for', eventName, 'in workspace', workspace);
        return reply(404, { status: 'schema_not_found', message: `Schema not found for event: ${eventName}` });
      }
      try {
        // The log arrays are shared by every request in this instance. Everything from the reset
        // to the copies below is synchronous, so another request cannot write into them in between.
        resetLogs();
        checkWithSchema(masterSchema, eventData, '', eventName, eventId, eventData, getByPath);
        if (errorLogEntries.length === 0) logPassed(eventId, eventName, eventData);
        const errors = tagWorkspace(errorLogEntries.slice(), workspace);
        const valid = tagWorkspace(validLogEntries.slice(), workspace);
        const fields = tagWorkspace(validFieldsEntries.slice(), workspace);
        resetLogs();

        if (dryRun) {
          const failed = errors.length > 0;
          console.log('Dry run:', failed ? 'validation errors' : 'valid', 'workspace', workspace, '- nothing logged');
          return reply(failed ? 400 : 200,
            failed ? { status: 'validation_failed', message: 'Validation errors occurred' } : { status: 'event valid' },
            failed ? errors.length + fields.length : valid.length + fields.length);
        }
        if (errors.length > 0) {
          console.log('Validation errors found:', errors);
          logEventsToBigquery(errors);
          logEventsToBigquery(fields);
          return reply(400, {
            status: 'validation_failed',
            message: 'Validation errors occurred',
            errorsLogged: errors.length,
          });
        }
        if (valid.length > 0) {
          console.log('Valid events found:', valid);
          logEventsToBigquery(valid);
          logEventsToBigquery(fields);
          return reply(200, {
            status: 'event valid',
            eventsLogged: valid.length,
          });
        }
        return reply(200, { status: 'event valid', eventsLogged: 0 });
      } catch (err) {
        console.error('Error during validation or logging:', err);
        return reply(500, { status: 'error', message: 'Internal server error' });
      }
    })
    .catch((err) => {
      console.error('Error loading schema from GCS:', err);
      return reply(500, { status: 'error', message: 'Internal server error' });
    });
};

function getByPath(obj, path) {
  if (path == null || path === '') return obj;

  const pathArr = Array.isArray(path)
    ? path
    : String(path)
        .trim()
        .replace(/\[(\w+)\]/g, '.$1')
        .replace(/^\./, '')          
        .split('.')
        .filter(Boolean);

  return pathArr.reduce((acc, key) => (acc != null ? acc[key] : undefined), obj);
}
exports.eventNameAttribute = eventNameAttribute;