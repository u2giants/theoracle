'use client';

import Link from 'next/link';
import { LoadState } from './bits';
import { FoundIn, type FoundSource, useBrain } from './process-flows';

// #520 I1/I2: bottlenecks counted from the documented processes, widest first.

export type Insight = {
  id: string;
  kind: string;
  title: string;
  detail: string;
  flows: { id: string; title: string; steps: number[] }[];
  members: { id: string; name: string; function: string }[];
  sources: FoundSource[];
};

function InsightCard({ insight }: { insight: Insight }) {
  return (
    <li className="space-y-2 rounded border p-4" data-testid="insight">
      <h2 className="font-semibold">{insight.title}</h2>
      {insight.detail && <p className="max-w-3xl text-sm">{insight.detail}</p>}
      {insight.members.length > 0 && (
        <ul className="list-disc pl-5 text-sm">
          {insight.members.map((m) => (
            <li key={m.id}>
              {m.function}: {m.name}
            </li>
          ))}
        </ul>
      )}
      {insight.flows.length > 0 && (
        <ul className="text-sm">
          {insight.flows.map((flow) => (
            <li key={flow.id}>
              <Link href={`/map/flow/${flow.id}`} className="underline">
                {flow.title}
              </Link>
              , step{flow.steps.length === 1 ? '' : 's'} {flow.steps.join(', ')}
            </li>
          ))}
        </ul>
      )}
      <FoundIn sources={insight.sources} />
    </li>
  );
}

export function InsightsView() {
  const { data, error } = useBrain<{ insights: Insight[] }>('insights');
  return (
    <main className="mx-auto max-w-5xl space-y-4 p-6">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <h1 className="text-2xl font-semibold">Bottlenecks and weak points</h1>
      <p className="max-w-3xl text-sm">
        Counted from the documented processes, the widest first. One may only mean Oracle has not
        heard from everyone yet.
      </p>
      {!data ? (
        <LoadState error={error} loading={!error} />
      ) : data.insights.length === 0 ? (
        <p className="text-sm">None found yet.</p>
      ) : (
        <ul className="space-y-3">
          {data.insights.map((insight) => (
            <InsightCard key={insight.id} insight={insight} />
          ))}
        </ul>
      )}
    </main>
  );
}
