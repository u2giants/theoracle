'use client';

import Link from 'next/link';
import { LoadState } from './bits';
import { FoundIn, useBrain, type FoundSource } from './process-flows';

// #520 I6: how one job works here. Built when opened, so it is always current.

type Item = { id: string; name: string; description: string; sources: FoundSource[] };
type Step = {
  n: number;
  name: string;
  input: string;
  output: string;
  decision: string;
  system: string;
  from: string;
  to: string;
  sources: FoundSource[];
};
type Playbook = {
  job: { id: string; name: string; type: string; description: string; linked: { id: string; name: string }[] };
  processes: {
    id: string;
    title: string;
    trigger: string;
    outcome: string;
    may_be_out_of_date: boolean;
    steps: Step[];
  }[];
  links_missing?: boolean;
  systems: Item[];
  documents: Item[];
  rules: Item[];
  exceptions: Item[];
  problems: Item[];
  weak_points: { id: string; title: string; detail: string; sources: FoundSource[] }[];
  unknowns: { id: string; question: string; why: string }[];
};

/** The browser's own print window also saves the page as a PDF. */
export function PrintButton() {
  return (
    <button
      type="button"
      onClick={() => window.print()}
      className="rounded border px-3 py-1 text-sm print:hidden"
    >
      Print or save as PDF
    </button>
  );
}

function Items({ title, items }: { title: string; items: Item[] }) {
  if (items.length === 0) return null;
  return (
    <section className="space-y-2">
      <h2 className="text-lg font-semibold">{title}</h2>
      <ul className="space-y-2 text-sm">
        {items.map((item) => (
          <li key={item.id}>
            <Link href={`/map/entity/${item.id}`} className="font-medium underline">
              {item.name}
            </Link>
            {item.description && <p>{item.description}</p>}
            <FoundIn sources={item.sources} />
          </li>
        ))}
      </ul>
    </section>
  );
}

function StepLine({ step }: { step: Step }) {
  return (
    <li className="space-y-0.5">
      <p className="font-medium">{step.name}</p>
      <p>
        {[
          step.from && `Comes from ${step.from}.`,
          step.input && `Needs: ${step.input}.`,
          step.decision && `Decides: ${step.decision}`,
          step.system && `Done in ${step.system}.`,
          step.output && `Gives: ${step.output}.`,
          step.to && `Goes to ${step.to}.`,
        ]
          .filter(Boolean)
          .join(' ')}
      </p>
      <FoundIn sources={step.sources} />
    </li>
  );
}

export function PlaybookView({ entityId }: { entityId: string }) {
  const { data, error } = useBrain<Playbook>(`playbook/${encodeURIComponent(entityId)}`);
  return (
    <main className="mx-auto max-w-3xl space-y-6 p-6" data-testid="playbook">
      <Link href="/map/playbook" className="text-sm underline print:hidden">
        ← Jobs
      </Link>
      {!data ? (
        <LoadState error={error} loading={!error} />
      ) : (
        <>
          <div className="flex items-start justify-between gap-3">
            <h1 className="text-2xl font-semibold">How the job works: {data.job.name}</h1>
            <PrintButton />
          </div>
          {data.job.linked.length > 0 && (
            <p className="text-sm">
              {data.job.type === 'Person' ? 'Role: ' : 'Done by: '}
              {data.job.linked.map((other, i) => (
                <span key={other.id}>
                  {i > 0 && ', '}
                  <Link href={`/map/playbook/${other.id}`} className="underline">
                    {other.name}
                  </Link>
                </span>
              ))}
            </p>
          )}
          {data.job.description && <p>{data.job.description}</p>}
          <section className="space-y-4">
            <h2 className="text-lg font-semibold">The work, step by step</h2>
            {data.processes.length === 0 && (
              <p className="text-sm">Oracle knows no repeated process this job takes part in yet.</p>
            )}
            {data.processes.map((process) => (
              <div key={process.id} className="space-y-2 rounded border p-4 text-sm">
                <h3 className="font-semibold">
                  <Link href={`/map/flow/${process.id}`} className="underline">
                    {process.title}
                  </Link>
                </h3>
                {process.may_be_out_of_date && (
                  <p className="text-red-700">May be out of date: nothing recent shows this.</p>
                )}
                {process.trigger && <p>Starts when: {process.trigger}</p>}
                <ul className="list-disc space-y-3 pl-5">
                  {process.steps.map((step) => (
                    <StepLine key={step.n} step={step} />
                  ))}
                </ul>
                {process.outcome && <p>Ends with: {process.outcome}</p>}
              </div>
            ))}
          </section>
          {data.links_missing && (
            <p className="text-sm">
              Rules, systems, documents and known problems could not be loaded just now. Try again in a
              few minutes.
            </p>
          )}
          <Items title="Rules" items={data.rules} />
          <Items title="Exceptions" items={data.exceptions} />
          <Items title="Systems" items={data.systems} />
          <Items title="Documents" items={data.documents} />
          <Items title="Known problems" items={data.problems} />
          {data.weak_points.length > 0 && (
            <section className="space-y-2">
              <h2 className="text-lg font-semibold">Weak points in this work</h2>
              <ul className="space-y-2 text-sm">
                {data.weak_points.map((point) => (
                  <li key={point.id}>
                    <p className="font-medium">{point.title}</p>
                    <p>{point.detail}</p>
                    <FoundIn sources={point.sources} />
                  </li>
                ))}
              </ul>
            </section>
          )}
          {data.unknowns.length > 0 && (
            <section className="space-y-2">
              <h2 className="text-lg font-semibold">Not known yet</h2>
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {data.unknowns.map((gap) => (
                  <li key={gap.id}>{gap.question}</li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </main>
  );
}

export function JobList() {
  const { data, error } = useBrain<{
    jobs: { id: string; name: string; processes: number }[];
  }>('playbook');
  return (
    <main className="mx-auto max-w-3xl space-y-4 p-6">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <h1 className="text-2xl font-semibold">How each job works</h1>
      {!data ? (
        <LoadState error={error} loading={!error} />
      ) : data.jobs.length === 0 ? (
        <p className="text-sm">No repeated process names who does it yet.</p>
      ) : (
        <ul className="space-y-1 text-sm">
          {data.jobs.map((job) => (
            <li key={job.id}>
              <Link href={`/map/playbook/${job.id}`} className="underline" data-testid="job-link">
                {job.name}
              </Link>{' '}
              <span className="text-muted-foreground">
                {job.processes} process{job.processes === 1 ? '' : 'es'}
              </span>
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}
