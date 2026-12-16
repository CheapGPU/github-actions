'use strict';

const fs = require('node:fs');
const path = require('node:path');

const directory = fs.mkdtempSync(path.join(process.env.RUNNER_TEMP, 'vm-console-'));
fs.appendFileSync(process.env.GITHUB_ENV, `VM_CONSOLE_DIR=${directory}\n`);
fs.appendFileSync(process.env.GITHUB_OUTPUT, `directory=${directory}\n`);
fs.appendFileSync(process.env.GITHUB_STATE, `console_directory=${directory}\n`);
