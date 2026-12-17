
const functions = require('@google-cloud/functions-framework');
const { resetLogs } = require('./helpers/loggingHelpers.js');
const { v4: uuidv4 } = require('uuid');

const { checkWithSchema } = require('./helpers/validationHelpers.js');
const { logPassed } = require('./helpers/loggingHelpers.js');
const { errorLogEntries, validLogEntries, validFieldsEntries } = require('./helpers/loggingHelpers.js');
const { loadJsonFromGCS, logEventsToBigquery, BQ_DATASET, BQ_TABLE, BUCKET_NAME  } = require('./helpers/cloudHelpers.js');
const { DEFAULT_WORKSPACE, getDefaultAlias, getWorkspace, isDryRun, isSafeEventName, schemaObjectPath, tagWorkspace } = require('./helpers/requestHelpers.js');

const eventNameAttrEnv = process.env.EVENT_NAME_ATTRIBUTE;
const eventNameAttribute = (eventNameAttrEnv ? eventNameAttrEnv.trim() : 'event_name');

const eventDataPathEnv = process.env.EVENT_DATA_PATH;
const eventDataPath = eventDataPathEnv === undefined ? 'data' : eventDataPathEnv.trim();


exports.validateEvent = (req, res) => {
  const eventId = uuidv4();

  const body = req?.body || {};
  const eventData = getByPath(body, eventDataPath);

  if (!BUCKET_NAME || !BQ_DATASET || !BQ_TABLE) {
    console.error('Missing GCP configuration:\n', 'Bucket:', BUCKET_NAME, 'Dataset:', BQ_DATASET, 'Table:', BQ_TABLE);
    return res.status(400).send({ status: 'config_error', message: 'Function configuration is incomplete' });
  }
  if (!req.body) {
    console.error('Invalid request body. No body present.');
    return res.status(400).send({ status: 'invalid_request', message: 'No request body present' });
  }
  if (!eventData || typeof eventData !== 'object') {
    console.error('Invalid request body. No event data present. Data expected at:', eventDataPath || '(root)');
    console.log('received:');
    console.dir(req.body, { depth: 1 });
    return res.status(400).send({ status: 'invalid_request', message: `No event data found at path: ${eventDataPath || '(root)'}` });
  }

  const eventName = getByPath(eventData, eventNameAttribute);
  if (!eventName) {
    console.error(`Invalid request body.\nMissing: eventNameAttribute "${eventNameAttribute}" in payload.`);
    return res.status(400).send({ status: 'invalid_request', message: `Missing eventNameAttribute "${eventNameAttribute}" in payload` });
  }

  const { workspace: requestedWorkspace, error: workspaceError } = getWorkspace(req);
  if (workspaceError) {
    console.error('Invalid workspace in request path:', req.path);
    return res.status(400).send({ status: 'invalid_request', message: workspaceError });
  }
  let workspace = requestedWorkspace;
  if (workspace === DEFAULT_WORKSPACE) {
    const { target, error: aliasError } = getDefaultAlias(process.env.DEFAULT_WORKSPACE_TARGET);
    if (aliasError) {
      console.error(aliasError);
      return res.status(500).send({ status: 'misconfigured', message: 'Validator configuration error' });
    }
    if (target) workspace = target;
  }
  const dryRun = isDryRun(req);
  // A dry run reports which workspace served the request and what would have been logged.
  const dryBody = (body, wouldLog) => ({ status: body.status, ...(body.message && { message: body.message }),
    dry_run: true, workspace, wouldLog });
  if (!isSafeEventName(eventName)) {
    console.error('Invalid event name:', eventName);
    return res.status(400).send({ status: 'invalid_request', message: 'Invalid event name' });
  }

  loadJsonFromGCS(schemaObjectPath(workspace, eventName))
    .then((masterSchema) => {
      if (!masterSchema) {
        console.error('No valid schema found for', eventName, 'in workspace', workspace);
        const notFound = { status: 'schema_not_found', message: `Schema not found for event: ${eventName}` };
        return res.status(404).send(dryRun ? dryBody(notFound, 0) : notFound);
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
          return res.status(failed ? 400 : 200).send(dryBody(
            failed ? { status: 'validation_failed', message: 'Validation errors occurred' } : { status: 'event valid' },
            failed ? errors.length + fields.length : valid.length + fields.length));
        }
        if (errors.length > 0) {
          console.log('Validation errors found:', errors);
          logEventsToBigquery(errors);
          logEventsToBigquery(fields);
          return res.status(400).send({
            status: 'validation_failed',
            message: 'Validation errors occurred',
            errorsLogged: errors.length,
          });
        }
        if (valid.length > 0) {
          console.log('Valid events found:', valid);
          logEventsToBigquery(valid);
          logEventsToBigquery(fields);
          return res.status(200).send({
            status: 'event valid',
            eventsLogged: valid.length,
          });
        }
        return res.status(200).send({ status: 'event valid', eventsLogged: 0 });
      } catch (err) {
        console.error('Error during validation or logging:', err);
        return res.status(500).send({ status: 'error', message: 'Internal server error' });
      }
    })
    .catch((err) => {
      console.error('Error loading schema from GCS:', err);
      return res.status(500).send({ status: 'error', message: 'Internal server error' });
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