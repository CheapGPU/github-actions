'use strict';

const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const action = path.join(__dirname, '../actions/capture-vm-console');

function setup(t) {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'vm-console-test-'));
  t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
  const result = spawnSync(process.execPath, [path.join(action, 'setup.js')], {
    env: {
      ...process.env,
      RUNNER_TEMP: temp,
      GITHUB_ENV: path.join(temp, 'env'),
      GITHUB_OUTPUT: path.join(temp, 'output'),
      GITHUB_STATE: path.join(temp, 'state'),
    },
    encoding: 'utf8',
  });
  assert.equal(result.status, 0, result.stderr);
  const directory = fs.readFileSync(path.join(temp, 'state'), 'utf8').trim().split('=')[1];
  const detector = path.join(action, 'systemd_boot_failure.py');
  const firstFailure = path.join(directory, 'first-failure.log');
  assert.equal(
    fs.readFileSync(path.join(temp, 'env'), 'utf8'),
    `VM_CONSOLE_DIR=${directory}\nVM_BOOT_FAILURE_DETECTOR=${detector}\nVM_FIRST_FAILURE_LOG=${firstFailure}\n`,
  );
  assert.ok(fs.statSync(detector).isFile());
  assert.equal(fs.statSync(directory).mode & 0o777, 0o700);
  return { temp, directory, firstFailure };
}

function report(directory, redactor) {
  return spawnSync(process.execPath, [path.join(action, 'report.js')], {
    env: { ...process.env, STATE_console_directory: directory, INPUT_REDACTOR: redactor },
    encoding: 'utf8',
  });
}

test('failure diagnostics preserve the checkpoint and emit only redactor output', (t) => {
  const { temp, directory } = setup(t);
  fs.writeFileSync(path.join(directory, 'inner.log'), 'VM_CHECKPOINT password=sample-secret\n');
  const redactor = path.join(temp, 'redactor');
  fs.writeFileSync(redactor, "#!/bin/sh\nsed 's/sample-secret/[REDACTED]/g'\n", { mode: 0o700 });

  const result = report(directory, redactor);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /VM_CHECKPOINT password=\[REDACTED\]/);
  assert.doesNotMatch(result.stdout, /sample-secret/);
});

test('missing and failed redaction never disclose console text', (t) => {
  const { temp, directory, firstFailure } = setup(t);
  fs.writeFileSync(path.join(directory, 'inner.log'), 'password=sample-secret\n');
  fs.writeFileSync(firstFailure, 'original error: sample-secret\n');
  const redactor = path.join(temp, 'failed-redactor');
  fs.writeFileSync(redactor, '#!/bin/sh\ncat\nexit 1\n', { mode: 0o700 });

  for (const configured of ['', redactor]) {
    const result = report(directory, configured);
    assert.equal(result.status, 0, result.stderr);
    assert.doesNotMatch(result.stdout, /sample-secret/);
  }
});

test('first failure survives a long console and its tail starts at a line boundary', (t) => {
  const { temp, directory, firstFailure } = setup(t);
  fs.writeFileSync(firstFailure, 'first error source=probe token=sample-secret\n');
  fs.writeFileSync(
    path.join(directory, 'inner.log'),
    'old console output\n' +
      'x'.repeat(32 * 1024) +
      'unusable partial line\n' +
      'cleanup confirmed\n',
  );
  const redactor = path.join(temp, 'redactor');
  fs.writeFileSync(redactor, "#!/bin/sh\nsed 's/sample-secret/[REDACTED]/g'\n", { mode: 0o700 });
  const result = report(directory, redactor);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /VM first failure:\nfirst error source=probe token=\[REDACTED\]/);
  assert.match(result.stdout, /VM console excerpt:\ncleanup confirmed/);
  assert.doesNotMatch(result.stdout, /unusable partial line|sample-secret|old console output/);
});
