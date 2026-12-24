'use client';

import Link from 'next/link';
import { type FormEvent, useEffect, useRef, useState } from 'react';
import { LoadState } from './bits';
import { brainGet } from './brain';
import {
  buildJourneyXml,
  edgeLabel,
  orderedActivities,
  type RealityEdge,
  type RealityVariant,
} from './journey-bpmn';

// #768 Step 9.2: "Observed Reality vs. Ideal Flow". A zoom slider picks how
// much of the work to show (50% / 80% main road / 100% every side road).
// The diagram is a read-only bpmn-js viewer, loaded only when needed; the
// ordered list below it is always there and is what the diagram draws.

type Outcome = {
  rule: string;
  denominator: number;
  passing: number;
  violated: number;
  unknown: number;
  pending: number;
};
type Violation = {
  rule: string;
  status: string;
  object_key: string;
  evidence: { event_id: string; quote: string }[];
};
type Slice = {
  snapshot_id: string;
  object_type: string;
  function: string | null;
  qualifying_case_count: number;
  excluded_unknown_count: number;
  coverage_qualified: boolean;
  coverage_regressed: boolean;
  variants?: RealityVariant[];
  dfg_edges?: RealityEdge[];
  rework_loops?: { activity: string; cases: number; median_hours: number | null }[];
  rule_outcomes?: Outcome[];
  violations?: Violation[];
};

const ZOOMS = [0.5, 0.8, 1] as const;
const ZOOM_LABEL: Record<number, string> = {
  0.5: '50% — the most common path',
  0.8: '80% — main roads',
  1: '100% — every side road',
};

function JourneyDiagram({ variants, edges }: { variants: RealityVariant[]; edges: RealityEdge[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let viewer: { destroy: () => void } | null = null;
    let cancelled = false;
    (async () => {
      try {
        const { default: Viewer } = await import('bpmn-js/lib/NavigatedViewer');
        if (cancelled || !ref.current) return;
        const v = new Viewer({ container: ref.current });
        viewer = v;
        await v.importXML(buildJourneyXml(variants, edges));
        (v.get('canvas') as { zoom: (z: string) => void }).zoom('fit-viewport');
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();
    return () => {
      cancelled = true;
      viewer?.destroy();
    };
  }, [variants, edges]);
  if (failed) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="journey-diagram-failed">
        The diagram could not be drawn; the list below has the same steps.
      </p>
    );
  }
  return <div ref={ref} className="h-64 w-full rounded border" data-testid="journey-diagram" />;
}

function SliceView({ slice, zoom }: { slice: Slice; zoom: number }) {
  const variants = slice.variants ?? [];
  const edges = slice.dfg_edges ?? [];
  const acts = orderedActivities(variants);
  return (
    <section className="space-y-3 rounded border p-4" data-testid="reality-slice">
      <h2 className="font-semibold">
        {slice.object_type}
        {slice.function ? ` — ${slice.function}` : ''}
      </h2>
      <p className="text-sm" data-testid="reality-counts">
        Based on {slice.qualifying_case_count} complete cases; {slice.excluded_unknown_count}{' '}
        left out because their history is incomplete.
      </p>
      {!slice.coverage_qualified ? (
        <p className="text-sm text-muted-foreground" data-testid="reality-unqualified">
          Not enough complete cases yet to describe how this really runs.
        </p>
      ) : (
        <>
          <p className="text-xs text-muted-foreground">Showing: {ZOOM_LABEL[zoom]}</p>
          <JourneyDiagram variants={variants} edges={edges} />
          <ol className="list-decimal space-y-1 pl-6 text-sm" data-testid="journey-list">
            {edges.map((e) => (
              <li key={`${e.from}→${e.to}`} data-testid="journey-step">
                <span>{e.from}</span> → <span>{e.to}</span>{' '}
                <span className="text-muted-foreground">({edgeLabel(e)})</span>
              </li>
            ))}
          </ol>
          <p className="text-xs text-muted-foreground" data-testid="journey-activities">
            {acts.length} steps on the shown paths
          </p>
          {slice.rework_loops?.length ? (
            <div>
              <h3 className="text-sm font-semibold">Repeated steps (rework)</h3>
              <ul className="pl-4 text-sm" data-testid="rework-list">
                {slice.rework_loops.slice(0, 5).map((l) => (
                  <li key={l.activity}>
                    {l.activity}: repeated in {l.cases} cases
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {slice.rule_outcomes?.length ? (
            <table className="w-full text-sm" data-testid="rules-table">
              <thead>
                <tr className="text-left">
                  <th>Rule</th>
                  <th>Broken</th>
                  <th>Unknown</th>
                  <th>Waiting</th>
                  <th>Kept</th>
                </tr>
              </thead>
              <tbody>
                {slice.rule_outcomes.map((o) => (
                  <tr key={o.rule}>
                    <td>{o.rule}</td>
                    <td>{o.violated}</td>
                    <td>{o.unknown}</td>
                    <td>{o.pending}</td>
                    <td>
                      {o.passing} of {o.denominator}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          {slice.violations?.length ? (
            <ul className="space-y-1 text-sm" data-testid="violation-quotes">
              {slice.violations.slice(0, 10).map((v, i) => (
                <li key={`${v.rule}-${v.object_key}-${i}`}>
                  <span className="font-medium">{v.rule}</span> ({v.status}):{' '}
                  {v.evidence.map((ev) => (
                    <q key={ev.event_id} className="italic" data-testid="violation-quote">
                      {ev.quote}
                    </q>
                  ))}
                </li>
              ))}
            </ul>
          ) : null}
        </>
      )}
    </section>
  );
}

type JourneyStage = {
  key: string;
  order: number;
  name: string;
  flow_count: number;
  flows: { id: string; title: string }[];
  roles: string[];
  source_ids: string[];
  source_count: number;
  handoff: { to_stage: string; to_role: string; basis?: string };
  evidence: 'found' | 'missing';
};
type Journey = { title: string; stages: JourneyStage[]; gaps: string[] };

// #768 Task C: one end-to-end item journey, idea to customer handover.
function ItemJourney() {
  const [journey, setJourney] = useState<Journey | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    brainGet<Journey>('item-journey')
      .then(setJourney)
      .catch((e: Error) => setError(e.message));
  }, []);
  return (
    <section className="space-y-2 rounded border p-4" data-testid="item-journey">
      <h2 className="text-lg font-semibold">Item journey: idea to customer handover</h2>
      <LoadState error={error} loading={journey === null && !error} />
      {journey && (
        <>
          <ol className="list-decimal space-y-2 pl-6 text-sm">
            {journey.stages.map((s) => (
              <li key={s.key} data-testid="journey-stage">
                <span className="font-medium">{s.name}</span>
                {s.evidence === 'missing' ? (
                  <span className="text-red-600"> — no evidence yet</span>
                ) : (
                  <>
                    {' '}— {s.roles.join(', ') || 'role not named'}. Hands to {s.handoff.to_role}{s.handoff.basis === 'usual order' ? ' (usual order)' : ''}.{' '}
                    <span className="text-muted-foreground">
                      {s.flow_count} flows, {s.source_count} sources.
                    </span>
                  </>
                )}
              </li>
            ))}
          </ol>
          <h3 className="text-sm font-semibold">Missing evidence</h3>
          <ul className="list-disc pl-6 text-sm" data-testid="journey-gaps">
            {journey.gaps.map((g) => (
              <li key={g}>{g}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

type ItemHandoff = {
  from_stage: string | null;
  to_stage: string;
  at: string | null;
  activity: string;
  who: string | null;
  citation?: { event_id: string };
  reference?: { event_id: string; date: string | null; system: string | null; party_role: string | null; established: string };
};
type Dispatch = { status: 'full' | 'partial'; shipped_qty: number; ordered_qty: number; date_basis?: string | null };
type TraceLine = {
  order_line: string;
  production_orders: string[];
  pick_tickets: string[];
  invoices: string[];
  receipts: string[];
  chain_complete: boolean;
  production_allocation: string;
  dispatch?: Dispatch | 'unproven';
  delivery_status: string;
};
type ItemTrace = {
  item_number: string;
  end_to_end: boolean;
  delivery_status?: string;
  delivery_basis?: string;
  lines?: TraceLine[];
  records_freshness?: { checked_through: string | null; behind: boolean; behind_since: string | null };
  stages_reached: string[];
  handoffs: ItemHandoff[];
  missing_evidence: string[];
  stage_proof?: StageProofItem[];
};
type StageProofItem = { stage: string; name: string; status: string; evidence_ids: string[]; missing: string | null };

const EST_TIME = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  timeZoneName: 'short',
});
const fmtEst = (v: string | null) => (v ? EST_TIME.format(new Date(v)) : 'unknown');

// #768: one item's journey, idea to shipment, by item number.
function ItemTraceView() {
  const [number, setNumber] = useState('');
  const [trace, setTrace] = useState<ItemTrace | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const complete = trace?.end_to_end &&
    trace.delivery_status === 'receipt_recorded' &&
    trace.lines?.length &&
    trace.lines.every((line) => line.chain_complete && line.delivery_status === 'receipt_recorded');
  function look(e: FormEvent) {
    e.preventDefault();
    const n = number.trim();
    if (!n) return;
    setLoading(true);
    setError(null);
    setTrace(null);
    brainGet<ItemTrace>(`item-journey/${encodeURIComponent(n)}`)
      .then(setTrace)
      .catch((err: Error) => setError(err.message))
      .finally(() => setLoading(false));
  }
  return (
    <section className="space-y-2 rounded border p-4" data-testid="item-trace">
      <h2 className="text-lg font-semibold">One item, idea to shipment</h2>
      <form onSubmit={look} className="flex items-center gap-2 text-sm">
        <input
          value={number}
          onChange={(e) => setNumber(e.target.value)}
          placeholder="Item number"
          className="rounded border px-2 py-1"
          data-testid="item-trace-input"
        />
        <button type="submit" className="rounded border px-3 py-1" data-testid="item-trace-go">
          Trace
        </button>
      </form>
      <LoadState error={error} loading={loading} />
      {trace && (
        <>
          <p className="text-sm" data-testid="item-trace-summary">
            {complete
              ? 'Traced end to end from Oracle records.'
              : 'Not traceable end to end yet; see what is missing below.'}{' '}
            Stages seen: {trace.stages_reached.join(', ') || 'none'}.
          </p>
          <ol className="list-decimal space-y-1 pl-6 text-sm" data-testid="item-trace-handoffs">
            {trace.handoffs.map((h, index) => (
              <li key={h.reference?.event_id ?? h.citation?.event_id ?? index} data-testid="item-trace-handoff">
                <span className="font-medium">
                  {h.at?.slice(0, 10) ?? '?'} — {h.from_stage ?? 'start'} → {h.to_stage}
                </span>
                : {h.activity}
                {h.who ? ` (${h.who})` : ''}{' '}
                <span className="text-muted-foreground">
                  [{h.reference?.system ?? 'record'}
                  {h.reference?.party_role ? `, ${h.reference.party_role}` : ''}]
                </span>
              </li>
            ))}
          </ol>
          <p className="text-sm" data-testid="item-trace-delivery">
            Delivery: {trace.delivery_status === 'receipt_recorded' ? 'customer receipt recorded' : trace.delivery_status === 'pod_received' ? 'proof of delivery received (billed; received qty unverified)' : 'not confirmed'}
            {' · '}Full journey: {complete ? 'complete' : 'incomplete'}
            {trace.delivery_basis ? <span className="block text-muted-foreground">{trace.delivery_basis}</span> : null}
          </p>
          {trace.lines && trace.lines.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm" data-testid="item-trace-lines">
                <caption className="sr-only">Order lines for this item</caption>
                <thead>
                  <tr>
                    <th scope="col" className="pr-3">Order line</th>
                    <th scope="col" className="pr-3">Shipment (dispatch)</th>
                    <th scope="col" className="pr-3">Customer receipt</th>
                    <th scope="col" className="pr-3">Production order</th>
                    <th scope="col">Records</th>
                  </tr>
                </thead>
                <tbody>
                  {trace.lines.map((line) => (
                    <tr key={line.order_line} className="border-t align-top" data-testid="item-trace-line">
                      <td className="pr-3">{line.order_line}</td>
                      <td className="pr-3">
                        {!line.dispatch ? 'Shipment unknown' : line.dispatch === 'unproven'
                          ? 'No shipment record'
                          : `${line.dispatch.status === 'full' ? 'Complete' : 'Partial'}: ${line.dispatch.shipped_qty} of ${line.dispatch.ordered_qty} shipped`}
                      </td>
                      <td className="pr-3">
                        {line.delivery_status === 'receipt_recorded' ? 'Received (recorded)' : line.delivery_status === 'pod_received' ? 'POD received (billed; qty unverified)' : 'Not confirmed'}
                      </td>
                      <td className="pr-3">
                        {!line.production_orders.length || line.production_allocation === 'none'
                          ? 'None linked'
                          : `${line.production_orders.join(', ')} (order-level; not proven for this line)`}
                      </td>
                      <td>
                        {line.pick_tickets.length} pick ticket(s), {line.invoices.length} invoice(s)
                        {line.chain_complete ? '' : '; chain incomplete'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {trace.records_freshness && (
            <p className="text-xs text-muted-foreground" data-testid="records-freshness" role="status">
              {trace.records_freshness.behind
                ? `Some company mail is behind since ${fmtEst(trace.records_freshness.behind_since)}; recent events may be missing.`
                : `Company mail checked through ${fmtEst(trace.records_freshness.checked_through)}.`}
            </p>
          )}
          {trace.stage_proof && trace.stage_proof.length > 0 && (
            <details className="text-sm" data-testid="item-trace-stages">
              <summary className="cursor-pointer underline">Stage proof ({trace.stage_proof.length})</summary>
              <ol className="mt-2 list-decimal space-y-1 pl-6">
                {trace.stage_proof.map((stage) => (
                  <li key={stage.stage} className="break-words">
                    <span className="font-medium">{stage.name}</span>: {stage.status}
                    {stage.missing && <span className="text-muted-foreground"> — {stage.missing}</span>}
                  </li>
                ))}
              </ol>
            </details>
          )}
          <h3 className="text-sm font-semibold">Missing evidence</h3>
          <ul className="list-disc pl-6 text-sm" data-testid="item-trace-gaps">
            {trace.missing_evidence.map((g) => (
              <li key={g}>{g}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

export function FlowsRealityClient() {
  const [zoom, setZoom] = useState<number>(0.8);
  const [slices, setSlices] = useState<Slice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showReality, setShowReality] = useState(true);
  useEffect(() => {
    let live = true;
    brainGet<{ slices: Slice[] }>(`process-reality?coverage_pct=${zoom}`)
      .then((d) => live && setSlices(d.slices))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [zoom]);
  return (
    <main className="mx-auto max-w-5xl space-y-4 p-6" data-testid="flows-page">
      <div className="flex items-center gap-4">
        <h1 className="text-xl font-semibold">Observed Reality vs. Ideal Flow</h1>
        <Link className="text-sm underline" href="/map">
          Back to the map
        </Link>
      </div>
      <ItemTraceView />
      <ItemJourney />
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={showReality}
          onChange={(e) => setShowReality(e.target.checked)}
          data-testid="reality-toggle"
        />
        Show what really happened (from order records)
      </label>
      <p className="text-sm text-muted-foreground">
        The ideal flows are on each department&apos;s page. This view shows the paths work
        actually took.
      </p>
      {showReality && (
        <>
          <label className="flex items-center gap-2 text-sm">
            How much to show
            <input
              type="range"
              min={0}
              max={2}
              step={1}
              value={ZOOMS.indexOf(zoom as (typeof ZOOMS)[number])}
              onChange={(e) => setZoom(ZOOMS[Number(e.target.value)] ?? 0.8)}
              data-testid="coverage-slider"
            />
            <span data-testid="coverage-label">{ZOOM_LABEL[zoom]}</span>
          </label>
          <LoadState error={error} loading={slices === null && !error} />
          {slices?.length === 0 && (
            <p className="text-sm text-muted-foreground">No process records yet.</p>
          )}
          {slices?.map((s) => <SliceView key={s.snapshot_id} slice={s} zoom={zoom} />)}
        </>
      )}
    </main>
  );
}
