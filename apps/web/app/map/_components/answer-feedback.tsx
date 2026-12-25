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

type Statement = { chunk_id: string | null; quote: string };

export function AnswerFeedback({
  turnId,
  statements,
}: {
  turnId: string;
  statements: Statement[];
}) {
  const [kind, setKind] = useState<string | null>(null);
  const [note, setNote] = useState('');
  // The only cited statement is the one meant; among several the employee may point.
  const [about, setAbout] = useState(statements.length === 1 ? '0' : '');
  const [state, setState] = useState<'open' | 'busy' | 'sent'>('open');
  const [error, setError] = useState('');

  async function send() {
    setState('busy');
    setError('');
    try {
      const statement = about === '' ? undefined : statements[Number(about)];
      await brainPost(`answer/turns/${turnId}/feedback`, {
        kind,
        note,
        ...(statement && { chunk_id: statement.chunk_id, quote: statement.quote }),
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
          {kind !== 'incomplete' && statements.length > 1 && (
            <label className="block space-y-1">
              <span>Which statement? (if you know)</span>
              <select
                value={about}
                onChange={(event) => setAbout(event.target.value)}
                className="w-full rounded border p-1 text-sm"
              >
                <option value="">Not sure</option>
                {statements.map((statement, index) => (
                  <option key={index} value={index}>
                    {statement.quote.length > 120
                      ? `${statement.quote.slice(0, 120)}…`
                      : statement.quote}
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
