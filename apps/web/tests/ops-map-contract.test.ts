import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fromJSONSchema } from 'zod';
import { createOpsClient } from '../../../packages/shared/src/generated/ops-api/client.ts';
import { brainPathAllowed } from '../lib/brain-proxy-policy.ts';
import { opsTools } from '../lib/mcp/ops.ts';

const instant = '2026-12-30T18:00:00Z';
const privateReference = { evidence_id: 3, raw_withheld: true, origin: 'teams_chat', said_at: instant };
const said = { kind: 'said', evidence_span_id: '8', origin: 'business_rule', said_at: instant, quote: 'A workspace rule.' };
const recorded = { kind: 'recorded', ops_evidence_id: '4', system: 'DesignFlow', record_key: 'TEST-123', occurred_at: instant };
const workedOut = { kind: 'worked out', ops_evidence_id: '5', calc_run_id: '9', cohort_n: 8,
  coverage: { start: instant, end: instant, complete: true } };
const answer = (citations: object[]) => ({
  shape: 'trace_work', abstention: null, message: null,
  sentences: [{ finding: 'Sample timing.', badge: 'Observed Practice', citations }],
});

test('the generated client validates every evidence kind and refuses malformed or raw private receipts', async () => {
  let payload = answer([privateReference, said, recorded, workedOut]);
  const client = createOpsClient(fromJSONSchema, { fetch: async () => Response.json(payload) });
  assert.deepEqual(await client.answer({ question: 'Trace work' }), payload);
  for (const bad of [{ ...privateReference, quote: 'private body' }, { ...said, origin: 'mail' },
    { ...recorded, occurred_at: 'yesterday' }, { ...workedOut, cohort_n: 0 },
    { ...workedOut, coverage: { start: instant } }, { ...said, evidence_span_id: 'bad' }]) {
    payload = answer([bad]);
    await assert.rejects(client.answer({ question: 'Trace work' }));
  }
  await assert.rejects(client.answer({ question: '' }));
});

test('the operational proxy routes and read-only tool adapters use the generated contract', async () => {
  for (const path of [
    ['ops', 'answer'], ['ops', 'work', 'ITEM-101'], ['ops', 'needs-attention'],
    ['ops', 'patterns'], ['ops', 'beliefs', '123', 'correct'],
  ]) assert.ok(brainPathAllowed(path));
  for (const path of [['ops', 'work', '..'], ['ops', 'work', 'x/y'], ['ops', 'unlisted'],
    ['interview', 'teams', 'inbound']]) assert.ok(!brainPathAllowed(path));

  const requests: Array<{ path: string; method?: string; body?: BodyInit | null }> = [];
  const tools = opsTools(createOpsClient(fromJSONSchema, {
    fetch: async (input, init) => {
      const path = String(input);
      requests.push({ path, method: init?.method, body: init?.body });
      if (path.includes('/work/')) return Response.json({ timeline: [], dependencies: [] });
      if (path.endsWith('/patterns')) return Response.json({ stage_variances: [], misrouted_asks: [], beliefs: [] });
      return Response.json(answer([recorded]));
    },
  }));
  await tools.trace_work({ code: 'AB 104#' });
  await tools.search_business_knowledge({ question: 'Where is AB 104?' });
  await tools.check_stage_variance();
  await tools.check_stage_variance({ stage: 'PPS approval' });
  assert.deepEqual(requests.map(({ method, path }) => [method, path]), [
    ['GET', '/api/brain/ops/work/AB%20104%23'], ['POST', '/api/brain/ops/answer'],
    ['GET', '/api/brain/ops/patterns'], ['POST', '/api/brain/ops/answer'],
  ]);
  assert.match(String(requests[3]?.body), /stage_variance/);
});

