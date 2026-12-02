'use client';

import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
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
