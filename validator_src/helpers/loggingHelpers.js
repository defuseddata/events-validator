
const errorLogEntries = [];
const validLogEntries = [];
const validFieldsEntries = [];
const logPayloadWhenErrorFlag = process.env.LOG_PAYLOAD_WHEN_ERROR;
const logPayloadWhenValidFlag = process.env.LOG_PAYLOAD_WHEN_VALID;

// Error types whose `actual` is a raw value taken from the request (the others log a type
// name or a length). LOG_ACTUAL_VALUES=false replaces that value with a placeholder.
const RAW_ACTUAL_ERROR_TYPES = new Set(['value', 'value_contains', 'regex']);
const HIDDEN_ACTUAL = '[hidden]';

// Read per call, so a changed env var applies without reloading the module. Only an
// explicit "false" turns it off: unset keeps the behaviour of installs from before the flag.
function logActualValues() {
    return String(process.env.LOG_ACTUAL_VALUES ?? '').trim().toLowerCase() !== 'false';
}

function actualForLog(type, actual) {
    if (actual === undefined || actual === null) return actual?.toString();
    if (RAW_ACTUAL_ERROR_TYPES.has(type) && !logActualValues()) return HIDDEN_ACTUAL;
    return actual.toString();
}

function logError(field, type, expected, actual, eventName, eventData, eventId) {
    errorLogEntries.push({
        event_name: eventName,
        event_id: eventId,
        field,
        error_type: type,
        expected: expected?.toString(),
        actual: actualForLog(type, actual),
        timestamp: new Date().toISOString(),
        status: 'error',
        date_utc: new Date().toISOString().split('T')[0],
        event_data: logPayloadWhenErrorFlag === "true" ? JSON.stringify(eventData) : null
    });
}

function logPassed(eventId, eventName, eventData) {
    validLogEntries.push({
        event_name: eventName,
        event_id: eventId,
        timestamp: new Date().toISOString(),
        status: 'valid',
        date_utc: new Date().toISOString().split('T')[0],
        event_data: logPayloadWhenValidFlag === "true" ? JSON.stringify(eventData) : null
    });
}

function logValidField(field, value, status, logValidFieldsFlag, eventId, eventName, eventData) {
    if (logValidFieldsFlag === true) { 
        validFieldsEntries.push({
            event_name: eventName,
            event_id: eventId,
            field,
            value: JSON.stringify(value),
            timestamp: new Date().toISOString(),
            status: status,
            date_utc: new Date().toISOString().split('T')[ 0 ],
            event_data: logPayloadWhenValidFlag === "true" ? JSON.stringify(eventData) : null
        });
    } else return
}
function resetLogs() {
  errorLogEntries.length = 0;
  validLogEntries.length = 0;
  validFieldsEntries.length = 0;
}

exports.logError = logError;
exports.logPassed = logPassed;
exports.logValidField = logValidField;
exports.errorLogEntries = errorLogEntries;
exports.validLogEntries = validLogEntries;
exports.validFieldsEntries = validFieldsEntries;
exports.resetLogs = resetLogs;