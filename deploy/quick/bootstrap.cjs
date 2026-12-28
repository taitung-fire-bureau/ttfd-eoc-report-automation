'use strict';
const fs = require('node:fs');
const crypto = require('node:crypto');
const bcrypt = require('bcryptjs');
const path = require('node:path');
// 容器內固定位置（與 manage-account.cjs、compose.yaml 的掛載點一致）；不接受外部覆寫。
const dir = '/app/dashboard/data';
const usersFile = path.join(dir, 'users.json');
if (fs.existsSync(usersFile)) {
  console.log('Accounts already exist; left unchanged.');
  process.exit(0);
}
fs.mkdirSync(dir, { recursive: true });
const usernames = ['eocapp', 'demo-user2', 'demo-user3'];
const credentials = usernames.map(username => ({ username, password: crypto.randomBytes(24).toString('base64url') }));
const users = credentials.map((entry, i) => ({ id: crypto.randomUUID(), username: entry.username,
  password: bcrypt.hashSync(entry.password, 12), displayName: i === 0 ? '消防局承辦人' : `承辦人 ${i + 1}`,
  role: 'editor', active: true, createdAt: new Date().toISOString() }));
fs.writeFileSync(path.join(dir, 'initial-credentials.json'), JSON.stringify(credentials, null, 2), { mode: 0o600, flag: 'wx' });
fs.writeFileSync(usersFile, JSON.stringify(users, null, 2), { mode: 0o600, flag: 'wx' });
console.log('Three individual editor accounts created. Credentials are in the protected initial-credentials.json file; never print them to logs.');
