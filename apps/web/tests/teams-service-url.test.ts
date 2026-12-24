// The bot's token only ever goes to Microsoft's Teams address (#2079).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { isTrustedServiceUrl, serviceUrlForNewChat, trustedRef } from '../lib/teams-service-url.ts';

const GOOD = 'https://smba.trafficmanager.net/amer/';
const BAD: unknown[] = [
  'https://example.test/amer/',
  'http://smba.trafficmanager.net/amer/',
  'https://other.trafficmanager.net/amer/',
  'https://smba.trafficmanager.net.example.test/',
  'https://user@smba.trafficmanager.net/',
  'https://smba.trafficmanager.net@example.test/',
  'https://smba.trafficmanager.net:8443/',
  'https://smba.trafficmanager.net\\@example.test/',
  `${GOOD}\n`,
  '',
  null,
  undefined,
  { href: GOOD },
];

test('only the exact Microsoft host over HTTPS is trusted', () => {
  assert.equal(isTrustedServiceUrl(GOOD), true);
  assert.equal(isTrustedServiceUrl('https://smba.trafficmanager.net/teams'), true);
  assert.equal(isTrustedServiceUrl('https://smba.trafficmanager.net/amer/0000-aa/'), true);
  for (const value of BAD) assert.equal(isTrustedServiceUrl(value), false, String(value));
});

test('untrusted service address is never used for a send', () => {
  const ref = { serviceUrl: GOOD, conversation: { id: 'a' } };
  assert.equal(trustedRef(ref), ref);
  assert.equal(trustedRef(null), null);
  assert.equal(serviceUrlForNewChat(GOOD, 'fallback'), GOOD);
  for (const value of BAD) {
    assert.equal(trustedRef({ serviceUrl: value as string }), null);
    assert.equal(serviceUrlForNewChat(value, 'fallback'), 'fallback');
  }
});
