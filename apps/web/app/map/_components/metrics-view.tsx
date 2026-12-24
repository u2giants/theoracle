'use client';

import Link from 'next/link';
import { type FormEvent, useState } from 'react';
import { LoadState } from './bits';
import { brainPost } from './brain';
import { useBrain } from './process-flows';

// #520 J1: operational numbers. Every number shows what it counts and leaves out.

type Metric = {
  id: string;
  name: string;
  unit: string;
  definition: string;
  source_system: string;
  function: string | null;
  values: { period: string; value: number; sample_size: number | null }[];
};

const FIELDS: [name: string, label: string, hint: string][] = [
  ['name', 'What the number is called', 'Licensor approval time'],
  ['unit', 'Unit', 'days'],
  ['definition', 'What it counts, from when to when, and what it leaves out', ''],
  ['source_system', 'Where the file came from', 'DesignFlow PLM export'],
  ['period_column', 'Column with the month (2026-11)', 'Month'],
  ['value_column', 'Column with the number', 'Days'],
];

function UploadForm({ onLoaded }: { onLoaded: () => void }) {
  const [problems, setProblems] = useState<string[]>([]);
  const [saved, setSaved] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const file = form.get('file') as File;
    const text = (name: string) => String(form.get(name) ?? '').trim();
    setBusy(true);
    setProblems([]);
    setSaved('');
    try {
      const result = await brainPost<{ months: number }>('metrics/upload', {
        ...Object.fromEntries(FIELDS.map(([name]) => [name, text(name)])),
        key: text('name')
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, '_')
          .replace(/^_+|_+$/g, '')
          .slice(0, 80),
        csv: await file.text(),
      });
      setSaved(`${result.months} month${result.months === 1 ? '' : 's'} loaded.`);
      onLoaded();
    } catch (err) {
      setProblems((err instanceof Error ? err.message : 'The upload failed').split('\n'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="rounded border p-4">
      <summary className="cursor-pointer text-sm font-medium">Load numbers from a file</summary>
      <form onSubmit={submit} className="mt-3 grid gap-3 md:grid-cols-2" data-testid="metric-form">
        {FIELDS.map(([name, label, hint]) => (
          <label key={name} className="block text-sm">
            {label}
            <input
              name={name}
              required
              minLength={name === 'definition' ? 20 : 1}
              placeholder={hint}
              className="mt-1 w-full rounded border bg-background px-2 py-1"
            />
          </label>
        ))}
        <label className="block text-sm">
          CSV file
          <input name="file" type="file" accept=".csv,text/csv" required className="mt-1 block" />
        </label>
        <button type="submit" disabled={busy} className="self-end rounded border px-3 py-1 text-sm">
          {busy ? 'Loading…' : 'Load'}
        </button>
      </form>
      <div role="status">
        {saved && <p className="mt-2 text-sm">{saved}</p>}
        {problems.length > 0 && (
          <div className="mt-2 text-sm text-red-700" data-testid="metric-problems">
            <p>Nothing was loaded. Fix these and try again:</p>
            <ul className="list-disc pl-5">
              {problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </details>
  );
}

function MetricList() {
  const { data, error } = useBrain<{ metrics: Metric[] }>('metrics');
  if (!data) return <LoadState error={error} loading={!error} />;
  if (data.metrics.length === 0) return <p className="text-sm">No numbers yet.</p>;
  return (
    <>
      {data.metrics.map((metric) => (
        <section key={metric.id} className="space-y-2 rounded border p-4" data-testid="metric">
          <h2 className="font-semibold">
            {metric.name} ({metric.unit})
          </h2>
          <p className="max-w-3xl text-sm">{metric.definition}</p>
          <p className="text-xs text-muted-foreground">
            {[metric.function, `From ${metric.source_system}`].filter(Boolean).join(' · ')}
          </p>
          <table className="text-sm tabular-nums">
            <thead>
              <tr className="text-left">
                <th className="pr-6 font-medium">Month</th>
                <th className="pr-6 text-right font-medium">{metric.unit}</th>
                <th className="text-right font-medium">Counted from</th>
              </tr>
            </thead>
            <tbody>
              {metric.values.map((v, i) => (
                <tr key={`${v.period}-${i}`}>
                  <td className="pr-6">{v.period}</td>
                  <td className="pr-6 text-right">{v.value}</td>
                  <td className="text-right">{v.sample_size ?? 'uploaded'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ))}
    </>
  );
}

export function MetricsView({ isAdmin }: { isAdmin: boolean }) {
  const [version, setVersion] = useState(0);
  return (
    <main className="mx-auto max-w-5xl space-y-4 p-6">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <h1 className="text-2xl font-semibold">Numbers</h1>
      <MetricList key={version} />
      {isAdmin && <UploadForm onLoaded={() => setVersion((v) => v + 1)} />}
    </main>
  );
}
