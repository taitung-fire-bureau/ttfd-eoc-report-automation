const { test } = require('node:test');
const assert = require('node:assert/strict');
const { allowedPath } = require('../server.cjs');
test('only the quick-report API and expected HTTP methods are reachable', () => {
  for (const path of ['/api/run-pipeline','/api/report-docx','/api/users','/api/qa','/admin','/history','/_next/data/build/admin.json']) {
    for (const method of ['GET','POST','HEAD','OPTIONS']) assert.equal(allowedPath(path,method),false,path);
  }
  assert.equal(allowedPath('/api/report-layout-preview','POST'),true);
  assert.equal(allowedPath('/api/report-layout-preview','GET'),false);
  assert.equal(allowedPath('/api/board/download?token=opaque','GET'),true);
});
test('reject ambiguous paths before Next normalization', () => {
  for (const path of ['//api/health','/api/%68ealth','/api/../api/health','/api/./health','/api\\health','https://other/api/health']) {
    assert.equal(allowedPath(path,'GET'),false,path);
  }
  assert.equal(allowedPath('/_next/static/chunks/app.js','GET'),true);
  assert.equal(allowedPath('/_next/static/chunks/app.js','POST'),false);
});
