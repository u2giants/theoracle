'use client';

import { EvidenceList } from './ask-client';
import { OpsSection, opsSectionClient } from './ops-section';

const obligations = opsSectionClient('obligations').needsAttention;
const stages = opsSectionClient('stages').needsAttention;
const projected = opsSectionClient('projected').needsAttention;

export function NeedsAttention() {
  return <div className="space-y-6">
    <OpsSection title="Overdue obligations" load={obligations}>
      {(data) => <EvidenceList rows={data.overdue_obligations} empty="No overdue obligations confirmed." />}
    </OpsSection>
    <OpsSection title="Samples and approvals past budget today" load={stages}>
      {(data) => <EvidenceList rows={data.stage_overdue} empty="No Samples or approvals confirmed past budget today." />}
    </OpsSection>
    <OpsSection title="Projected schedule delays" load={projected}>
      {(data) => <EvidenceList rows={data.projected_breaches} empty="No schedule delays projected from confirmed overdue work." />}
    </OpsSection>
  </div>;
}
