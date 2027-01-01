import type { OpsClient } from '@oracle/shared';

type ReadOps = Pick<OpsClient, 'answer' | 'followWork' | 'patterns'>;

// The transport supplies its authenticated, budget-checked client.
export function opsTools(client: ReadOps) {
  return {
    search_business_knowledge: ({ question }: { question: string }) => client.answer({ question }),
    trace_work: ({ code }: { code: string }) => client.followWork(code),
    check_stage_variance: ({ stage }: { stage?: string } = {}) =>
      stage ? client.answer({ question: stage, shape: 'stage_variance' }) : client.patterns(),
  };
}

