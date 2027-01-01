'use client';

import { useEffect, useState, type ReactNode } from 'react';
import { createOpsClient } from '@oracle/shared';
import { fromJSONSchema } from 'zod';

export function opsSectionClient(section?: string) {
  return createOpsClient(fromJSONSchema, {
    fetch: (input, init) => {
      const url = section ? `${String(input)}?section=${encodeURIComponent(section)}` : input;
      const timeout = AbortSignal.timeout(12_000);
      return fetch(url, { ...init, signal: init?.signal ? AbortSignal.any([init.signal, timeout]) : timeout });
    },
  });
}

export function OpsSection<T>({
  title, load, children,
}: {
  title: string;
  load: (signal: AbortSignal) => Promise<T>;
  children: (value: T) => ReactNode;
}) {
  const [state, setState] = useState<{ load: typeof load; value: T } | { load: typeof load; failed: true }>();
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal).then((value) => {
      if (!controller.signal.aborted) setState({ load, value });
    }).catch(() => {
      if (!controller.signal.aborted) setState({ load, failed: true });
    });
    return () => controller.abort();
  }, [load]);
  const current = state?.load === load ? state : undefined;

  return <section className="min-w-0 space-y-3">
    <h2 className="text-lg font-semibold">{title}</h2>
    {!current ? <p role="status">Loading…</p> : 'failed' in current
      ? <p role="alert">Oracle could not load this section. Please try again.</p>
      : children(current.value)}
  </section>;
}
