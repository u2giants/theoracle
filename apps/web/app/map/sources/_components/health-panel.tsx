'use client';

import { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';
import { brainGet, brainPost, brainPut } from '../../_components/brain';

// Admin-only pipeline health panel (repair plan B4). One endpoint,
// /api/brain/sources/health, backs every section: sources by read state,
// failed and retrying jobs with their error text, passages whose extraction
// failed (A2), the last successful graph build, and the New York day's
// recorded model usage. Error text is always shown — nothing here falls back
// silently.

type HealthJob = {
  id: string;
  kind: string;
  state: string;
  attempts: number;
  error: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  run_after: string | null;
};

type Health = {
  sources_by_state: Record<string, number>;
  jobs: { failed: HealthJob[]; retrying: HealthJob[] };
  failed_extractions: {
    chunk_id: string;
    source_id: string;
    source_title: string;
    ordinal: number;
    locator: Record<string, unknown> | null;
    stage: string;
    error: string | null;
  }[];
  last_build: {
    version: number;
    projected_at: string | null;
    node_count: number | null;
    edge_count: number | null;
    map_version: number | null;
  } | null;
  connectors?: Connector[];
  backlog?: { stage: string; queued: number; running: number; oldest_queued_minutes: number | null; waits_until?: string | null }[];
  steps_without_success?: { stage: string; last_success_at: string | null }[];
  names_waiting?: number | null;
  spending_report?: SpendingReportData | null;
  spend_today: {
    day: string;
    timezone: string;
    tokens: number;
    calls: number;
    usage: Record<string, number>;
    usd?: number;
    ai_calls?: number;
    not_priced_calls?: number;
    muse_usd?: number;
  };
};

type SpendingReportData = {
  reached_at: string;
  limit_usd: number;
  text: string | null;
  sent_at: string | null;
  allowed_at: string | null;
  allowed_usd: number | null;
};

type Connector = {
  origin: string;
  status: string;
  watermark_at: string | null;
  last_success_at: string | null;
  last_error: string | null;
  consecutive_failures: number;
  backoff_until: string | null;
  lag_minutes: number | null;
};

type RosterMember = {
  employee_id: string;
  display_name: string;
  origins: string[];
  active: boolean;
  backfill_days: number;
  backfill_done_at: string | null;
  updated_at: string | null;
};

const ORIGIN_LABELS: Record<string, string> = {
  clickup: 'ClickUp',
  teams_chat: 'Teams chat',
  email: 'Email',
};

const CONNECTOR_STYLES: Record<string, string> = {
  healthy: 'bg-emerald-100 text-emerald-900',
  degraded: 'bg-orange-100 text-orange-900',
  rate_limited: 'bg-amber-100 text-amber-900',
  auth_expired: 'bg-red-100 text-red-900',
  paused: 'bg-gray-200 text-gray-900',
};

function formatLag(minutes: number | null): string {
  if (minutes === null) return 'not collected yet';
  if (minutes < 60) return `${minutes} min behind`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h behind`;
  return `${Math.floor(hours / 24)} days behind`;
}

// #768 Step 1.3: continuous-intake connectors with pause/resume.
function ConnectorStrip({
  connectors,
  onChanged,
}: {
  connectors: Connector[];
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function toggle(c: Connector) {
    setBusy(c.origin);
    setError(null);
    try {
      const action = c.status === 'paused' ? 'resume' : 'pause';
      await brainPost(`intake/connectors/${c.origin}/${action}`, {});
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'request failed');
    } finally {
      setBusy(null);
    }
  }

  return (
    <div data-testid="health-connectors">
      <h4 className="text-sm font-medium">Stream connectors</h4>
      {error && <p className="mt-1 text-xs text-red-700">{error}</p>}
      <ul className="mt-2 grid gap-2 sm:grid-cols-3">
        {connectors.map((c) => (
          <li
            key={c.origin}
            className="rounded-md border p-2 text-sm"
            data-testid="health-connector"
            data-origin={c.origin}
            data-status={c.status}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium">{ORIGIN_LABELS[c.origin] ?? c.origin}</span>
              <span
                className={cn(
                  'rounded-full px-2 py-0.5 text-xs font-medium',
                  CONNECTOR_STYLES[c.status] ?? 'bg-gray-100 text-gray-900',
                )}
              >
                {c.status.replace('_', ' ')}
              </span>
            </div>
            <p className="mt-1 text-xs text-muted-foreground">
              {formatLag(c.lag_minutes)} · last success {formatNy(c.last_success_at)}
            </p>
            {c.backoff_until && (
              <p className="text-xs text-muted-foreground">
                retries after {formatNy(c.backoff_until)}
              </p>
            )}
            {c.last_error && (
              <p className="mt-1 text-xs text-red-700" data-testid="health-connector-error">
                {c.last_error}
                {c.consecutive_failures > 1 && ` (${c.consecutive_failures} times in a row)`}
              </p>
            )}
            <Button
              variant="outline"
              size="sm"
              className="mt-2"
              disabled={busy === c.origin}
              onClick={() => void toggle(c)}
            >
              {c.status === 'paused' ? 'Resume' : 'Pause'}
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

// Q202: the day reached the spending limit. Why, and a way to go on today only.
function SpendingReport({
  report,
  onChanged,
}: {
  report: SpendingReportData;
  onChanged: () => void;
}) {
  const [amount, setAmount] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function goOn(usd: number | null) {
    setBusy(true);
    setError(null);
    try {
      await brainPost('sources/spending/go-on', { usd });
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'request failed');
    } finally {
      setBusy(false);
    }
  }

  const higher = Number(amount);
  return (
    <section className="rounded-md border border-amber-300 p-3" data-testid="health-spending-report">
      <h4 className="text-sm font-medium">
        Today&apos;s AI spending limit of ${report.limit_usd} was reached at{' '}
        {formatNy(report.reached_at)}
      </h4>
      <p className="mt-2 whitespace-pre-line text-sm">{report.text ?? 'The reasons are being collected.'}</p>
      {report.allowed_at && (
        <p className="mt-2 text-sm font-medium" data-testid="health-spending-allowed">
          {report.allowed_usd === null
            ? 'Old work goes on today without a limit.'
            : `Old work goes on today up to $${report.allowed_usd}.`}{' '}
          Allowed {formatNy(report.allowed_at)}. The usual limit is back at midnight.
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-end gap-2">
        <Button size="sm" disabled={busy} onClick={() => void goOn(null)}>
          Go on today
        </Button>
        <label className="text-xs text-muted-foreground">
          or only up to (dollars)
          <input
            type="number"
            min={1}
            max={1000}
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            className="ml-2 w-24 rounded-md border px-2 py-1 text-sm text-foreground"
          />
        </label>
        <Button
          variant="outline"
          size="sm"
          disabled={busy || !(higher > report.limit_usd && higher <= 1000)}
          onClick={() => void goOn(higher)}
        >
          Set for today
        </Button>
      </div>
      {error && <p className="mt-1 text-xs text-red-700">{error}</p>}
    </section>
  );
}

// #768 Step 1.3: who continuous intake reads. Names only; never emails.
function RosterList() {
  const [open, setOpen] = useState(false);
  const [roster, setRoster] = useState<RosterMember[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setRoster(await brainGet<RosterMember[]>('intake/roster'));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'load failed');
    }
  }, []);

  async function toggle(member: RosterMember) {
    setBusy(member.employee_id);
    try {
      await brainPut(`intake/roster/${encodeURIComponent(member.employee_id)}`, {
        active: !member.active,
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'request failed');
    } finally {
      setBusy(null);
    }
  }

  return (
    <details
      data-testid="health-roster"
      onToggle={(e) => {
        const isOpen = (e.target as HTMLDetailsElement).open;
        setOpen(isOpen);
        if (isOpen && roster === null) void load();
      }}
    >
      <summary className="cursor-pointer text-sm font-medium">Monitored staff roster</summary>
      {error && <p className="mt-1 text-xs text-red-700">{error}</p>}
      {open && roster === null && !error && (
        <p className="mt-1 text-sm text-muted-foreground">Loading…</p>
      )}
      {roster && roster.length === 0 && (
        <p className="mt-1 text-sm text-muted-foreground">Nobody is monitored yet.</p>
      )}
      {roster && roster.length > 0 && (
        <ul className="mt-2 space-y-1">
          {roster.map((m) => (
            <li
              key={m.employee_id}
              className="flex flex-wrap items-center gap-2 text-sm"
              data-testid="health-roster-member"
            >
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={m.active}
                  disabled={busy === m.employee_id}
                  onChange={() => void toggle(m)}
                />
                <span className="font-medium">{m.display_name || 'Unnamed'}</span>
              </label>
              <span className="text-xs text-muted-foreground">
                {m.origins.map((o) => ORIGIN_LABELS[o] ?? o).join(', ')} ·{' '}
                {m.backfill_done_at
                  ? `history loaded ${formatNy(m.backfill_done_at)}`
                  : `loading last ${m.backfill_days} days`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

const STATE_STYLES: Record<string, string> = {
  queued: 'bg-amber-100 text-amber-900',
  reading: 'bg-sky-100 text-sky-900',
  extracting: 'bg-sky-100 text-sky-900',
  partial: 'bg-orange-100 text-orange-900',
  read: 'bg-emerald-100 text-emerald-900',
  failed: 'bg-red-100 text-red-900',
  skipped: 'bg-gray-100 text-gray-700',
};

function formatNy(iso: string | null): string {
  if (!iso) return '—';
  return new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
  }).format(new Date(iso));
}

function JobTable({ label, jobs }: { label: string; jobs: HealthJob[] }) {
  return (
    <div>
      <h4 className="text-sm font-medium">
        {label} ({jobs.length})
      </h4>
      {jobs.length === 0 ? (
        <p className="text-sm text-muted-foreground">None.</p>
      ) : (
        <ul className="mt-1 space-y-2">
          {jobs.map((job) => (
            <li key={job.id} className="rounded-md border p-2 text-sm" data-testid="health-job">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{job.kind}</span>
                <span className="text-xs text-muted-foreground">
                  tried {job.attempts}x · added {formatNy(job.created_at)}
                </span>
                {job.state === 'queued' && job.run_after && (
                  <span className="text-xs text-muted-foreground">
                    retries after {formatNy(job.run_after)}
                  </span>
                )}
              </div>
              {job.error && (
                <p className="mt-1 text-xs text-red-700" data-testid="health-job-error">
                  {job.error}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function HealthPanel() {
  const [health, setHealth] = useState<Health | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  const fetchHealth = useCallback(async (): Promise<{
    body: Health | null;
    error: string | null;
  }> => {
    try {
      return { body: await brainGet<Health>('sources/health'), error: null };
    } catch (err) {
      return {
        body: null,
        error: err instanceof Error ? err.message : 'load failed',
      };
    }
  }, []);

  const refresh = useCallback(async () => {
    const result = await fetchHealth();
    setHealth(result.body);
    setLoadError(result.error);
    setLoaded(true);
  }, [fetchHealth]);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      const result = await fetchHealth();
      if (cancelled) return;
      setHealth(result.body);
      setLoadError(result.error);
      setLoaded(true);
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [fetchHealth]);

  return (
    <Card data-testid="health-panel">
      <CardHeader className="flex-row items-center justify-between space-y-0">
        <div>
          <CardTitle>Pipeline health</CardTitle>
          <CardDescription>
            Sources, jobs, extraction failures, the last map build and today&apos;s
            model usage. Error text is shown as recorded.
          </CardDescription>
        </div>
        <Button variant="outline" size="sm" onClick={() => void refresh()}>
          <RefreshCw className="h-4 w-4" />
          Refresh
        </Button>
      </CardHeader>
      <CardContent className="space-y-6">
        {loadError && <p className="text-sm text-red-700">{loadError}</p>}
        {!loadError && !loaded && (
          <p className="text-sm text-muted-foreground">Loading…</p>
        )}
        {health && (
          <>
            {health.spending_report && (
              <SpendingReport report={health.spending_report} onChanged={() => void refresh()} />
            )}

            <div data-testid="health-sources-by-state">
              <h4 className="text-sm font-medium">Sources by read state</h4>
              <div className="mt-2 flex flex-wrap gap-2">
                {Object.entries(health.sources_by_state).map(([state, count]) => (
                  <span
                    key={state}
                    className={cn(
                      'rounded-full px-2 py-0.5 text-xs font-medium',
                      STATE_STYLES[state] ?? 'bg-gray-100 text-gray-900',
                    )}
                  >
                    {state}: {count}
                  </span>
                ))}
              </div>
            </div>

            {health.connectors && health.connectors.length > 0 && (
              <ConnectorStrip connectors={health.connectors} onChanged={() => void refresh()} />
            )}
            <RosterList />

            {health.backlog && (
              <div data-testid="health-backlog">
                <h4 className="text-sm font-medium">Backlog by stage</h4>
                {health.backlog.length === 0 ? (
                  <p className="text-sm text-muted-foreground">Nothing queued or running.</p>
                ) : (
                  <ul className="text-sm">
                    {health.backlog.map((b) => (
                      <li key={b.stage}>
                        {b.stage}: {b.queued.toLocaleString()} queued · {b.running} running
                        {b.oldest_queued_minutes != null && ` · oldest ${b.oldest_queued_minutes} min`}
                        {b.waits_until &&
                          ` · waiting on purpose until ${new Date(b.waits_until).toLocaleString('en-US', { timeZone: 'America/New_York', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' })}: an AI spending limit for the day is near or reached, and the rest is kept for answers and new messages`}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {health.steps_without_success && health.steps_without_success.length > 0 && (
              <div data-testid="health-steps-without-success">
                <h4 className="text-sm font-medium text-red-700">
                  Steps with no success in the last day
                </h4>
                <ul className="text-sm">
                  {health.steps_without_success.map((s) => (
                    <li key={s.stage}>
                      {s.stage}: last success{' '}
                      {s.last_success_at ? formatNy(s.last_success_at) : 'never'}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {health.names_waiting != null && (
              <p className="text-sm" data-testid="health-names-waiting">
                {health.names_waiting.toLocaleString()} mentions of rare names, seen only in email,
                wait to be linked. Their text can still be found.
              </p>
            )}

            <div data-testid="health-last-build">
              <h4 className="text-sm font-medium">Last successful build</h4>
              {health.last_build ? (
                <p className="mt-1 text-sm">
                  version {health.last_build.version} · projected{' '}
                  {formatNy(health.last_build.projected_at)} ·{' '}
                  {health.last_build.node_count ?? '—'} nodes /{' '}
                  {health.last_build.edge_count ?? '—'} edges
                  {health.last_build.map_version !== null &&
                    health.last_build.map_version !== health.last_build.version && (
                      <span className="text-orange-700">
                        {' '}
                        (map still shows version {health.last_build.map_version})
                      </span>
                    )}
                </p>
              ) : (
                <p className="mt-1 text-sm text-muted-foreground">
                  No build yet — the map has never been projected.
                </p>
              )}
            </div>

            <div data-testid="health-spend-today">
              <h4 className="text-sm font-medium">
                Model usage today ({health.spend_today.day}, New York day)
              </h4>
              <p className="mt-1 text-sm">
                {health.spend_today.tokens.toLocaleString()} tokens ·{' '}
                {health.spend_today.calls.toLocaleString()} calls
              </p>
              <p className="text-xs text-muted-foreground">
                Counters recorded per job.
              </p>
              {health.spend_today.usd !== undefined && (
                <p className="mt-1 text-sm" data-testid="health-cost-today">
                  All AI together today: about ${health.spend_today.usd.toFixed(2)} for{' '}
                  {(health.spend_today.ai_calls ?? 0).toLocaleString()} AI calls (estimate)
                  {(health.spend_today.not_priced_calls ?? 0) > 0 &&
                    `, including ${health.spend_today.not_priced_calls?.toLocaleString()} unpriced`}
                  {health.spend_today.muse_usd !== undefined &&
                    `. Of that, the Muse model: $${health.spend_today.muse_usd.toFixed(2)}`}
                </p>
              )}
            </div>

            <div className="space-y-4" data-testid="health-jobs">
              <JobTable label="Failed jobs" jobs={health.jobs.failed} />
              <JobTable label="Retrying jobs" jobs={health.jobs.retrying} />
            </div>

            <div data-testid="health-failed-extractions">
              <h4 className="text-sm font-medium">
                Passages with failed extraction ({health.failed_extractions.length})
              </h4>
              {health.failed_extractions.length === 0 ? (
                <p className="text-sm text-muted-foreground">None.</p>
              ) : (
                <ul className="mt-1 space-y-2">
                  {health.failed_extractions.map((item) => (
                    <li
                      key={item.chunk_id}
                      className="rounded-md border p-2 text-sm"
                      data-testid="health-failed-extraction"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{item.source_title}</span>
                        <span className="text-xs text-muted-foreground">
                          passage {item.ordinal} · {item.stage}
                        </span>
                      </div>
                      {item.error && (
                        <p className="mt-1 text-xs text-red-700">{item.error}</p>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
