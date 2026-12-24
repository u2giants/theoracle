'use client';

import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { brainPost } from './brain';

// #520 G4: any employee can say what is wrong with an answer they got.

const KINDS = [
  ['wrong', 'Wrong'],
  ['out_of_date', 'Out of date'],
  ['incomplete', 'Something is missing'],
] as const;

export function AnswerFeedback({ turnId }: { turnId: string }) {
  const [kind, setKind] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [state, setState] = useState<'open' | 'busy' | 'sent'>('open');
  const [error, setError] = useState('');

  async function send() {
    setState('busy');
    setError('');
    try {
      await brainPost(`answer/turns/${turnId}/feedback`, { kind, note });
      setState('sent');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'That did not work');
      setState('open');
    }
  }

  if (state === 'sent') {
    return (
      <p className="text-xs" role="status" data-testid="answer-feedback">
        Thank you. An admin reviews it, then Oracle learns it.
      </p>
    );
  }
  return (
    <div className="space-y-2 text-xs" data-testid="answer-feedback">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-muted-foreground">Is this answer not right?</span>
        {KINDS.map(([value, label]) => (
          <button
            key={value}
            type="button"
            aria-pressed={kind === value}
            onClick={() => setKind(value)}
            className={`rounded border px-2 py-0.5 ${kind === value ? 'bg-muted font-medium' : ''}`}
          >
            {label}
          </button>
        ))}
      </div>
      {kind && (
        <div className="space-y-2">
          <label className="block space-y-1">
            <span>What is right?</span>
            <textarea
              value={note}
              onChange={(event) => setNote(event.target.value)}
              rows={2}
              maxLength={4000}
              className="w-full rounded border p-2 text-sm"
            />
          </label>
          <Button size="sm" disabled={!note.trim() || state === 'busy'} onClick={() => void send()}>
            {state === 'busy' ? 'Sending…' : 'Send'}
          </Button>
          <p role="status" className="text-red-700">
            {error}
          </p>
        </div>
      )}
    </div>
  );
}
