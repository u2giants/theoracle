import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import { JOIN_REFUSED, JOIN_STARTED } from '../lib/teams-join.ts';

const state = { registered: false, replies: [] as string[], starts: 0 };
(globalThis as Record<string, unknown>).__joinTest = state;
const stubs: Record<string, string> = {
  'next/server': 'export const NextResponse = Response;',
  botbuilder: `
    export const ActivityTypes = { Message: 'message' };
    export const TeamsInfo = { getMember: () => ({ email: 'new@example.test' }) };
    export const TurnContext = { getConversationReference: () => ({}) };`,
  '@/lib/teams-bot-adapter': `
    export const getTeamsBotAdapter = () => ({
      processActivityDirect: (_, activity, turn) =>
        turn({ activity, sendActivity: reply => state.replies.push(reply) })
    });`,
  '@/lib/brain-service': `
    export function brainService(path) {
      if (path === 'interview/teams/inbound') state.registered = true;
      return { status: 200, body: { active: state.registered, handled: false } };
    }`,
  '@/lib/recall': 'export const createRecallLiveBot = () => state.starts++;',
};

registerHooks({
  resolve(name, context, next) {
    if (name in stubs) {
      const source = 'const state = globalThis.__joinTest;\n' + stubs[name];
      return { url: 'data:text/javascript,' + encodeURIComponent(source), shortCircuit: true };
    }
    if (name.startsWith('@/')) return next(new URL('../' + name.slice(2) + '.ts', import.meta.url).href, context);
    return next(name, context);
  },
});

const { POST } = await import('../app/api/teams/bot/messages/route.ts');

test('a join request cannot register its own sender', async () => {
  const saved = process.env;
  process.env = { ...saved, BRAIN_BASE_URL: 'https://brain.test', BRAIN_SHARED_TOKEN: 'test',
    RECALL_REALTIME_WEBHOOK_URL: 'https://oracle.test/recall' };
  try {
    const send = (text: string) => POST(new Request('https://oracle.test', {
      method: 'POST', body: JSON.stringify({ type: 'message', from: { id: 'new' }, text }),
    }));
    const join = 'join https://teams.microsoft.com/meet/123';
    await send(join);
    assert.equal(state.registered, false);
    assert.deepEqual(state.replies, [JOIN_REFUSED]);
    assert.equal(state.starts, 0);

    await send('hi');
    assert.equal(state.registered, true);
    await send(join);
    assert.equal(state.replies.at(-1), JOIN_STARTED);
    assert.equal(state.starts, 1);
  } finally {
    process.env = saved;
  }
});
