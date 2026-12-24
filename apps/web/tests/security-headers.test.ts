import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { SECURITY_HEADERS } from '../lib/security-headers.ts';

// Next's own matcher, so the pattern is read the way the server reads it.
const { pathToRegexp } = createRequire(import.meta.url)('next/dist/compiled/path-to-regexp') as {
  pathToRegexp: (source: string) => RegExp;
};

function headersFor(path: string): Record<string, string> {
  const found: Record<string, string> = {};
  for (const rule of SECURITY_HEADERS) {
    if (!pathToRegexp(rule.source).test(path)) continue;
    for (const { key, value } of rule.headers) found[key] = value;
  }
  return found;
}

test('protection headers forbid framing by other sites', () => {
  const headers = headersFor('/');
  assert.match(headers['Content-Security-Policy'] ?? '', /(^|; )frame-ancestors 'self'(;|$)/);
  assert.equal(headers['X-Frame-Options'], 'SAMEORIGIN');
});

test('protection headers include nosniff', () => {
  assert.equal(headersFor('/api/brain/sources/1/file')['X-Content-Type-Options'], 'nosniff');
});

test('protection headers cover pages and api', () => {
  for (const path of ['/', '/map', '/map/entity/1', '/admin/employees', '/api/brain/a/b', '/api/teams/bot/messages', '/version.json']) {
    assert.equal(Object.keys(headersFor(path)).length, 4, path);
  }
});
