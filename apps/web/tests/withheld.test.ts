// Withheld sources get a label, never a blank or a guess (#2080).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { labelWithheld } from '../app/map/_components/withheld.ts';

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
