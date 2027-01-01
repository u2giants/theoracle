'use client';

import { useCallback, useState } from 'react';
import type { Belief, OpsClient } from '@oracle/shared';
import { EvidenceList } from './ask-client';
import { CorrectionModal } from './correction-modal';

import { OpsSection, opsSectionClient } from './ops-section';

const variances = opsSectionClient('variances').patterns;
const misrouted = opsSectionClient('misrouted').patterns;
const beliefs = opsSectionClient('beliefs');

export function PatternsView({ client }: { client: OpsClient }) {
  const [belief, setBelief] = useState<Belief>();
  const [revision, setRevision] = useState(0);
  const loadBeliefs = useCallback((signal: AbortSignal) => beliefs.patterns(signal), []);

  return <div className="space-y-6">
    <OpsSection title="Stage, vendor and Licensor variances" load={variances}>
      {(data) => <EvidenceList rows={data.stage_variances} empty="No stage variances confirmed." />}
    </OpsSection>
    <OpsSection title="Repeated misrouted requests" load={misrouted}>
      {(data) => <EvidenceList rows={data.misrouted_asks} empty="No repeated misrouted requests found." />}
    </OpsSection>
    {revision > 0 && <p role="status">Correction saved.</p>}
    <OpsSection key={revision} title="Current beliefs" load={loadBeliefs}>
      {({ beliefs: rows }) => rows.length ? rows.map((row) => (
        <div key={row.claim_version_id} className="space-y-2">
          <EvidenceList rows={[row.evidence]} empty="" />
          <button type="button" className="text-sm font-medium text-sky-800 underline dark:text-sky-300"
            onClick={() => setBelief(row)}>Correct this belief + why</button>
        </div>
      )) : <p>No supported beliefs found.</p>}
    </OpsSection>
    {belief && <CorrectionModal client={client} belief={belief} onClose={() => setBelief(undefined)}
      onSaved={() => {
        setRevision((previous) => previous + 1);
        setBelief(undefined);
      }} />}
  </div>;
}
