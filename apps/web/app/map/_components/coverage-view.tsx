'use client';

import Link from 'next/link';
import { useState } from 'react';
import { LoadState } from './bits';
import { brainPost } from './brain';
import { useBrain } from './process-flows';

// #520 F1/F6: what Oracle knows about each function, and what it still has to learn.

type Coverage = {
  functions: {
    function_id: string;
    name: string;
    score: number;
    parts: { key: string; value: number; reason: string }[];
    open_gaps: number;
  }[];
  processes?: {
    id: string;
    title: string;
    function_id: string | null;
    score: number;
    reasons: string;
  }[];
  gaps: {
    id: string;
    question: string;
    why: string;
    function_id: string | null;
    target_role: string;
    flow_id: string | null;
  }[];
};

const SHOWN = 5;

function GapList({ gaps, isAdmin }: { gaps: Coverage['gaps']; isAdmin: boolean }) {
  const [gone, setGone] = useState<string[]>([]);
  const [all, setAll] = useState(false);
  const [error, setError] = useState('');
  const open = gaps.filter((g) => !gone.includes(g.id));

  async function dismiss(id: string) {
    setError('');
    try {
      await brainPost(`gaps/${id}/dismiss`, {});
      setGone((ids) => [...ids, id]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'That did not work');
    }
  }

  if (open.length === 0) return <p className="text-sm">No open questions.</p>;
  return (
    <>
      <ul className="space-y-2 text-sm">
        {open.slice(0, all ? undefined : SHOWN).map((gap) => (
          <li key={gap.id} className="flex items-start justify-between gap-3" data-testid="gap">
            <div>
              <p>
                {gap.flow_id ? (
                  <Link href={`/map/flow/${gap.flow_id}`} className="underline">
                    {gap.question}
                  </Link>
                ) : (
                  gap.question
                )}
              </p>
              <p className="text-xs text-muted-foreground">
                {gap.why}
                {gap.target_role && ` Likely to know: ${gap.target_role}.`}
              </p>
            </div>
            {isAdmin && (
              <button
                type="button"
                onClick={() => dismiss(gap.id)}
                className="shrink-0 rounded border px-2 py-0.5 text-xs"
                aria-label={`Does not matter: ${gap.question}`}
              >
                Does not matter
              </button>
            )}
          </li>
        ))}
      </ul>
      {open.length > SHOWN && (
        <button type="button" onClick={() => setAll(!all)} className="text-sm underline">
          {all ? 'Show fewer' : `Show all ${open.length}`}
        </button>
      )}
      <p role="status" className="text-sm text-red-700">
        {error}
      </p>
    </>
  );
}

type Asked = { question: string; times: number; answered: number; people: number };

// #520 H4: only an admin sees what colleagues ask.
function KeptAsking() {
  const { data } = useBrain<{ asked: Asked[] }>('conversations/asked');
  if (!data?.asked?.length) return null;
  return (
    <section className="space-y-2 rounded border p-4" data-testid="kept-asking">
      <h2 className="font-semibold">What people keep asking</h2>
      <ul className="space-y-1 text-sm">
        {data.asked.map((item) => (
          <li key={item.question}>
            {item.question}{' '}
            <span className="text-muted-foreground">
              {item.times} times by {item.people} {item.people === 1 ? 'person' : 'people'},
              answered {item.answered}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function ProcessScores({ processes }: { processes: NonNullable<Coverage['processes']> }) {
  if (processes.length === 0) return null;
  return (
    <details className="text-sm">
      <summary className="cursor-pointer">
        How well each process is known ({processes.length})
      </summary>
      <ul className="mt-2 space-y-1">
        {processes.map((p) => (
          <li key={p.id} data-testid="process-score">
            <Link href={`/map/flow/${p.id}`} className="underline">
              {p.title}
            </Link>{' '}
            <span className="tabular-nums">{p.score} of 100</span>
            <span className="block text-xs text-muted-foreground">{p.reasons}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function CoverageView({ isAdmin }: { isAdmin: boolean }) {
  const { data, error } = useBrain<Coverage>('coverage');
  const company = data?.gaps.filter((g) => !g.function_id) ?? [];
  return (
    <main className="mx-auto max-w-5xl space-y-4 p-6">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <h1 className="text-2xl font-semibold">What Oracle still has to learn</h1>
      {!data ? (
        <LoadState error={error} loading={!error} />
      ) : (
        <>
          {data.functions.length === 0 && data.gaps.length === 0 && (
            <p className="text-sm">Not counted yet.</p>
          )}
          {isAdmin && <KeptAsking />}
          {company.length > 0 && (
            <section className="space-y-2 rounded border p-4">
              <h2 className="font-semibold">Across the company</h2>
              <GapList gaps={company} isAdmin={isAdmin} />
              <ProcessScores processes={(data.processes ?? []).filter((p) => !p.function_id)} />
            </section>
          )}
          {data.functions.map((fn) => (
            <section
              key={fn.function_id}
              className="space-y-3 rounded border p-4"
              data-testid="coverage"
            >
              <h2 className="flex justify-between gap-3 font-semibold">
                <span>{fn.name}</span>
                <span className="tabular-nums">{fn.score} of 100 known</span>
              </h2>
              <p className="text-sm">{fn.parts.map((p) => p.reason).join(' · ')}</p>
              <GapList
                gaps={data.gaps.filter((g) => g.function_id === fn.function_id)}
                isAdmin={isAdmin}
              />
              <ProcessScores
                processes={(data.processes ?? []).filter((p) => p.function_id === fn.function_id)}
              />
            </section>
          ))}
        </>
      )}
    </main>
  );
}
