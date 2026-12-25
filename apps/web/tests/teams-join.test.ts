// Only confirmed active employees may bring the recorder into a meeting (#2083).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getTeamsBotAdapter } from '../lib/teams-bot-adapter.ts';
import {
  JOIN_FAILED,
  JOIN_STARTED,
  mayStartRecorder,
  startRecorder,
  type EmployeeCheck,
} from '../lib/teams-join.ts';

const OWN = '00000000-0000-4000-8000-00000000000a';
const OTHER = '00000000-0000-4000-8000-00000000000b';
const sender = { email: 'employee@test.invalid' };
const answer =
  (status: number, body: { active?: unknown } | null): EmployeeCheck =>
  async () => ({ status, body });
const active = answer(200, { active: true });

test('join allows an active employee', async () => {
  assert.equal(await mayStartRecorder(sender, [OWN.toUpperCase(), undefined], OWN, active), true);
  assert.equal(await mayStartRecorder(sender, [], undefined, active), true);
});

test('join refuses a non-employee', async () => {
  assert.equal(await mayStartRecorder(sender, [OWN], OWN, answer(200, { active: false })), false);
  assert.equal(await mayStartRecorder(sender, [OWN], OWN, answer(200, { active: 'true' })), false);
});

test('join refuses a sender from another company', async () => {
  // The refusal must come before the check, not from a check that threw.
  let asked = 0;
  const counting: EmployeeCheck = async () => {
    asked += 1;
    return { status: 200, body: { active: true } };
  };
  assert.equal(await mayStartRecorder(sender, [OWN, OTHER], OWN, counting), false);
  assert.equal(asked, 0);
});

test('join refuses when identity is unknown', async () => {
  assert.equal(await mayStartRecorder(null, [OWN], OWN, active), false);
});

test('join refuses when the check fails', async () => {
  for (const [status, body] of [
    [401, null],
    [404, null],
    [500, { active: true }],
    [200, null],
  ] as const) {
    assert.equal(await mayStartRecorder(sender, [OWN], OWN, answer(status, body)), false);
  }
  const timeout: EmployeeCheck = async () => {
    throw new Error('timed out');
  };
  assert.equal(await mayStartRecorder(sender, [OWN], OWN, timeout), false);
});

test('join error message hides provider detail', async () => {
  const logged: unknown[] = [];
  const failure = new Error('Recall create bot failed (400): internal detail');
  const reply = await startRecorder(
    () => Promise.reject(failure),
    (err) => logged.push(err),
  );
  assert.equal(reply, JOIN_FAILED);
  assert.doesNotMatch(reply, /Recall|internal|400/);
  assert.deepEqual(logged, [failure]);
  assert.equal(await startRecorder(async () => ({}), () => assert.fail()), JOIN_STARTED);
});

test('bot adapter requires a tenant in production', () => {
  const saved = { ...process.env };
  try {
    process.env.MICROSOFT_BOT_APP_ID = OWN;
    process.env.MICROSOFT_BOT_APP_PASSWORD = 'made-up-for-this-test';
    process.env.VERCEL_ENV = 'production';
    delete process.env.MICROSOFT_BOT_TENANT_ID;
    assert.throws(() => getTeamsBotAdapter(), /MICROSOFT_BOT_TENANT_ID is required/);
    process.env.MICROSOFT_BOT_TENANT_ID = OWN;
    assert.ok(getTeamsBotAdapter());
  } finally {
    process.env = saved;
  }
});
