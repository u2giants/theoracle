'use client';

import { useEffect, useState } from 'react';
import type { Belief, OpsClient, PatternsResponse } from '@oracle/shared';
import { ErrorMessage, EvidenceList } from './ask-client';
import { CorrectionModal } from './correction-modal';

export function PatternsView({ client }: { client: OpsClient }) {
  const [data, setData] = useState<PatternsResponse>();
  const [failed, setFailed] = useState(false);
  const [belief, setBelief] = useState<Belief>();
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    client.patterns(controller.signal).then(setData).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [client]);

  if (failed) return <ErrorMessage />;
  if (!data) return <p role="status">Finding patterns…</p>;

  return <div className="space-y-6">
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">Stage, vendor and Licensor variances</h2>
      <EvidenceList rows={data.stage_variances} empty="No stage variances confirmed." />
    </section>
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">Repeated misrouted requests</h2>
      <EvidenceList rows={data.misrouted_asks} empty="No repeated misrouted requests found." />
    </section>
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">Current beliefs</h2>
      {saved && <p role="status">Correction saved.</p>}
      {!data.beliefs.length && <p className="text-sm text-slate-600 dark:text-slate-300">No supported beliefs found.</p>}
      {data.beliefs.map((row) => <div key={row.claim_version_id} className="space-y-2">
        <EvidenceList rows={[row.evidence]} empty="" />
        <button type="button" className="text-sm font-medium text-sky-800 underline dark:text-sky-300"
          onClick={() => { setBelief(row); setSaved(false); }}>Correct this belief + why</button>
      </div>)}
    </section>
    {belief && <CorrectionModal client={client} belief={belief} onClose={() => setBelief(undefined)}
      onSaved={() => {
        setData({ ...data, beliefs: data.beliefs.filter((row) => row.claim_version_id !== belief.claim_version_id) });
        setSaved(true);
        setBelief(undefined);
      }} />}
  </div>;
}

