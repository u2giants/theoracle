'use client';

import { useEffect, useRef, useState, type FormEvent } from 'react';
import type { Belief, OpsClient } from '@oracle/shared';
import { buttonClass, ErrorMessage, inputClass } from './ask-client';

export function CorrectionModal({ client, belief, onClose, onSaved }: {
  client: OpsClient;
  belief: Belief;
  onClose: () => void;
  onSaved: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [statement, setStatement] = useState(belief.evidence.finding);
  const [reason, setReason] = useState('');
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending || !statement.trim() || !reason.trim()) return;
    setPending(true);
    setFailed(false);
    try {
      await client.correctBelief(belief.claim_version_id, { statement: statement.trim(), reason: reason.trim() });
      onSaved();
    } catch {
      setFailed(true);
      setPending(false);
    }
  }

  return <dialog ref={dialog} aria-labelledby="correct-belief" className="fixed inset-0 m-auto w-[calc(100%-2rem)] max-w-lg rounded-xl bg-white p-6 text-slate-950 shadow-xl backdrop:bg-slate-950/50 dark:bg-slate-900 dark:text-white"
    onCancel={(event) => { event.preventDefault(); if (!pending) onClose(); }}>
    <form className="space-y-4" onSubmit={save}>
      <h2 id="correct-belief" className="text-xl font-semibold">Correct this belief + why</h2>
      <label className="block space-y-1">Corrected belief
        <textarea className={inputClass} rows={3} required maxLength={2000}
          value={statement} onChange={(event) => setStatement(event.target.value)} />
      </label>
      <label className="block space-y-1">Why is this correct?
        <textarea className={inputClass} rows={3} required maxLength={2000}
          value={reason} onChange={(event) => setReason(event.target.value)} />
      </label>
      {failed && <ErrorMessage />}
      <div className="flex justify-end gap-3">
        <button type="button" className="rounded-lg px-3 py-2" disabled={pending} onClick={onClose}>Cancel</button>
        <button className={buttonClass} disabled={pending || !statement.trim() || !reason.trim()}>
          {pending ? 'Saving…' : 'Save correction'}
        </button>
      </div>
    </form>
  </dialog>;
}

