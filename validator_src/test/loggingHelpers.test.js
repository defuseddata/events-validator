const { test, afterEach } = require('node:test');
const assert = require('node:assert');

const { logError, errorLogEntries, resetLogs } = require('../helpers/loggingHelpers');

const original = process.env.LOG_ACTUAL_VALUES;
afterEach(() => {
	resetLogs();
	if (original === undefined) delete process.env.LOG_ACTUAL_VALUES;
	else process.env.LOG_ACTUAL_VALUES = original;
});

function actualFor(type, actual) {
	logError('f', type, 'exp', actual, 'purchase', {}, 'id1');
	return errorLogEntries[errorLogEntries.length - 1].actual;
}

test('unset flag keeps logging raw values (installs from before the flag)', () => {
	delete process.env.LOG_ACTUAL_VALUES;
	assert.strictEqual(actualFor('value', 'secret@mail.com'), 'secret@mail.com');
});

test('true keeps logging raw values', () => {
	process.env.LOG_ACTUAL_VALUES = 'true';
	for (const type of ['value', 'value_contains', 'regex']) {
		assert.strictEqual(actualFor(type, 'abc'), 'abc', type);
	}
});

test('false hides raw values of value, value_contains and regex errors', () => {
	process.env.LOG_ACTUAL_VALUES = 'false';
	for (const type of ['value', 'value_contains', 'regex']) {
		assert.strictEqual(actualFor(type, 'secret@mail.com'), '[hidden]', type);
	}
	assert.strictEqual(actualFor('value', 0), '[hidden]');
	assert.strictEqual(actualFor('value', false), '[hidden]');
});

test('false does not touch type and length errors (no raw request data in them)', () => {
	process.env.LOG_ACTUAL_VALUES = 'false';
	assert.strictEqual(actualFor('type', 'string'), 'string');
	assert.strictEqual(actualFor('length', 3), '3');
});

test('false keeps a missing value as missing instead of pretending something was hidden', () => {
	process.env.LOG_ACTUAL_VALUES = 'false';
	assert.strictEqual(actualFor('value_contains', undefined), undefined);
	assert.strictEqual(actualFor('regex', null), undefined);
});

test('flag value is tolerant to case and whitespace; anything but false keeps logging', () => {
	process.env.LOG_ACTUAL_VALUES = ' False ';
	assert.strictEqual(actualFor('value', 'x'), '[hidden]');
	process.env.LOG_ACTUAL_VALUES = '';
	assert.strictEqual(actualFor('value', 'x'), 'x');
	process.env.LOG_ACTUAL_VALUES = '0';
	assert.strictEqual(actualFor('value', 'x'), 'x');
});
