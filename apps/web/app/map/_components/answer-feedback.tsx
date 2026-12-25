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

type Citation = { title: string; quote: string };

export function AnswerFeedback({
  turnId,
  citations,
}: {
  turnId: string;
  citations: Citation[];
}) {
  const [kind, setKind] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [about, setAbout] = useState('');
  const [state, setState] = useState<'open' | 'busy' | 'sent'>('open');
  const [error, setError] = useState('');

  async function send() {
    setState('busy');
    setError('');
    try {
      await brainPost(`answer/turns/${turnId}/feedback`, {
        kind,
        note,
        ...(about && { citation: Number(about) }),
      });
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
          {kind !== 'incomplete' && citations.length > 1 && (
            <label className="block space-y-1">
              <span>Which statement? (if you know)</span>
              <select
                value={about}
                onChange={(event) => setAbout(event.target.value)}
                className="w-full rounded border p-1 text-sm"
              >
                <option value="">Not sure</option>
                {citations.map((citation, index) => (
                  <option key={index} value={index + 1}>
                    {`[${index + 1}] ${citation.title}: ${citation.quote}`.slice(0, 120)}
                  </option>
                ))}
              </select>
            </label>
          )}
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
