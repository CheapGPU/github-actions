'use strict';

const { spawnSync } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

// Match the bounded failure excerpt used by the nested libvirt probe.
const excerptBytes = 32 * 1024;

function readExcerpt(file) {
  const fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try {
    const size = fs.fstatSync(fd).size;
    const buffer = Buffer.alloc(Math.min(size, excerptBytes));
    const count = fs.readSync(fd, buffer, 0, buffer.length, size - buffer.length);
    return buffer.subarray(0, count);
  } finally {
    fs.closeSync(fd);
  }
}

const directory = process.env.STATE_console_directory;
const redactor = process.env.INPUT_REDACTOR;
const files = fs.readdirSync(directory, { withFileTypes: true })
  .filter((entry) => entry.isFile() && entry.name.endsWith('.log'))
  .map((entry) => entry.name)
  .sort();

if (files.length > 0 && !redactor) {
  console.log('VM console captured on the runner. Configure a redactor to include excerpts in the job log.');
}

if (redactor) {
  const token = randomUUID();
  console.log(`::stop-commands::${token}`);
  try {
    for (const file of files) {
      const input = readExcerpt(path.join(directory, file));
      const result = spawnSync(redactor, ['--text', '-'], { input, encoding: 'utf8' });
      if (result.status !== 0) {
        console.log('VM console redaction failed.');
        continue;
      }
      console.log(`VM console excerpt (${input.length} bytes before redaction):`);
      console.log(result.stdout);
    }
  } finally {
    console.log(`::${token}::`);
  }
}
