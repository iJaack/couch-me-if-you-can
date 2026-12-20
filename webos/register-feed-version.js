'use strict';

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const directory = '/var/lib/webosbrew';
const receiver = path.join(directory, 'letto-feed.js');
const manifest = '/media/developer/apps/usr/palm/applications/com.gathin.tvhome/appinfo.json';
const [action, version, digest] = process.argv.slice(2);

if (!['check', 'apply'].includes(action) || !/^\d+\.\d+\.\d+$/.test(version) ||
    !/^[a-f0-9]{64}$/.test(digest)) {
  throw new Error('Expected a release version and candidate manifest checksum');
}

function prepare() {
  const stat = fs.lstatSync(receiver);
  if (!stat.isFile() || stat.uid !== 0 || (stat.mode & 0o022)) {
    throw new Error('Expected a root-owned receiver without group or public write access');
  }

  const original = fs.readFileSync(receiver, 'utf8');
  // The receiver checks the launcher version and separately allows empty Up Next feeds.
  const gate = /\[(?:'\d+\.\d+\.\d+',)*'\d+\.\d+\.\d+'\]\.includes\(version\)/g;
  const lists = original.match(gate);
  if (!lists || lists.length !== 2) {
    throw new Error('Unexpected receiver version checks. Review the receiver before installing');
  }

  const updated = original.replace(gate, list =>
    list.includes("'" + version + "'") ? list : list.replace('].includes', ",'" + version + "'].includes")
  );
  new vm.Script(updated, {filename: receiver});
  return {original, updated, mode: stat.mode & 0o777};
}

if (action === 'check') {
  prepare();
} else {
  const installed = fs.readFileSync(manifest);
  const app = JSON.parse(installed);
  if (app.id !== 'com.gathin.tvhome' || app.version !== version ||
      crypto.createHash('sha256').update(installed).digest('hex') !== digest) {
    throw new Error('Installed launcher manifest differs from the verified release candidate');
  }

  const lock = path.join(directory, '.letto-feed-rollout.lock');
  fs.mkdirSync(lock, {mode: 0o700});
  try {
    const {original, updated, mode} = prepare();
    if (original !== updated) {
      const backup = fs.mkdtempSync(path.join(directory, 'before-feed-rollout-'));
      fs.chmodSync(backup, 0o700);
      fs.writeFileSync(path.join(backup, 'letto-feed.js'), original, {flag: 'wx', mode});
      const staged = path.join(lock, 'letto-feed.js');
      try {
        fs.writeFileSync(staged, updated, {flag: 'wx', mode});
        fs.chmodSync(staged, mode);
        if (fs.readFileSync(receiver, 'utf8') !== original) {
          throw new Error('Receiver changed during the rollout');
        }
        fs.renameSync(staged, receiver);
      } finally {
        if (fs.existsSync(staged)) fs.unlinkSync(staged);
      }
      console.log('Receiver backup: ' + backup);
    }
    console.log('Receiver accepts launcher ' + version);
  } finally {
    fs.rmdirSync(lock);
  }
}
