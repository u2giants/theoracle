import assert from 'node:assert/strict';
import { test } from 'node:test';
import { resolvePopAdminConfig } from '../app/admin/_components/pop-admin-config.ts';

test('uses the default portal for missing or invalid configuration', () => {
  const expected = resolvePopAdminConfig(undefined, '/users');
  assert.equal(expected.portalOrigin, 'https://admin.designflow.app');
  assert.equal(expected.configWarning, null);
  assert.equal(expected.canSendToken, true);
  assert.deepEqual(resolvePopAdminConfig('  ', '/users'), expected);

  for (const rawUrl of ['not a url', 'ftp://portal.example']) {
    const config = resolvePopAdminConfig(rawUrl, '/users');
    assert.match(config.configWarning ?? '', /falling back/);
    assert.deepEqual({ ...config, configWarning: null }, expected);
  }
});

test('preserves the base path and caller parameters while ignoring base queries and fragments', () => {
  const config = resolvePopAdminConfig(' https://portal.example:8443/pop///?x=1#section ', 'users', {
    app: 'oracle',
    label: 'A & B',
    empty: '',
  });
  assert.equal(config.portalOrigin, 'https://portal.example:8443');
  assert.equal(config.standaloneUrl, 'https://portal.example:8443/pop/users?app=oracle&label=A+%26+B');
  assert.equal(config.embedUrl, `${config.standaloneUrl}&embed=1`);
  assert.match(config.configWarning ?? '', /query parameters and fragments are ignored/);
});

test('allows token forwarding over HTTPS and local HTTP only', () => {
  for (const url of ['https://portal.example', 'http://localhost:3000', 'http://127.0.0.1', 'http://[::1]']) {
    const config = resolvePopAdminConfig(url, '/users');
    assert.equal(config.canSendToken, true, url);
    assert.equal(config.configWarning, null, url);
  }

  for (const url of ['http://portal.example', 'http://localhost.example', 'http://localhost@portal.example']) {
    const config = resolvePopAdminConfig(url, '/users');
    assert.equal(config.canSendToken, false, url);
    assert.equal(new URL(config.embedUrl).origin, new URL(url).origin);
    assert.match(config.configWarning ?? '', /requires an HTTPS/);
  }
});
