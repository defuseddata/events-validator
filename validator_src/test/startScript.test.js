const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');

test('npm start names an exported function as its target', () => {
  const start = JSON.parse(read('package.json')).scripts.start;
  // Without "--" dotenv takes the flags after the command for its own and drops them.
  const match = start.match(/^dotenv -- npx functions-framework .*--target=(\w+)/);
  assert.ok(match, start);
  assert.match(read('index.js'), new RegExp(`^exports\\.${match[1]} = `, 'm'));
});
