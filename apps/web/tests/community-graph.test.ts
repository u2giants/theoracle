import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';

const capturedProps: Record<string, unknown>[] = [];
(globalThis as Record<string, unknown>).__communityGraphTest = {
  capturedProps,
  React,
};

const stubs: Record<string, string> = {
  'next/dynamic': `
    const { capturedProps, React } = globalThis.__communityGraphTest;
    export default function dynamic() {
      return function MockForceGraph2D(props) {
        capturedProps.push(props);
        return React.createElement('div', { 'data-testid': 'mock-force-graph' });
      };
    }
  `,
};

registerHooks({
  resolve(specifier, context, next) {
    if (specifier in stubs) return { url: `stub:${specifier}`, shortCircuit: true };
    if (/^\.\.?\//.test(specifier) && context.parentURL?.startsWith('file:')) {
      for (const suffix of ['.ts', '.tsx', '/index.ts', '/index.tsx']) {
        const url = new URL(specifier + suffix, context.parentURL);
        if (existsSync(fileURLToPath(url))) return next(url.href, context);
      }
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url.startsWith('stub:')) {
      return { format: 'module', source: stubs[url.slice(5)], shortCircuit: true };
    }
    if (url.endsWith('.tsx')) {
      const source = readFileSync(fileURLToPath(url), 'utf8');
      const transpiled = ts.transpileModule(source, {
        compilerOptions: {
          module: ts.ModuleKind.ESNext,
          target: ts.ScriptTarget.ES2022,
          jsx: ts.JsxEmit.ReactJSX,
        },
      });
      return { format: 'module', source: transpiled.outputText, shortCircuit: true };
    }
    return next(url, context);
  },
});

const { CommunityGraph } = await import('../app/map/_components/community-graph.tsx');

function buildSyntheticGraph(nodeCount: number, edgeCount: number) {
  const nodes = Array.from({ length: nodeCount }, (_, index) => ({
    id: `node-${index}`,
    type: 'Process',
    name: `Synthetic Node ${index}`,
    mention_count: 1,
    source_count: index % 5,
  }));
  const edges = Array.from({ length: edgeCount }, (_, index) => ({
    source: `node-${index % nodeCount}`,
    target: `node-${(index + 1) % nodeCount}`,
    rel_type: 'DEPENDS_ON',
    weight: 1 + (index % 3),
  }));
  return {
    nodes,
    edges,
    total_nodes: nodeCount,
    total_edges: edgeCount,
    truncated: false,
    notice: null,
  };
}

test('CommunityGraph omits onRenderFramePost and mounts 0 list buttons while details are closed', () => {
  capturedProps.length = 0;
  const graph = buildSyntheticGraph(250, 300);
  const selectedIds: string[] = [];
  const selectedRelations: unknown[] = [];

  const html = renderToStaticMarkup(
    React.createElement(CommunityGraph, {
      graph,
      onSelect: (id: string) => selectedIds.push(id),
      onSelectRelation: (rel: unknown) => selectedRelations.push(rel),
    }),
  );

  assert.equal(capturedProps.length, 1);
  const fgProps = capturedProps[0];
  assert.equal('onRenderFramePost' in fgProps, false);
  assert.equal(fgProps.onRenderFramePost, undefined);
  assert.equal(typeof fgProps.onEngineStop, 'function');
  assert.equal(typeof fgProps.onZoomEnd, 'function');
  assert.equal(typeof fgProps.onNodeDragEnd, 'function');
  assert.equal(fgProps.onZoomEnd, fgProps.onNodeDragEnd);

  assert.match(html, /List of the 250 things in this graph/);
  assert.match(html, /List of the 300 links in this graph/);
  assert.match(html, /data-testid="graph-links"/);
  assert.doesNotMatch(html, /<button\b/i);
  assert.doesNotMatch(html, /<ul\b/i);
  assert.doesNotMatch(html, /<li\b/i);
  assert.doesNotMatch(html, /data-testid="graph-link"/);

  // Verify hoisted accessors and interaction callbacks.
  const nodeLabel = fgProps.nodeLabel as (node: Record<string, unknown>) => string;
  const nodeColor = fgProps.nodeColor as (node: Record<string, unknown>) => string;
  const nodeVal = fgProps.nodeVal as (node: Record<string, unknown>) => number;
  const linkWidth = fgProps.linkWidth as (link: Record<string, unknown>) => number;
  const linkColor = fgProps.linkColor as () => string;
  const linkLabel = fgProps.linkLabel as (link: Record<string, unknown>) => string;
  const onNodeClick = fgProps.onNodeClick as (node: Record<string, unknown>) => void;
  const onLinkClick = fgProps.onLinkClick as (link: Record<string, unknown>) => void;

  assert.equal(nodeLabel({ name: 'Step A', type: 'Process' }), 'Step A (Process)');
  assert.equal(nodeColor({ type: 'Role' }), '#7c3aed');
  assert.equal(nodeColor({ type: 'UnknownType' }), '#334155');
  assert.equal(nodeVal({ source_count: 10 }), 7);
  assert.equal(linkWidth({ weight: 3 }), 4);
  assert.equal(linkColor(), 'rgba(100,116,139,0.5)');
  assert.equal(linkLabel({ rel_type: 'USES' }), 'USES');

  onNodeClick({ id: 'node-42' });
  assert.deepEqual(selectedIds, ['node-42']);

  onLinkClick({ source: { id: 'node-1' }, target: 'node-2', rel_type: 'DEPENDS_ON', weight: 2 });
  assert.deepEqual(selectedRelations, [
    { source: 'node-1', target: 'node-2', rel_type: 'DEPENDS_ON', weight: 2 },
  ]);
});
