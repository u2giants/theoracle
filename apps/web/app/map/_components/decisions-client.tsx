'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { LoadState } from './bits';
import { brainGet, brainPatch, sourceHref } from './brain';

// #768 Step 4.2: the decision precedent ledger. Each record shows its
// verbatim quote and a clickable source chip; admins can mark it superseded
// or reverted. A "policy changed" badge marks records whose policy source has
// since been replaced by a newer version.

export type DecisionRow = {
  id: string;
  kind: 'decision' | 'approval' | 'exception' | 'override' | 'rule';
  title: string;
  summary: string;
  condition_text: string | null;
  rationale_text: string | null;
  outcome_text: string | null;
  lifecycle_state: 'active' | 'superseded' | 'reverted';
  superseded_by: string | null;
  decided_at: string | null;
  decided_at_precision: 'timestamp' | 'date_only';
  quote: string;
  source_id: string;
  chunk_id: string;
  source_title: string;
  function_id: string | null;
  function_name: string | null;
  subject_name: string | null;
  decider_name: string | null;
  decider_role_name: string | null;
  policy_title: string | null;
  policy_stale: boolean;
  repeats?: { conversations: number; first: string | null; last: string | null } | null;
};

const KINDS = ['decision', 'approval', 'exception', 'override', 'rule'] as const;
const STATES = ['active', 'superseded', 'reverted'] as const;

function day(row: DecisionRow): string {
  if (!row.decided_at) return 'date unknown';
  return row.decided_at.slice(0, 10);
}

export function DecisionsClient({ isAdmin }: { isAdmin: boolean }) {
  const [rows, setRows] = useState<DecisionRow[] | null>(null);
  const [stale, setStale] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [kind, setKind] = useState('');
  const [state, setState] = useState('active');
  const [functionId, setFunctionId] = useState('');
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    const params = new URLSearchParams();
    if (kind) params.set('kind', kind);
    if (state) params.set('lifecycle_state', state);
    if (functionId) params.set('function_id', functionId);
    const query = params.toString();
    brainGet<{ decisions: DecisionRow[]; stale_precedents: number }>(
      `decisions${query ? `?${query}` : ''}`,
    )
      .then((body) => {
        setRows(body.decisions);
        setStale(body.stale_precedents);
        setError(null);
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : 'load failed'));
  }, [kind, state, functionId]);

  useEffect(() => {
    load();
  }, [load]);

  async function change(row: DecisionRow, next: 'active' | 'reverted' | 'superseded') {
    let supersededBy: string | null = null;
    if (next === 'superseded') {
      supersededBy = window.prompt('ID of the newer decision (leave empty if none)') || null;
    }
    setBusy(row.id);
    try {
      await brainPatch(`decisions/${encodeURIComponent(row.id)}`, {
        lifecycle_state: next,
        ...(supersededBy ? { superseded_by: supersededBy } : {}),
      });
      load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'update failed');
    } finally {
      setBusy(null);
    }
  }

  const functions = Array.from(
    new Map(
      (rows ?? [])
        .filter((row) => row.function_id)
        .map((row) => [row.function_id as string, row.function_name ?? row.function_id]),
    ),
  );

  return (
    <div className="space-y-4" data-testid="decisions-page">
      <div>
        <h1 className="text-xl font-semibold" data-testid="decisions-title">
          Decisions, approvals and exceptions
        </h1>
        <p className="text-sm text-muted-foreground">
          Precedents found in company records, each with the exact words it came from.
        </p>
        {stale > 0 && (
          <p className="mt-1 text-sm text-amber-700" data-testid="decisions-stale-count">
            {stale} active {stale === 1 ? 'decision relies' : 'decisions rely'} on a policy that
            has since changed.
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-2 text-sm">
        <select
          aria-label="Kind"
          className="rounded border px-2 py-1"
          value={kind}
          onChange={(e) => setKind(e.target.value)}
          data-testid="decisions-kind"
        >
          <option value="">All kinds</option>
          {KINDS.map((k) => (
            <option key={k} value={k}>
              {k}
            </option>
          ))}
        </select>
        <select
          aria-label="State"
          className="rounded border px-2 py-1"
          value={state}
          onChange={(e) => setState(e.target.value)}
          data-testid="decisions-state"
        >
          <option value="">All states</option>
          {STATES.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        <select
          aria-label="Function"
          className="rounded border px-2 py-1"
          value={functionId}
          onChange={(e) => setFunctionId(e.target.value)}
        >
          <option value="">All functions</option>
          {functions.map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
      </div>
      {!rows ? (
        <LoadState error={error} loading={!error} />
      ) : (
        <>
          {error && <p className="text-sm text-red-700">{error}</p>}
          {rows.length === 0 && (
            <p className="text-sm text-muted-foreground" data-testid="decisions-empty">
              No decisions match.
            </p>
          )}
          <ul className="space-y-3">
            {rows.map((row) => (
              <li
                key={row.id}
                className="rounded border-l-4 border-sky-400 bg-sky-50 p-3"
                data-testid="decision-row"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded bg-white px-1.5 text-xs font-medium uppercase">
                    {row.kind}
                  </span>
                  <span className="text-sm font-medium">{row.title}</span>
                  <span className="text-xs text-muted-foreground">{day(row)}</span>
                  {row.lifecycle_state !== 'active' && (
                    <span className="text-xs text-muted-foreground">{row.lifecycle_state}</span>
                  )}
                  {row.policy_stale && (
                    <span
                      className="rounded bg-amber-200 px-1.5 text-xs"
                      data-testid="decision-policy-stale"
                    >
                      policy changed since
                    </span>
                  )}
                </div>
                <p className="mt-1 text-sm">{row.summary}</p>
                {row.repeats && (
                  <p className="mt-1 text-xs text-muted-foreground" data-testid="decision-repeats">
                    Sent in {row.repeats.conversations}{' '}
                    {row.repeats.conversations === 1 ? 'conversation' : 'conversations'}
                    {row.repeats.first && `, first ${row.repeats.first.slice(0, 10)}`}
                    {row.repeats.last && `, last ${row.repeats.last.slice(0, 10)}`}
                  </p>
                )}
                {(row.condition_text || row.rationale_text || row.outcome_text) && (
                  <p className="mt-1 text-xs text-muted-foreground">
                    {[
                      row.condition_text && `When: ${row.condition_text}`,
                      row.rationale_text && `Why: ${row.rationale_text}`,
                      row.outcome_text && `Result: ${row.outcome_text}`,
                    ]
                      .filter(Boolean)
                      .join(' · ')}
                  </p>
                )}
                <p className="mt-1 text-sm italic">“{row.quote}”</p>
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
                  <Link
                    href={sourceHref(row.source_id, row.chunk_id)}
                    className="rounded border bg-white px-1.5 underline"
                    data-testid="decision-source-chip"
                  >
                    {row.source_title}
                  </Link>
                  {row.function_name && <span>{row.function_name}</span>}
                  {row.decider_name && (
                    <span data-testid="decision-decider">
                      named by Oracle, not confirmed: {row.decider_name}
                      {row.decider_role_name ? ` (${row.decider_role_name})` : ''}
                    </span>
                  )}
                  {row.subject_name && <span>about {row.subject_name}</span>}
                  {row.policy_title && <span>policy then: {row.policy_title}</span>}
                </div>
                {isAdmin && (
                  <div className="mt-2 flex gap-2 text-xs">
                    {row.lifecycle_state !== 'superseded' && (
                      <button
                        type="button"
                        className="rounded border bg-white px-2 py-0.5"
                        disabled={busy === row.id}
                        onClick={() => change(row, 'superseded')}
                      >
                        Mark superseded
                      </button>
                    )}
                    {row.lifecycle_state !== 'reverted' && (
                      <button
                        type="button"
                        className="rounded border bg-white px-2 py-0.5"
                        disabled={busy === row.id}
                        onClick={() => change(row, 'reverted')}
                      >
                        Mark reverted
                      </button>
                    )}
                    {row.lifecycle_state !== 'active' && (
                      <button
                        type="button"
                        className="rounded border bg-white px-2 py-0.5"
                        disabled={busy === row.id}
                        onClick={() => change(row, 'active')}
                      >
                        Make active again
                      </button>
                    )}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
