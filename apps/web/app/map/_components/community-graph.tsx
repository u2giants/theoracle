'use client';

import dynamic from 'next/dynamic';
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ForceGraphMethods, NodeObject, LinkObject } from 'react-force-graph-2d';
import type { GraphPayload } from './brain';

const ForceGraph2D = dynamic(() => import('react-force-graph-2d'), { ssr: false });

const LIST_PAGE_SIZE = 200;

// Node colour by entity type (plan step 10).
const TYPE_COLOURS: Record<string, string> = {
  Person: '#2563eb',
  Role: '#7c3aed',
  Department: '#0891b2',
  Process: '#16a34a',
  Step: '#65a30d',
  System: '#db2777',
  Artifact: '#64748b',
  Rule: '#1d4ed8',
  Exception: '#be123c',
  Issue: '#dc2626',
  Product: '#ea580c',
  Vendor: '#a16207',
  Customer: '#0d9488',
  Licensor: '#9333ea',
  Metric: '#ca8a04',
  Decision: '#4f46e5',
};

type Node = NodeObject<{ id: string; name: string; type: string; source_count: number }>;
type Link = LinkObject<Node, { rel_type: string; weight: number }>;

export type GraphRelation = {
  source: string;
  target: string;
  rel_type: string;
  weight: number;
};

// react-force-graph replaces link endpoints with node objects after layout.
function linkEndId(value: string | number | NodeObject | undefined): string {
  if (value !== null && typeof value === 'object') {
    return String((value as Node).id);
  }
  return String(value ?? '');
}

function getNodeLabel(raw: NodeObject): string {
  const node = raw as Node;
  return `${node.name} (${node.type})`;
}

function getNodeColor(raw: NodeObject): string {
  const node = raw as Node;
  return TYPE_COLOURS[node.type] ?? '#334155';
}

function getNodeVal(raw: NodeObject): number {
  const node = raw as Node;
  return 1 + Math.min(node.source_count, 6);
}

function getLinkWidth(raw: LinkObject): number {
  return Math.min(1 + (raw as Link).weight, 8);
}

function getLinkColor(): string {
  return 'rgba(100,116,139,0.5)';
}

function getLinkLabel(raw: LinkObject): string {
  return (raw as Link).rel_type;
}

function LazyDisclosureList<T>({
  summary,
  items,
  testId,
  renderItem,
}: {
  summary: string;
  items: readonly T[];
  testId?: string;
  renderItem: (item: T) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(LIST_PAGE_SIZE);

  const visibleItems = useMemo(
    () => (open ? items.slice(0, limit) : []),
    [open, items, limit],
  );

  const remaining = items.length - visibleItems.length;

  return (
    <details
      className="text-sm"
      data-testid={testId}
      onToggle={(e) => {
        const isOpen = e.currentTarget.open;
        setOpen(isOpen);
        if (!isOpen) setLimit(LIST_PAGE_SIZE);
      }}
    >
      <summary className="cursor-pointer text-muted-foreground">{summary}</summary>
      {open && (
        <>
          <ul className="mt-2 flex flex-wrap gap-1">{visibleItems.map(renderItem)}</ul>
          {remaining > 0 && (
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                className="rounded border px-2 py-0.5 text-xs text-muted-foreground hover:bg-muted"
                onClick={() => setLimit((prev) => prev + LIST_PAGE_SIZE)}
              >
                Show more ({Math.min(LIST_PAGE_SIZE, remaining)} of {remaining} remaining)
              </button>
              <button
                type="button"
                className="rounded border px-2 py-0.5 text-xs text-muted-foreground hover:bg-muted"
                onClick={() => setLimit(items.length)}
              >
                Show all ({items.length})
              </button>
            </div>
          )}
        </>
      )}
    </details>
  );
}

export function CommunityGraph({
  graph,
  onSelect,
  onSelectRelation,
}: {
  graph: GraphPayload;
  onSelect: (entityId: string) => void;
  onSelectRelation?: (relation: GraphRelation) => void;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const fgRef = useRef<ForceGraphMethods<Node, Link> | undefined>(undefined);
  const rafRef = useRef<number | null>(null);
  const engineStoppedRef = useRef(false);
  const [width, setWidth] = useState(640);
  const prevWidthRef = useRef(width);
  const height = 460;

  const data = useMemo(
    () => ({
      nodes: graph.nodes.map((node) => ({ ...node })) as Node[],
      links: graph.edges.map((edge) => ({ ...edge })) as Link[],
    }),
    [graph],
  );

  const names = useMemo(
    () => Object.fromEntries(graph.nodes.map((node) => [String(node.id), node.name])),
    [graph.nodes],
  );

  useEffect(() => {
    engineStoppedRef.current = false;
    wrapRef.current?.setAttribute('data-node-positions', '{}');
  }, [data]);

  // Publish node screen positions on settled layout/interaction events so the
  // browser test (and assistive tooling) can find a node on the canvas without
  // serializing every node on every animation frame.
  const publishPositions = useCallback(() => {
    if (!engineStoppedRef.current) return;
    const fg = fgRef.current;
    const wrap = wrapRef.current;
    if (!fg || !wrap) return;
    const out: Record<string, [number, number]> = {};
    for (const node of data.nodes) {
      if (node.x === undefined || node.y === undefined) continue;
      const point = fg.graph2ScreenCoords(node.x, node.y);
      out[String(node.id)] = [Math.round(point.x), Math.round(point.y)];
    }
    wrap.setAttribute('data-node-positions', JSON.stringify(out));
  }, [data]);

  const schedulePublishPositions = useCallback(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
    }
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null;
      publishPositions();
    });
  }, [publishPositions]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const element = wrapRef.current;
    if (!element) return;
    const observer = new ResizeObserver((entries) => {
      const next = Math.floor(entries[0]?.contentRect.width ?? 640);
      if (next > 0) {
        setWidth((prev) => (prev === next ? prev : next));
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (prevWidthRef.current === width) return;
    prevWidthRef.current = width;
    if (engineStoppedRef.current) {
      schedulePublishPositions();
    }
  }, [width, schedulePublishPositions]);

  const large = graph.nodes.length > 500;

  const handleEngineStop = useCallback(() => {
    const fg = fgRef.current;
    fg?.zoomToFit(0, 40);
    if (fg && fg.zoom() > 3) fg.zoom(3, 0);
    engineStoppedRef.current = true;
    schedulePublishPositions();
  }, [schedulePublishPositions]);

  const nodeCanvasObjectMode = useCallback(
    () => (large ? undefined : 'after'),
    [large],
  );

  const nodeCanvasObject = useCallback(
    (raw: NodeObject, ctx: CanvasRenderingContext2D, scale: number) => {
      const node = raw as Node;
      if (large || node.x === undefined || node.y === undefined) return;
      const size = 11 / scale;
      ctx.font = `${size}px sans-serif`;
      ctx.fillStyle = '#0f172a';
      ctx.textAlign = 'center';
      ctx.fillText(node.name, node.x, node.y + 8 + size);
    },
    [large],
  );

  const handleNodeClick = useCallback(
    (raw: NodeObject) => {
      const node = raw as Node;
      return onSelect(String(node.id));
    },
    [onSelect],
  );

  const handleLinkClick = useCallback(
    (raw: LinkObject) => {
      const link = raw as Link;
      onSelectRelation?.({
        source: linkEndId(link.source),
        target: linkEndId(link.target),
        rel_type: link.rel_type,
        weight: Number(link.weight ?? 0),
      });
    },
    [onSelectRelation],
  );

  return (
    <div className="space-y-2">
      {graph.notice && (
        <p className="text-xs text-amber-800" data-testid="graph-notice">
          {graph.notice}
        </p>
      )}
      <div
        ref={wrapRef}
        data-testid="community-graph"
        data-node-positions="{}"
        className="overflow-hidden rounded border bg-white"
        style={{ height }}
      >
        <ForceGraph2D
          ref={fgRef as never}
          graphData={data}
          width={width}
          height={height}
          nodeId="id"
          nodeLabel={getNodeLabel}
          nodeColor={getNodeColor}
          nodeVal={getNodeVal}
          linkWidth={getLinkWidth}
          linkColor={getLinkColor}
          linkLabel={getLinkLabel}
          cooldownTicks={large ? 60 : 150}
          warmupTicks={large ? 20 : 0}
          onEngineStop={handleEngineStop}
          onZoomEnd={publishPositions}
          onNodeDragEnd={publishPositions}
          nodeCanvasObjectMode={nodeCanvasObjectMode}
          nodeCanvasObject={nodeCanvasObject}
          onNodeClick={handleNodeClick}
          onLinkClick={handleLinkClick}
        />
      </div>
      <LazyDisclosureList
        summary={`List of the ${graph.nodes.length} things in this graph`}
        items={graph.nodes}
        renderItem={(node) => (
          <li key={node.id}>
            <button
              type="button"
              className="rounded border px-2 py-0.5 text-xs hover:bg-muted"
              onClick={() => onSelect(node.id)}
            >
              {node.name}
            </button>
          </li>
        )}
      />
      {onSelectRelation && graph.edges.length > 0 && (
        <LazyDisclosureList
          testId="graph-links"
          summary={`List of the ${graph.edges.length} links in this graph`}
          items={graph.edges}
          renderItem={(edge) => (
            <li key={`${edge.source}-${edge.target}-${edge.rel_type}`}>
              <button
                type="button"
                data-testid="graph-link"
                data-rel-type={edge.rel_type}
                className="rounded border px-2 py-0.5 text-xs hover:bg-muted"
                onClick={() => onSelectRelation(edge)}
              >
                {names[edge.source] ?? edge.source} —{edge.rel_type}→{' '}
                {names[edge.target] ?? edge.target}
              </button>
            </li>
          )}
        />
      )}
    </div>
  );
}
