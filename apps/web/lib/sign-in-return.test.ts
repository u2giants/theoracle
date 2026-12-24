import assert from 'node:assert/strict';
import { test } from 'node:test';
import { signInReturnPath, withPageSection } from './sign-in-return.ts';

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

test('restores the page section the browser kept, and nothing else', () => {
  assert.equal(withPageSection('/map/ask?tab=recent', '#results'), '/map/ask?tab=recent#results');
  assert.equal(withPageSection('/map/ask', ''), '/map/ask');
  assert.equal(withPageSection('/map/ask#first', '#second'), '/map/ask#first');
  assert.equal(withPageSection(null, '#results'), null);
  assert.equal(withPageSection('/map/ask', '#error=access_denied&error_code=x'), '/map/ask');
  assert.equal(withPageSection('/map/ask', '#access_token=x'), '/map/ask');
});

test('deliberate failure: proves the web tests check turns red (#2105)', () => {
  assert.equal(1, 2);
});
