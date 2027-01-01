import type { AnswerRequest } from '@oracle/shared';

type ReadOps<A, W, P> = {
  answer: (request: AnswerRequest) => A;
  followWork: (code: string) => W;
  patterns: () => P;
};

// The transport supplies its authenticated, budget-checked client.
export function opsTools<A, W, P>(client: ReadOps<A, W, P>) {
  return {
    search_business_knowledge: (request: AnswerRequest) => client.answer(request),
    trace_work: ({ code }: { code: string }) => client.followWork(code),
    check_stage_variance: ({ stage }: { stage?: string } = {}) =>
      stage ? client.answer({ question: stage, shape: 'stage_variance' }) : client.patterns(),
  };
}


export function dispatchOpsMcp(
  body: string, forward: (body: string) => Promise<Response>,
): Promise<Response> {
  // The Brain owns authentication, budgets, validation and JSON-RPC error responses.
  // Discovery, batches and invalid messages use the same transport.
  type Envelope = {
    method?: string;
    params?: { name?: string; arguments?: { name?: string; arguments?: unknown } };
  };
  let request: Envelope | null;
  try {
    request = JSON.parse(body);
  } catch {
    return forward(body);
  }

  const params = request?.params;
  const invocation = request?.method === 'tools/call' && params?.name === 'invoke_tool'
    ? params.arguments
    : undefined;
  const args = invocation?.arguments;
  if (!invocation || typeof args !== 'object' || args === null || Array.isArray(args)) return forward(body);

  const send = (input: unknown) => forward(JSON.stringify({
    ...request, params: { ...params, arguments: { ...invocation, arguments: input } },
  }));
  const tools = opsTools({
    answer: (input) => send(invocation.name === 'check_stage_variance' ? { ...args, stage: input.question } : input),
    followWork: (code) => send({ ...args, code }),
    patterns: () => send(args),
  });

  switch (invocation.name) {
    case 'search_business_knowledge':
      return tools.search_business_knowledge(args as AnswerRequest);
    case 'trace_work':
      return tools.trace_work(args as { code: string });
    case 'check_stage_variance':
      return tools.check_stage_variance(args as { stage?: string });
    default:
      return forward(body);
  }
}
