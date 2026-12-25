'use client';

import { useEffect, useState } from 'react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { brainGet } from '../../_components/brain';

// #768 Step 8.1: the admin feed. It is just the latest proactive runs that
// found something (GET /proactive/runs); runs with nothing to say are hidden.

type ProactiveRun = {
  id: string;
  job_key: string;
  name: string;
  status: 'done' | 'failed';
  summary_md: string;
  started_at: string;
  error: string | null;
};

export function ProactiveFeed() {
  const [runs, setRuns] = useState<ProactiveRun[] | null>(null);
  const [enabled, setEnabled] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const body = await brainGet<{ runs: ProactiveRun[]; enabled: boolean }>(
          'proactive/runs?limit=10',
        );
        if (cancelled) return;
        setRuns(body.runs);
        setEnabled(Boolean(body.enabled));
      } catch {
        // The feed is optional: a failed load shows nothing, as before.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (!runs || runs.length === 0) return null;

  return (
    <Card data-testid="proactive-feed">
      <CardHeader>
        <CardTitle>Admin feed</CardTitle>
        <CardDescription>
          What the background checks found{enabled ? '' : ' (checks are switched off now)'}.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {runs.map((run) => (
          <div key={run.id} className="rounded border p-3 text-sm" data-testid="proactive-run">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{run.name}</span>
              <span className="text-xs text-muted-foreground">
                {new Date(run.started_at).toLocaleString('en-US', {
                  timeZone: 'America/New_York',
                })}
              </span>
              {run.status === 'failed' && <span className="text-xs text-red-700">failed</span>}
            </div>
            <pre className="mt-1 whitespace-pre-wrap font-sans text-sm">
              {run.status === 'failed' ? run.error : run.summary_md}
            </pre>
          </div>
        ))}
      </CardContent>
    </Card>
  );
}
