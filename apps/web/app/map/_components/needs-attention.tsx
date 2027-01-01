'use client';

import { useEffect, useState } from 'react';
import type { AttentionResponse, OpsClient } from '@oracle/shared';
import { ErrorMessage, EvidenceList } from './ask-client';

export function NeedsAttention({ client }: { client: OpsClient }) {
  const [data, setData] = useState<AttentionResponse>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    client.needsAttention(controller.signal).then(setData).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [client]);

  if (failed) return <ErrorMessage />;
  if (!data) return <p role="status">Checking what needs attention…</p>;

  return <div className="space-y-6">
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">Overdue obligations</h2>
      <EvidenceList rows={data.overdue_obligations} empty="No overdue obligations confirmed." />
    </section>
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">Samples and approvals past budget today</h2>
      <EvidenceList rows={data.stage_overdue} empty="No Samples or approvals confirmed past budget today." />
    </section>
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">Projected schedule delays</h2>
      <EvidenceList rows={data.projected_breaches} empty="No schedule delays projected from confirmed overdue work." />
    </section>
  </div>;
}

