'use client';

import { useEffect, useState } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { brainGet } from '../../_components/brain';

type Commitment = {
  id: string;
  what: string;
  owner: string | null;
  due_on: string | null;
  said_on: string;
  state: 'overdue' | 'quiet' | 'open';
};

// Calendar days without a time: read them as written, in no time zone.
function day(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-US', {
    timeZone: 'UTC',
    dateStyle: 'medium',
  });
}

const GROUPS: { state: Commitment['state']; heading: string }[] = [
  { state: 'overdue', heading: 'Past the promised day' },
  { state: 'quiet', heading: 'Two weeks or more, no day given' },
  { state: 'open', heading: 'Still in time' },
];

export function CommitmentsClient() {
  const [rows, setRows] = useState<Commitment[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const body = await brainGet<Commitment[]>('meetings/commitments');
        if (!cancelled) setRows(body);
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Could not load the to-dos');
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) return <p className="text-sm text-red-700">{error}</p>;
  if (rows === null) return <p className="text-sm text-muted-foreground">Loading to-dos…</p>;

  return (
    <Card data-testid="commitments">
      <CardHeader className="pb-2">
        <CardTitle className="text-base">To-dos from calls</CardTitle>
        <p className="text-xs text-muted-foreground">
          What people took on in a call. An item leaves this list when a later call says it is done.
          Work finished without being mentioned in a call stays here, so check before asking anyone.
        </p>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {rows.length === 0 && <p className="text-muted-foreground">No open to-dos.</p>}
        {GROUPS.map(({ state, heading }) => {
          const items = rows.filter((r) => r.state === state);
          if (items.length === 0) return null;
          return (
            <section key={state}>
              <h2 className="font-medium">
                {heading} ({items.length})
              </h2>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {items.map((r) => (
                  <li key={r.id} data-testid="commitment">
                    {r.what}
                    <span className="text-muted-foreground">
                      {' '}
                      · {r.owner ?? 'nobody named'} · said {day(r.said_on)}
                      {r.due_on ? ` · due ${day(r.due_on)}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          );
        })}
      </CardContent>
    </Card>
  );
}
