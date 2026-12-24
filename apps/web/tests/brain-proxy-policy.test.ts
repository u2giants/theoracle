// Bot-only brain paths must not be reachable through the employee proxy (#2079).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { brainPathAllowed } from '../lib/brain-proxy-policy.ts';
import { labelWithheld } from '../app/map/_components/withheld.ts';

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

// Withheld sources get a label, never a blank or a guess (#2080).
test('a withheld source is labelled at any depth', () => {
  const out = labelWithheld({
    citations: [{ source_id: 'a', raw_withheld: true, reference: { system: 'teams_chat' } }],
  }) as { citations: Record<string, unknown>[] };
  assert.equal(out.citations[0].title, 'Teams file or chat');
  assert.equal(out.citations[0].quote, 'text not shown');
});

test('an ordinary source is unchanged', () => {
  const body = { sources: [{ id: 'a', title: 'Handbook', quote: null }], n: 1 };
  assert.deepEqual(labelWithheld(body), body);
});
