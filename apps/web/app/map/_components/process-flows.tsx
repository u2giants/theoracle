'use client';

import Link from 'next/link';
import { type CSSProperties, useEffect, useState } from 'react';
import { LoadState, SourceChip } from './bits';
import { brainGet } from './brain';

// #520 E5: documented processes. Only repeated work is drawn here; a flow that
// describes one job is counted, never shown as "how we work".

type Named = { id: string; name: string; type: string };
// Nobody reads single emails, Teams messages or their files: those are only counted.
export type FoundSource = { id: string; title?: string; raw_withheld?: boolean };
type FlowStep = {
  n: number;
  name: string;
  performer: Named | null;
  system: Named | null;
  input: string;
  output: string;
  decision: string;
  branch_of: number | null;
  branch_label: string;
  ends_process: boolean;
  sources: FoundSource[];
};
type Flow = {
  id: string;
  title: string;
  trigger: string;
  outcome: string;
  function: { id: string; name: string; key: string } | null;
  steps: FlowStep[];
};
type FlowSummary = {
  id: string;
  title: string;
  function: { name: string } | null;
  step_count: number;
  steps_without_performer: number;
  source_count: number;
};
type Chain = {
  stages: { key: string; name: string; flows: FlowSummary[] }[];
  links: { from: string; to: string; known: boolean }[];
};
type FlowList = { flows: FlowSummary[]; single_jobs: number; not_read_yet: number };

const UNKNOWN_LANE = 'Not known who';

export function useBrain<T>(path: string): { data: T | null; error: string | null } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    brainGet<T>(path)
      .then((body) => live && setData(body))
      .catch((e: Error) => {
        // The site can be newer than Oracle itself for a short while.
        const waiting = e.message === 'Not Found';
        if (live) setError(waiting ? 'this page is waiting for the next Oracle update' : e.message);
      });
    return () => {
      live = false;
    };
  }, [path]);
  return { data, error };
}

export function FoundIn({ sources }: { sources: FoundSource[] }) {
  const titled = sources.filter((s): s is { id: string; title: string } => Boolean(s.title) && !s.raw_withheld);
  const hidden = sources.length - titled.length;
  return (
    <details className="text-xs">
      <summary className="cursor-pointer underline" data-testid="found-in">
        {sources.length} source{sources.length === 1 ? '' : 's'}
      </summary>
      <div className="mt-1 flex flex-wrap gap-1">
        {titled.map((s) => (
          <SourceChip key={s.id} source={s} />
        ))}
        {hidden > 0 && (
          <span className="text-muted-foreground">
            {hidden} private message{hidden === 1 ? '' : 's'} or file{hidden === 1 ? '' : 's'}
          </span>
        )}
      </div>
    </details>
  );
}

function StepCard({ step, who, lane, row }: { step: FlowStep; who: string; lane: number; row: number }) {
  return (
    <li
      className={`space-y-1 rounded border p-3 md:[grid-column:var(--lane)] md:[grid-row:var(--row)] ${
        step.decision ? 'border-amber-500' : ''
      }`}
      style={{ '--lane': lane, '--row': row } as CSSProperties}
      data-testid="flow-step"
    >
      <p className="text-sm font-medium">
        {step.n}. {step.name}
      </p>
      <p className="text-xs md:sr-only">{who}</p>
      {step.branch_of !== null && (
        <p className="text-xs" data-testid="flow-branch">
          {step.branch_label ? `If “${step.branch_label}”, after` : 'After'} the decision in step{' '}
          {step.branch_of}
        </p>
      )}
      {step.decision && (
        <p className="text-xs">
          <span className="font-medium">Decides:</span> {step.decision}
        </p>
      )}
      {step.input && <p className="text-xs">Receives: {step.input}</p>}
      {step.output && <p className="text-xs">Produces: {step.output}</p>}
      {step.system && <p className="text-xs">In: {step.system.name}</p>}
      <FoundIn sources={step.sources} />
    </li>
  );
}

export function ProcessFlow({ flowId }: { flowId: string }) {
  const { data, error } = useBrain<{ flow: Flow }>(`flows/${encodeURIComponent(flowId)}`);
  const flow = data?.flow;
  const lanes = flow
    ? [...new Set(flow.steps.map((s) => s.performer?.name ?? UNKNOWN_LANE))].sort(
        (a, b) => Number(a === UNKNOWN_LANE) - Number(b === UNKNOWN_LANE),
      )
    : [];
  return (
    <main className="mx-auto max-w-7xl space-y-4 p-6" data-testid="process-flow">
      <Link href="/map/flow" className="text-sm underline">
        ← How the company runs
      </Link>
      <LoadState error={error} loading={!flow && !error} />
      {flow && (
        <>
          <div className="flex items-start justify-between gap-3">
            <h1 className="text-2xl font-semibold">{flow.title}</h1>
            <button
              type="button"
              onClick={() => window.print()}
              className="rounded border px-3 py-1 text-sm print:hidden"
            >
              Print as a draft procedure
            </button>
          </div>
          <p className="hidden text-sm font-medium print:block">
            Draft procedure. Oracle wrote it from what people do. Nobody has approved it yet.
          </p>
          {flow.function && (
            <Link className="text-sm underline" href={`/map/function/${flow.function.key}`}>
              {flow.function.name}
            </Link>
          )}
          <p className="text-sm">
            <span className="font-medium">Starts when:</span>{' '}
            {flow.trigger || <span className="text-red-700">not known yet</span>}
          </p>
          <div className="overflow-x-auto">
            <ol
              className="grid gap-2 md:grid-cols-[repeat(var(--lanes),minmax(12rem,1fr))]"
              style={{ '--lanes': lanes.length } as CSSProperties}
            >
              {lanes.map((lane, i) => (
                <li
                  key={lane}
                  role="presentation"
                  className="hidden border-b pb-1 text-sm font-semibold md:block"
                  style={{ gridColumn: i + 1, gridRow: 1 }}
                  data-testid="flow-lane"
                >
                  {lane}
                </li>
              ))}
              {flow.steps.map((step, i) => {
                const who = step.performer?.name ?? UNKNOWN_LANE;
                return (
                  <StepCard
                    key={step.n}
                    step={step}
                    who={who}
                    lane={lanes.indexOf(who) + 1}
                    row={i + 2}
                  />
                );
              })}
            </ol>
          </div>
          <p className="text-sm">
            <span className="font-medium">Ends with:</span>{' '}
            {flow.outcome || <span className="text-red-700">not known yet</span>}
          </p>
        </>
      )}
    </main>
  );
}

function FlowList({ flows }: { flows: FlowSummary[] }) {
  return (
    <ul className="space-y-1 text-sm">
      {flows.map((flow) => (
        <li key={flow.id}>
          <Link className="underline" href={`/map/flow/${flow.id}`} data-testid="flow-link">
            {flow.title}
          </Link>{' '}
          <span className="text-xs text-muted-foreground">
            {flow.step_count} steps, {flow.source_count} source{flow.source_count === 1 ? '' : 's'}
            {flow.steps_without_performer > 0 &&
              `, ${flow.steps_without_performer} with nobody named`}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function CompanyFlows() {
  const { data: chain, error: chainError } = useBrain<Chain>('flows/company');
  const { data: list, error: listError } = useBrain<FlowList>('flows');
  const error = chainError ?? listError;
  const inChain = new Set(chain?.stages.flatMap((s) => s.flows.map((f) => f.id)));
  const others = list?.flows.filter((f) => !inChain.has(f.id)) ?? [];
  return (
    <main className="mx-auto max-w-4xl space-y-4 p-6" data-testid="company-flows">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <h1 className="text-2xl font-semibold">How the company runs</h1>
      <LoadState error={error} loading={(!chain || !list) && !error} />
      {chain && list && (
        <>
          <ol className="space-y-2">
            {chain.stages.map((stage, i) => {
              const link = chain.links[i];
              return (
                <li key={stage.key} data-testid="company-stage">
                  <div className="rounded border p-3">
                    <h2 className="font-medium">
                      {i + 1}. {stage.name}
                    </h2>
                    {stage.flows.length > 0 ? (
                      <FlowList flows={stage.flows} />
                    ) : (
                      <p className="text-sm text-red-700" data-testid="stage-unknown">
                        No repeated process found for this stage yet.
                      </p>
                    )}
                  </div>
                  {link && !link.known && (
                    <p className="pl-3 pt-1 text-xs text-red-700" data-testid="link-unknown">
                      ↓ How this hands over to the next stage is not known yet.
                    </p>
                  )}
                </li>
              );
            })}
          </ol>
          {others.length > 0 && (
            <section className="space-y-1">
              <h2 className="font-medium">Other processes</h2>
              <FlowList flows={others} />
            </section>
          )}
          <p className="text-xs text-muted-foreground">
            {list.single_jobs} recorded flows describe one job only and are left out.
            {list.not_read_yet > 0 && ` ${list.not_read_yet} are still to be read.`}
          </p>
        </>
      )}
    </main>
  );
}
