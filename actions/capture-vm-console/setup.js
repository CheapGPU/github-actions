'use strict';

const fs = require('node:fs');
const path = require('node:path');

const directory = fs.mkdtempSync(path.join(process.env.RUNNER_TEMP, 'vm-console-'));
const detector = path.join(__dirname, 'systemd_boot_failure.py');
fs.appendFileSync(process.env.GITHUB_ENV, `VM_CONSOLE_DIR=${directory}\nVM_BOOT_FAILURE_DETECTOR=${detector}\n`);
fs.appendFileSync(process.env.GITHUB_OUTPUT, `directory=${directory}\n`);
fs.appendFileSync(process.env.GITHUB_STATE, `console_directory=${directory}\n`);
