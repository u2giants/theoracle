'use client';

import { useCallback, useState, type FormEvent } from 'react';
import { buttonClass, EvidenceList, inputClass } from './ask-client';

import { OpsSection, opsSectionClient } from './ops-section';

const timeline = opsSectionClient('timeline');
const dependencies = opsSectionClient('dependencies');

export function FollowWork() {
  const [code, setCode] = useState('');
  const [lookup, setLookup] = useState({ code: '', attempt: 0 });
  const loadTimeline = useCallback((signal: AbortSignal) => (
    timeline.followWork(lookup.code, signal)
  ), [lookup]);
  const loadDependencies = useCallback((signal: AbortSignal) => (
    dependencies.followWork(lookup.code, signal)
  ), [lookup]);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (code.trim()) setLookup((previous) => ({ code: code.trim(), attempt: previous.attempt + 1 }));
  }

  return <div className="space-y-6">
    <form onSubmit={submit} className="max-w-xl space-y-3">
      <label htmlFor="ops-work-code" className="block font-medium">Work code</label>
      <p id="ops-work-help" className="text-sm text-slate-600 dark:text-slate-300">
        Enter an item, Sales order, Customer PO number, Production PO, Sample, or approval code.
      </p>
      <div className="flex gap-2">
        <input id="ops-work-code" aria-describedby="ops-work-help" className={inputClass}
          required maxLength={160} value={code} onChange={(event) => setCode(event.target.value)} />
        <button className={buttonClass + ' shrink-0'} type="submit" disabled={!code.trim()}>
          Find work
        </button>
      </div>
    </form>
    {lookup.code && <div key={lookup.attempt} className="grid gap-6 lg:grid-cols-2" aria-live="polite">
      <OpsSection title="Timeline" load={loadTimeline}>
        {(work) => <EvidenceList rows={work.timeline} empty="No timeline records found." />}
      </OpsSection>
      <OpsSection title="Dependencies and schedule slack" load={loadDependencies}>
        {(work) => <EvidenceList rows={work.dependencies} empty="No dependencies found." />}
      </OpsSection>
    </div>}
  </div>;
}
