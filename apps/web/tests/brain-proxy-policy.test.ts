// Bot-only brain paths must not be reachable through the employee proxy (#2079).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { brainPathAllowed } from '../lib/brain-proxy-policy.ts';

test('brain proxy blocks bot-only paths', () => {
  assert.equal(brainPathAllowed(['interview', 'teams', 'inbound']), false);
  assert.equal(brainPathAllowed(['Interview', 'TEAMS', 'inbound']), false);
  assert.equal(brainPathAllowed(['interview', 'teams', 'conversation', 'id']), false);
});

test('brain proxy refuses dot segments', () => {
  assert.equal(brainPathAllowed(['x', '..', 'interview', 'teams', 'inbound']), false);
  assert.equal(brainPathAllowed(['.', 'interview', 'teams', 'inbound']), false);
  assert.equal(brainPathAllowed(['', 'interview', 'teams', 'inbound']), false);
  assert.equal(brainPathAllowed(['interview/teams', 'inbound']), false);
  assert.equal(brainPathAllowed(['interview\\teams', 'inbound']), false);
});

test('brain proxy still forwards the pages employees and admins use', () => {
  for (const path of [
    ['answer'],
    ['sources', 'id', 'chunks'],
    ['interview', 'overview'],
    ['interview', 'settings'],
    ['interview', 'questions', 'id', 'route'],
    ['interview', 'employees', 'id', 'pause'],
    ['item-journey', 'AB 12.5'],
  ]) {
    assert.equal(brainPathAllowed(path), true, path.join('/'));
  }
});
