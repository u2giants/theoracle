import assert from 'node:assert/strict';
import { test } from 'node:test';
import { signInReturnPath } from './sign-in-return.ts';

test('preserves an Oracle page, query, and fragment', () => {
  const destination = '/map/ask?tab=recent&tag=a%20b#results';
  assert.equal(signInReturnPath(destination), destination);
});

test('falls back for an invalid or non-page destination', () => {
  for (const value of [
    null,
    ['/map', '/admin'],
    '/',
    '//',
    'https://example.test/map',
    '//example.test/map',
    '/\\example.test/map',
    '/map/..//example.test',
    '/auth/signout',
    '/api/health',
  ]) {
    assert.equal(signInReturnPath(value), null, JSON.stringify(value));
  }
});
