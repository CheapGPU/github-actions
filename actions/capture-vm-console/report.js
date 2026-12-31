'use strict';

const { spawnSync } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

// Match the bounded failure excerpt used by the nested libvirt probe.
const excerptBytes = 32 * 1024;
const firstFailure = 'first-failure.log';

function readExcerpt(file) {
  const fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try {
    const size = fs.fstatSync(fd).size;
    const offset = Math.max(0, size - excerptBytes);
    // Inspect the preceding byte to avoid feeding a clipped line to redaction.
    const start = offset > 0 ? offset - 1 : 0;
    const buffer = Buffer.alloc(size - start);
    const count = fs.readSync(fd, buffer, 0, buffer.length, start);
    const data = buffer.subarray(0, count);
    if (offset === 0) {
      return data;
    }
    const newline = data.indexOf(0x0a);
    return newline === -1 ? Buffer.alloc(0) : data.subarray(newline + 1);
  } finally {
    fs.closeSync(fd);
  }
}

function reportFile(directory, file, redactor) {
  const source = path.join(directory, file);
  const primary = file === firstFailure;
  let result;
  if (primary) {
    const fd = fs.openSync(source, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
    try {
      if (fs.fstatSync(fd).size === 0) {
        console.log('VM first failure record is empty.');
        return;
      }
      result = spawnSync(redactor, ['--text', '-'], {
        stdio: [fd, 'pipe', 'pipe'],
        encoding: 'utf8',
      });
    } finally {
      fs.closeSync(fd);
    }
  } else {
    const input = readExcerpt(source);
    if (input.length === 0) {
      console.log('VM console has no complete lines in its bounded excerpt.');
      return;
    }
    result = spawnSync(redactor, ['--text', '-'], { input, encoding: 'utf8' });
  }
  if (result.status !== 0) {
    console.log(primary ? 'VM first failure redaction failed.' : 'VM console redaction failed.');
    return;
  }
  console.log(primary ? 'VM first failure:' : 'VM console excerpt:');
  console.log(result.stdout);
}

const directory = process.env.STATE_console_directory;
const redactor = process.env.INPUT_REDACTOR;
const files = fs
  .readdirSync(directory, { withFileTypes: true })
  .filter((entry) => entry.isFile() && entry.name.endsWith('.log'))
  .map((entry) => entry.name)
  .sort();

if (files.length > 0 && !redactor) {
  console.log(
    'VM console captured on the runner. Configure a redactor to include excerpts in the job log.',
  );
}

if (redactor) {
  const token = randomUUID();
  console.log(`::stop-commands::${token}`);
  try {
    if (!files.includes(firstFailure)) {
      console.log('VM first failure record is unavailable.');
    } else {
      files.splice(files.indexOf(firstFailure), 1);
      files.unshift(firstFailure);
    }
    for (const file of files) {
      try {
        reportFile(directory, file, redactor);
      } catch {
        console.log(
          file === firstFailure
            ? 'VM first failure record could not be read.'
            : 'VM console could not be read.',
        );
      }
    }
  } finally {
    console.log(`::${token}::`);
  }
}
