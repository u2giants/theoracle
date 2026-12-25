'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { brainGet } from './brain';

// #768 Step 8.3: "Your Company Map Starting Point". Built only from what the
// Company Map already holds about the signed-in employee; no onboarding
// documents. Loads after the page, so it never slows the question box.

type Slice = {
  employee: { name: string; role: string | null; department: string | null };
  role: { id: string; name: string } | null;
  function: { key: string; name: string } | null;
  threads: { source_id: string; title: string; origin: string }[];
  accounts: { id: string; name: string; type: string }[];
  starter_prompts: { kind: string; prompt: string }[];
};

const DISMISS_KEY = 'oracle.onboarding.dismissed';

export function OnboardingCard({ onPick }: { onPick: (prompt: string) => void }) {
  const [slice, setSlice] = useState<Slice | null>(null);
  const [hidden, setHidden] = useState(true);

  useEffect(() => {
    let cancelled = false;
    const handle = setTimeout(() => {
      if (window.localStorage.getItem(DISMISS_KEY) === '1') return;
      setHidden(false);
      brainGet<Slice>('onboarding/slice/me')
        .then((body) => {
          if (!cancelled) setSlice(body);
        })
        .catch(() => undefined); // the card is optional; asking still works
    }, 0);
    return () => {
      cancelled = true;
      clearTimeout(handle);
    };
  }, []);

  if (hidden || !slice) return null;

  const role = slice.role?.name ?? slice.employee.role;
  return (
    <section className="space-y-2 rounded border bg-muted/40 p-4" data-testid="onboarding-card">
      <div className="flex items-start justify-between gap-2">
        <h2 className="font-semibold">Your Company Map Starting Point</h2>
        <button
          type="button"
          className="text-xs text-muted-foreground underline"
          onClick={() => {
            window.localStorage.setItem(DISMISS_KEY, '1');
            setHidden(true);
          }}
        >
          Hide
        </button>
      </div>
      <p className="text-sm" data-testid="onboarding-role">
        {role ? `Role: ${role}` : 'Role: not known yet'}
        {slice.function ? ` · ${slice.function.name}` : ''}
        {slice.role && (
          <>
            {' · '}
            <Link href={`/map/playbook/${slice.role.id}`} className="underline">
              How this job works
            </Link>
          </>
        )}
      </p>
      {slice.accounts.length > 0 && (
        <p className="text-sm">
          Accounts in your recent work:{' '}
          {slice.accounts.map((account, index) => (
            <span key={account.id}>
              {index > 0 && ', '}
              <Link href={`/map/entity/${account.id}`} className="underline">
                {account.name}
              </Link>
            </span>
          ))}
        </p>
      )}
      {slice.threads.length > 0 && (
        <p className="text-sm">
          Recent threads:{' '}
          {slice.threads.map((thread, index) => (
            <span key={thread.source_id}>
              {index > 0 && ', '}
              <Link href={`/map/source/${thread.source_id}`} className="underline">
                {thread.title}
              </Link>
            </span>
          ))}
        </p>
      )}
      <div className="space-y-1">
        <p className="text-xs text-muted-foreground">Try asking:</p>
        {slice.starter_prompts.map((item) => (
          <button
            key={item.kind}
            type="button"
            data-testid="starter-prompt"
            className="block w-full rounded border bg-background px-2 py-1 text-left text-sm hover:bg-muted"
            onClick={() => onPick(item.prompt)}
          >
            {item.prompt}
          </button>
        ))}
      </div>
    </section>
  );
}
