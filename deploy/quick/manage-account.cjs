// The new password is read from stdin, never argv or logs. Usage: node manage-account.cjs USERNAME
const fs = require('node:fs');
const bcrypt = require('bcryptjs');
const file = '/app/dashboard/data/users.json';
const username = process.argv[2];
const chunks = [];
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => { chunks.push(chunk); });
process.stdin.on('end', () => {
  const entered = chunks.join('').replace(/[\r\n]+$/, '');
  if (entered.length < 16 || Buffer.byteLength(entered) > 72) throw new Error('Use a password of at least 16 characters and at most 72 UTF-8 bytes.');
  const users = JSON.parse(fs.readFileSync(file));
  const user = users.find(item => item.username === username);
  if (!user) throw new Error('Unknown account');
  user.password = bcrypt.hashSync(entered, 12);
  const tmp = file + '.rotate-' + process.pid;
  fs.writeFileSync(tmp, JSON.stringify(users, null, 2), { mode: 0o600, flag: 'wx' });
  fs.renameSync(tmp, file);
  console.log('Password updated. Existing sessions expire within 24 hours.');
});
