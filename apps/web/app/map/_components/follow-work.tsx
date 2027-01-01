'use client';

import { useState, type FormEvent } from 'react';
import type { OpsClient, WorkResponse } from '@oracle/shared';
import { buttonClass, ErrorMessage, EvidenceList, inputClass } from './ask-client';

export function FollowWork({ client }: { client: OpsClient }) {
  const [code, setCode] = useState('');
  const [work, setWork] = useState<WorkResponse>();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!code.trim() || pending) return;
    setPending(true);
    setFailed(false);
    setWork(undefined);
    try {
      setWork(await client.followWork(code.trim()));
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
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
        <button className={buttonClass + ' shrink-0'} type="submit" disabled={pending || !code.trim()}>
          {pending ? 'Looking up…' : 'Find work'}
        </button>
      </div>
    </form>
    {failed && <ErrorMessage />}
    {work && <div className="grid gap-6 lg:grid-cols-2" aria-live="polite">
      <section className="min-w-0 space-y-3">
        <h2 className="text-lg font-semibold">Timeline</h2>
        <EvidenceList rows={work.timeline} empty="No timeline records found." />
      </section>
      <section className="min-w-0 space-y-3">
        <h2 className="text-lg font-semibold">Dependencies and schedule slack</h2>
        <EvidenceList rows={work.dependencies} empty="No dependencies found." />
      </section>
    </div>}
  </div>;
}

