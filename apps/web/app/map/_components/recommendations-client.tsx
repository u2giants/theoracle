'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { Button } from '@/components/ui/button';
import { LoadState, SourceChip } from './bits';
import { brainGet, brainPost, type SourceRef } from './brain';

// Recommendations page (plan step 13): the most worthwhile card first; admins
// record the decision, and Oracle checks the result itself 30, 60 and 90 days
// after a card is marked done (#520 I3). Rejected cards disappear.

type Explanation = { hypothesis: string; support: SourceRef[]; against: SourceRef[] };
type Option = {
  option: string;
  effort: string;
  risk: string;
  includes_no_change: boolean;
  support?: SourceRef[];
};
type Experiment = {
  change: string;
  metric: string;
  baseline_needed: boolean;
  review_after_days: number;
  owner_role: string;
  support?: SourceRef[];
};
type Check = {
  after_days: number;
  due_at: string;
  checked_at: string | null;
  verdict: 'better' | 'same' | 'worse' | 'unknown' | null;
  summary: string | null;
};
type Decision = { note?: string; owner?: string; target_date?: string };
type Recommendation = {
  id: string;
  community_id: string | null;
  community_title: string | null;
  problem: string;
  explanations: Explanation[];
  options: Option[];
  experiment: Experiment;
  status: string;
  source_count: number;
  sources: SourceRef[];
  // Absent until the brain that sends them is released.
  owner?: string | null;
  target_date?: string | null;
  decision_note?: string | null;
  weak_point?: {
    id: string;
    title: string;
    flows: { id: string; title: string; steps: number[] }[];
  } | null;
  size?: string | null;
  history?: { status: string; note: string | null; at: string }[];
  checks?: Check[];
};

const ACTIONS: { status: string; label: string }[] = [
  { status: 'accepted', label: 'Accept' },
  { status: 'rejected', label: 'Reject' },
  { status: 'running', label: 'Running' },
  { status: 'implemented', label: 'Done' },
];
const STATUS: Record<string, string> = { implemented: 'done', measured: 'result measured' };
const VERDICT: Record<string, string> = {
  better: 'Better',
  same: 'No clear change',
  worse: 'Worse',
  unknown: 'Cannot tell',
};
const day = (iso: string) =>
  new Date(iso).toLocaleDateString('en-US', {
    timeZone: 'America/New_York',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  });

function Sources({ sources }: { sources?: SourceRef[] }) {
  if (!sources?.length) return null;
  return (
    <details className="text-xs">
      <summary className="cursor-pointer underline">
        {sources.length} {sources.length === 1 ? 'source' : 'sources'}
      </summary>
      <span className="mt-1 inline-flex flex-wrap gap-1">
        {sources.map((source) => (
          <SourceChip key={source.id} source={source} />
        ))}
      </span>
    </details>
  );
}

function Card({
  rec,
  isAdmin,
  onStatus,
}: {
  rec: Recommendation;
  isAdmin: boolean;
  onStatus: (id: string, status: string, decision: Decision) => void;
}) {
  const exp = rec.experiment;
  const [owner, setOwner] = useState(rec.owner ?? '');
  const [date, setDate] = useState(rec.target_date ?? '');
  const [note, setNote] = useState('');
  return (
    <article data-testid="recommendation" className="space-y-3 rounded border p-4">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <h2 className="font-semibold">{rec.problem}</h2>
        <span className="text-xs text-muted-foreground" data-testid="recommendation-status">
          {rec.source_count} sources · {STATUS[rec.status] ?? rec.status}
        </span>
      </header>
      {rec.community_id && rec.community_title && (
        <p className="text-xs">
          Area:{' '}
          <Link className="underline" href={`/map/community/${rec.community_id}`}>
            {rec.community_title}
          </Link>
        </p>
      )}
      {rec.weak_point && (
        <p className="text-xs" data-testid="recommendation-weak-point">
          Solves:{' '}
          <Link className="underline" href="/map/insights">
            {rec.weak_point.title}
          </Link>
          {rec.weak_point.flows.map((flow) => (
            <span key={flow.id}>
              {' '}
              · {flow.title}, step {flow.steps.join(', ')}
            </span>
          ))}
        </p>
      )}
      {rec.size && (
        <p className="text-sm" data-testid="recommendation-size">
          {rec.size}{' '}
          <Link className="underline" href="/map/metrics">
            What this counts
          </Link>
        </p>
      )}
      <section>
        <h3 className="text-sm font-medium">Possible explanations</h3>
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {rec.explanations.map((item, index) => (
            <li key={index}>
              {item.hypothesis}
              {item.support.length > 0 && (
                <span className="ml-1 inline-flex flex-wrap gap-1">
                  <span className="text-xs text-green-700">for:</span>
                  {item.support.map((source) => (
                    <SourceChip key={source.id} source={source} />
                  ))}
                </span>
              )}
              {item.against.length > 0 && (
                <span className="ml-1 inline-flex flex-wrap gap-1">
                  <span className="text-xs text-red-700">against:</span>
                  {item.against.map((source) => (
                    <SourceChip key={source.id} source={source} />
                  ))}
                </span>
              )}
            </li>
          ))}
        </ul>
      </section>
      <section>
        <h3 className="text-sm font-medium">Options</h3>
        <ul className="list-disc space-y-1 pl-5 text-sm" data-testid="recommendation-options">
          {rec.options.map((item, index) => (
            <li key={index}>
              {item.option}{' '}
              <span className="text-xs text-muted-foreground">
                effort {item.effort}
                {item.risk ? ` · risk: ${item.risk}` : ''}
              </span>
              <Sources sources={item.support} />
            </li>
          ))}
        </ul>
      </section>
      {!!exp.support?.length && (
        <section className="text-sm">
          <h3 className="font-medium">Try first</h3>
          <p>{exp.change}</p>
          <p className="text-xs text-muted-foreground">
            Measure: {exp.metric}
            {exp.baseline_needed ? ' · no baseline in the data yet' : ''} · review after{' '}
            {exp.review_after_days} days · owner: {exp.owner_role || 'not named'}
          </p>
          <Sources sources={exp.support} />
        </section>
      )}
      {(rec.owner || rec.target_date || rec.decision_note) && (
        <p className="text-sm" data-testid="recommendation-decision">
          {[
            rec.owner && `Owner: ${rec.owner}`,
            rec.target_date && `By ${day(`${rec.target_date}T12:00:00Z`)}`,
            rec.decision_note,
          ]
            .filter(Boolean)
            .join(' · ')}
        </p>
      )}
      {!!rec.checks?.length && (
        <section className="text-sm" data-testid="recommendation-checks">
          <h3 className="font-medium">Did it work?</h3>
          <ul className="list-disc space-y-1 pl-5">
            {rec.checks.map((check) => (
              <li key={check.after_days}>
                After {check.after_days} days:{' '}
                {check.checked_at ? (
                  <>
                    <strong>{VERDICT[check.verdict ?? 'unknown']}.</strong> {check.summary}
                  </>
                ) : (
                  `Oracle checks this on ${day(check.due_at)}.`
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      {!!rec.history?.length && (
        <details className="text-xs">
          <summary className="cursor-pointer underline">History</summary>
          <ul className="mt-1 list-disc pl-5">
            {rec.history.map((event, index) => (
              <li key={index}>
                {day(event.at)}: {STATUS[event.status] ?? event.status}
                {event.note ? `. ${event.note}` : ''}
              </li>
            ))}
          </ul>
        </details>
      )}
      {isAdmin && (
        <div className="flex flex-wrap items-end gap-2">
          <label className="text-xs">
            Owner
            <input
              className="mt-1 block rounded border bg-background px-2 py-1 text-sm"
              value={owner}
              maxLength={200}
              onChange={(event) => setOwner(event.target.value)}
            />
          </label>
          <label className="text-xs">
            Finish by
            <input
              type="date"
              className="mt-1 block rounded border bg-background px-2 py-1 text-sm"
              value={date}
              onChange={(event) => setDate(event.target.value)}
            />
          </label>
          <label className="grow text-xs">
            Why
            <input
              className="mt-1 block w-full rounded border bg-background px-2 py-1 text-sm"
              value={note}
              maxLength={2000}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>
          {ACTIONS.map((action) => (
            <Button
              key={action.status}
              size="sm"
              variant={rec.status === action.status ? 'default' : 'outline'}
              onClick={() => {
                onStatus(rec.id, action.status, {
                  note: note || undefined,
                  owner: owner || undefined,
                  target_date: date || undefined,
                });
                setNote('');
              }}
            >
              {action.label}
            </Button>
          ))}
        </div>
      )}
    </article>
  );
}

export function RecommendationsClient({ isAdmin }: { isAdmin: boolean }) {
  const [recs, setRecs] = useState<Recommendation[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  const load = useCallback(() => setReloads((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    brainGet<{ recommendations: Recommendation[] }>('recommendations')
      .then((body) => {
        if (cancelled) return;
        setRecs(body.recommendations);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled)
          setError(err instanceof Error ? err.message : 'could not load recommendations');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [reloads]);

  async function setStatus(id: string, status: string, decision: Decision) {
    setMessage(null);
    try {
      await brainPost(`recommendations/${id}/status`, { status, ...decision });
      load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'could not update');
    }
  }

  return (
    <main className="mx-auto max-w-5xl space-y-4 p-6">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-semibold">Recommendations</h1>
        <Link className="text-sm underline" href="/map">
          Back to the map
        </Link>
      </header>
      <LoadState error={error} loading={loading} />
      {message && <p className="text-sm text-red-700">{message}</p>}
      {recs && recs.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No recommendations yet. They appear after the map is rebuilt.
        </p>
      )}
      <div className="space-y-4" data-testid="recommendations">
        {recs?.map((rec) => (
          <Card key={rec.id} rec={rec} isAdmin={isAdmin} onStatus={setStatus} />
        ))}
      </div>
    </main>
  );
}
