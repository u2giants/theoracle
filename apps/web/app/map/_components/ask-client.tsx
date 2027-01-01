'use client';

import Link from 'next/link';
import { type AnswerResponse, type Sentence } from '@oracle/shared';
import { opsSectionClient } from './ops-section';
import { NeedsAttention } from './needs-attention';
import { FollowWork } from './follow-work';
import { PatternsView } from './patterns-view';
import { Fragment, useEffect, useState, type FormEvent, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import { Button } from '@/components/ui/button';
import { brainDelete, brainGet, brainPost, sourceHref } from './brain';
import { AnswerFeedback } from './answer-feedback';
import { OnboardingCard } from './onboarding-card';

type Citation = {
  source_id: string;
  title: string;
  chunk_id: string | null;
  quote: string;
  locator: Record<string, unknown> | null;
};

type CalculationSource = { source_id: string; title: string };

type CalculationRef = {
  id: string;
  kind: string;
  method: string;
  label: string;
  scope: string;
  unit: string;
  result: number | null;
  display_value: string;
  denominator: number;
  verified_at: string;
  input_record_count: number;
  input_source_count: number;
  input_sources: CalculationSource[];
  input_sources_truncated?: boolean;
};

type Answer = {
  answer_md: string;
  citations: Citation[];
  calculations?: CalculationRef[];
  mode_used: string;
  entities: { id: string; name?: string; canonical_name?: string; type?: string }[];
  communities: { id: string; level: number; title: string }[];
  unknowns?: string[];
  functions_consulted?: { id?: string | null; key?: string | null; name: string }[];
  context_tokens?: number;
  trace_id?: string;
  strategies_fired?: string[];
  conversation_id?: string;
  turn_id?: string;
  noted?: string;
  records_freshness?: {
    checked_through: string | null;
    behind: boolean;
    behind_since: string | null;
  };
};

const EST_TIME = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  timeZoneName: 'short',
});

function RecordsFreshness({ freshness }: { freshness: NonNullable<Answer['records_freshness']> }) {
  const at = (value: string | null) => (value ? EST_TIME.format(new Date(value)) : 'unknown');
  if (freshness.behind) {
    return (
      <p className="rounded border border-amber-300 bg-amber-50 px-2 py-1 text-xs text-amber-900" data-testid="records-freshness" role="status">
        {freshness.behind_since
          ? `Some company mail is behind: records may be missing after ${at(freshness.behind_since)}.`
          : 'Mail coverage is uncertain.'}{' '}Recent
        events may not be reflected in this answer.
      </p>
    );
  }
  return (
    <p className="text-xs text-muted-foreground" data-testid="records-freshness">
      Company mail checked through {at(freshness.checked_through)}.
    </p>
  );
}

type TraceItem = {
  id: string;
  kind: string;
  title?: string;
  source_id?: string;
  arms?: string[];
  rag_only?: boolean;
  neighbor_of?: string;
};

type Trace = {
  id: string;
  strategies_fired: string[];
  candidates_retrieved: TraceItem[];
  items_kept_in_budget: TraceItem[];
  items_dropped_by_budget: TraceItem[];
  context_tokens: number;
  latency_ms: number;
};

// Advisor lenses (#768 Step 6.2): the brain owns the checklists; this is only the picker.
const LENS_OPTIONS = [
  { value: '', label: 'Everyone (no lens)' },
  { value: 'coo', label: 'COO' },
  { value: 'licensing', label: 'Licensing' },
  { value: 'pm', label: 'Product manager' },
  { value: 'sourcing_china', label: 'Sourcing / China office' },
  { value: 'finance', label: 'Finance' },
  { value: 'sales', label: 'Sales' },
];

type Turn = { question: string; answer: Answer | null; error: string | null };

function citationHref(cite: Citation): string {
  const link = cite.locator?.permalink;
  if (
    cite.locator?.origin === 'business_rules' &&
    typeof link === 'string' &&
    link.startsWith('https://github.com/popcre/shared-db/blob/')
  ) {
    return link;
  }
  return sourceHref(cite.source_id, cite.chunk_id);
}

// Turn every [n] marker in rendered text into a link to the cited passage.
function withCitationLinks(children: ReactNode, citations: Citation[]): ReactNode {
  if (typeof children === 'string') {
    const parts = children.split(/(\[\d+\])/g);
    return parts.map((part, index) => {
      const match = /^\[(\d+)\]$/.exec(part);
      const cite = match ? citations[Number(match[1]) - 1] : undefined;
      if (!match || !cite) return <Fragment key={index}>{part}</Fragment>;
      return (
        <Link
          key={index}
          href={citationHref(cite)}
          data-testid="citation-marker"
          title={`${cite.title}: “${cite.quote}”`}
          className="text-blue-700 underline"
        >
          {part}
        </Link>
      );
    });
  }
  if (Array.isArray(children)) {
    return children.map((child, index) => (
      <Fragment key={index}>{withCitationLinks(child, citations)}</Fragment>
    ));
  }
  return children;
}

function TraceList({ label, items, testId }: { label: string; items: TraceItem[]; testId: string }) {
  return (
    <div data-testid={testId}>
      <p className="font-medium">
        {label}: {items.length}
      </p>
      {items.length > 0 && (
        <ul className="list-disc pl-5">
          {items.map((item) => (
            <li key={item.id}>
              {item.title ?? `[title removed] ${item.id}`}
              {item.arms && item.arms.length > 0 && ` (${item.arms.join(' + ')})`}
              {item.rag_only && ' [operational record]'}
              {item.neighbor_of && ' [neighbouring message]'}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// Admin-only, collapsed by default: what retrieval found and what fit the budget.
function RetrievalTrace({ traceId }: { traceId: string }) {
  const [open, setOpen] = useState(false);
  const [trace, setTrace] = useState<Trace | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [loading, setLoading] = useState(false);

  async function toggle() {
    const next = !open;
    setOpen(next);
    if (next && !trace && !loading) {
      setError(null);
      setLoading(true);
      try {
        setTrace(await brainGet<Trace>(`answer/traces/${traceId}`));
      } catch (err) {
        setError(err instanceof Error ? err.message : 'trace failed');
      } finally {
        setLoading(false);
      }
    }
  }

  return (
    <div className="rounded border p-2 text-xs" data-testid="retrieval-trace">
      <button type="button" onClick={toggle} className="underline" aria-expanded={open}>
        {open ? '▾' : '▸'} Retrieval trace
      </button>
      {open && (
        <div className="mt-2 space-y-2">
          {error && <p className="text-red-700">Could not load the trace: {error}</p>}
          {!trace && !error && <p className="text-muted-foreground">Loading…</p>}
          {trace && (
            <>
              <p data-testid="trace-strategies">
                Strategies fired: {trace.strategies_fired.join(', ') || '(none)'}
              </p>
              <p>
                Context tokens: {trace.context_tokens} · Latency: {trace.latency_ms} ms
              </p>
              <TraceList
                label="Retrieved"
                items={trace.candidates_retrieved}
                testId="trace-retrieved"
              />
              <TraceList
                label="Kept in budget"
                items={trace.items_kept_in_budget}
                testId="trace-kept"
              />
              <TraceList
                label="Dropped by budget"
                items={trace.items_dropped_by_budget}
                testId="trace-dropped"
              />
            </>
          )}
        </div>
      )}
    </div>
  );
}

function AnswerView({ answer, isAdmin }: { answer: Answer; isAdmin: boolean }) {
  const link = (children: ReactNode) => withCitationLinks(children, answer.citations);
  return (
    <div className="space-y-3" data-testid="answer">
      <div className="space-y-2 text-sm [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5">
        <ReactMarkdown
          components={{
            p: ({ children }) => <p>{link(children)}</p>,
            li: ({ children }) => <li>{link(children)}</li>,
          }}
        >
          {answer.answer_md}
        </ReactMarkdown>
      </div>
      {answer.noted && (
        <p className="rounded border px-3 py-2 text-sm" role="status" data-testid="noted">
          {answer.noted}
        </p>
      )}
      {answer.unknowns && answer.unknowns.length > 0 && (
        <div className="space-y-1 text-sm">
          <p className="font-medium">Unresolved topics</p>
          <ul className="list-disc pl-5">
            {answer.unknowns.map((topic) => (
              <li key={topic}>{topic}</li>
            ))}
          </ul>
        </div>
      )}
      {answer.citations.length > 0 && (
        <ol className="list-decimal space-y-1 pl-5 text-xs">
          {answer.citations.map((cite, index) => (
            <li key={`${cite.source_id}-${index}`}>
              <Link href={citationHref(cite)} className="underline">
                {cite.title}
              </Link>
              : “{cite.quote}”
            </li>
          ))}
        </ol>
      )}
      {answer.calculations && answer.calculations.length > 0 && (
        <section className="min-w-0 space-y-2 rounded border p-3 text-xs" aria-label="Calculation references" data-testid="calculation-references">
          <h3 className="font-medium">Calculation references</h3>
          {answer.calculations.map((calc) => (
            <div key={calc.id} id={`calc-${calc.id}`} className="min-w-0 space-y-1 break-words border-t pt-2 first:border-t-0 first:pt-0" data-testid="calculation-reference">
              <p className="break-words font-medium">{calc.label}: {calc.display_value} <span className="font-normal text-muted-foreground">(calc:{calc.id})</span></p>
              <p className="break-words text-muted-foreground">Method: {calc.method}{calc.denominator > 0 ? ` · n=${calc.denominator.toLocaleString()}` : ''}</p>
              <p className="break-words text-muted-foreground">Scope: {calc.scope}</p>
              <p className="text-muted-foreground" data-testid="calculation-verified-at">Last verified: {EST_TIME.format(new Date(calc.verified_at))}</p>
              <details data-testid="calculation-inputs">
                <summary className="cursor-pointer underline">Permitted input records ({calc.input_record_count.toLocaleString()} across {calc.input_source_count.toLocaleString()} source{calc.input_source_count === 1 ? '' : 's'})</summary>
                <ul className="mt-1 list-disc space-y-0.5 pl-5">
                  {calc.input_sources.map((source) => (
                    <li key={source.source_id} className="break-words"><Link href={sourceHref(source.source_id, null)} className="break-words underline">{source.title}</Link></li>
                  ))}
                </ul>
                {calc.input_sources_truncated && <p className="mt-1 text-muted-foreground">Showing {calc.input_sources.length} of {calc.input_source_count.toLocaleString()} permitted sources.</p>}
              </details>
            </div>
          ))}
        </section>
      )}
      {answer.strategies_fired?.some((s) => s.startsWith('skipped_') || s.startsWith('answer_budget') || s.endsWith('_timeout')) && (
        <p className="text-xs text-amber-900" data-testid="evidence-limited" role="status">
          Some evidence could not be checked in time, so this answer rests on less evidence than
          usual. Ask again later for a fuller answer.
        </p>
      )}
      {answer.records_freshness && <RecordsFreshness freshness={answer.records_freshness} />}
      <div className="text-xs text-muted-foreground" data-testid="answer-meta">
        <p>Mode used: {answer.mode_used}</p>
        {answer.entities.length > 0 && (
          <p>
            Consulted:{' '}
            {answer.entities.map((entity, index) => (
              <Fragment key={entity.id}>
                {index > 0 && ', '}
                <Link href={`/map/entity/${entity.id}`} className="underline">
                  {entity.name ?? entity.canonical_name ?? entity.id}
                </Link>
              </Fragment>
            ))}
          </p>
        )}
        {answer.communities.length > 0 && (
          <p>
            Areas consulted:{' '}
            {answer.communities.map((community, index) => (
              <Fragment key={community.id}>
                {index > 0 && ', '}
                <Link href={`/map/community/${community.id}`} className="underline">
                  {community.title}
                </Link>
              </Fragment>
            ))}
          </p>
        )}
        {answer.functions_consulted && answer.functions_consulted.length > 0 && (
          <p data-testid="functions-consulted">
            Functions consulted: {answer.functions_consulted.map((fn) => fn.name).join(', ')}
          </p>
        )}
        {typeof answer.context_tokens === 'number' && (
          <p data-testid="context-tokens">Context tokens: {answer.context_tokens}</p>
        )}
      </div>
      {answer.turn_id && (
        <AnswerFeedback
          key={answer.turn_id}
          turnId={answer.turn_id}
          citations={answer.citations}
        />
      )}
      {isAdmin && answer.trace_id && <RetrievalTrace traceId={answer.trace_id} />}
    </div>
  );
}

type Answerable = { turn_id: string; question: string; conversation_id: string };

// #520 H2: questions this person asked that Oracle could not answer then and can now.
function NowAnswerable({
  busy,
  onAsk,
}: {
  busy: boolean;
  onAsk: (item: Answerable) => void;
}) {
  const [items, setItems] = useState<Answerable[]>([]);
  useEffect(() => {
    let cancelled = false;
    brainGet<{ questions?: Answerable[] }>('conversations/answerable')
      .then((body) => {
        if (!cancelled) setItems(body.questions ?? []);
      })
      .catch(() => undefined); // asking still works without it
    return () => {
      cancelled = true;
    };
  }, []);
  if (items.length === 0) return null;
  return (
    <section className="space-y-2 rounded border p-4" data-testid="now-answerable">
      <h2 className="font-semibold">Oracle can now answer what you asked</h2>
      <ul className="list-disc space-y-1 pl-5 text-sm">
        {items.map((item) => (
          <li key={item.turn_id}>
            <button
              type="button"
              className="text-left underline"
              disabled={busy}
              onClick={() => {
                setItems((all) => all.filter((other) => other !== item));
                onAsk(item);
              }}
            >
              {item.question}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function AskClient({ isAdmin = false }: { isAdmin?: boolean }) {
  const [question, setQuestion] = useState('');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const [lens, setLens] = useState('');
  // The server keeps the conversation; this only says which one it is.
  const [conversationId, setConversationId] = useState<string | undefined>();
  const [cleared, setCleared] = useState('');

  async function clearHistory() {
    if (!window.confirm('Delete every question you asked Oracle, with its answer?')) return;
    try {
      await brainDelete('conversations');
      setTurns([]);
      setConversationId(undefined);
      setCleared('Your question history is deleted.');
    } catch (err) {
      setCleared(err instanceof Error ? err.message : 'That did not work');
    }
  }

  async function submit(asked: string, conversation: string | undefined) {
    const text = asked.trim();
    if (!text || busy) return;
    setBusy(true);
    setCleared('');
    setQuestion('');
    const history = turns
      .filter((turn) => turn.answer)
      .flatMap((turn) => [
        { role: 'user', content: turn.question },
        { role: 'assistant', content: turn.answer?.answer_md ?? '' },
      ])
      .slice(-6);
    setTurns((prev) => [...prev, { question: text, answer: null, error: null }]);
    try {
      const answer = await brainPost<Answer>(
        'answer',
        {
          question: text,
          mode: 'auto',
          history,
          ...(lens && { lens }),
          ...(conversation && { conversation_id: conversation }),
        },
      );
      setConversationId(answer.conversation_id);
      setTurns((prev) =>
        prev.map((turn, index) => (index === prev.length - 1 ? { ...turn, answer } : turn)),
      );
    } catch (err) {
      const message = err instanceof Error ? err.message : 'answer failed';
      setTurns((prev) =>
        prev.map((turn, index) => (index === prev.length - 1 ? { ...turn, error: message } : turn)),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-3xl space-y-4 p-6">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <h1 className="text-2xl font-semibold">Ask the Company Map</h1>
      <NowAnswerable
        busy={busy}
        onAsk={(item) => {
          void brainPost(`conversations/turns/${item.turn_id}/seen`, {}).catch(() => undefined);
          void submit(item.question, item.conversation_id);
        }}
      />
      {turns.length === 0 && <OnboardingCard onPick={setQuestion} />}
      <div className="space-y-6">
        {turns.map((turn, index) => (
          <div key={index} className="space-y-2">
            <p className="rounded bg-muted px-3 py-2 text-sm font-medium">{turn.question}</p>
            {turn.answer && <AnswerView answer={turn.answer} isAdmin={isAdmin} />}
            {turn.error && <p className="text-sm text-red-700">Could not answer: {turn.error}</p>}
            {!turn.answer && !turn.error && (
              <p className="text-sm text-muted-foreground">Thinking…</p>
            )}
          </div>
        ))}
      </div>
      <form
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          void submit(question, conversationId);
        }}
        className="space-y-2"
      >
        <textarea
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          rows={3}
          placeholder="For example: Where does licensing approval stall and why?"
          className="w-full rounded border p-2 text-sm"
          aria-label="Question"
        />
        <label className="flex items-center gap-2 text-sm">
          View as
          <select
            value={lens}
            onChange={(event) => setLens(event.target.value)}
            className="rounded border px-2 py-1 text-sm"
            aria-label="Lens"
            data-testid="lens-select"
          >
            {LENS_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <Button type="submit" disabled={busy || !question.trim()}>
          {busy ? 'Answering…' : 'Ask'}
        </Button>
      </form>
      <p className="text-xs text-muted-foreground">
        Oracle keeps your questions to learn what is missing.{' '}
        <button type="button" onClick={clearHistory} className="underline">
          Delete my question history
        </button>{' '}
        <span role="status">{cleared}</span>
      </p>
    </main>
  );
}

const client = opsSectionClient();
const panels = ['Ask Oracle', 'Needs Attention', 'Follow the Work', 'Patterns & Recommendations'] as const;

const systems = {
  mail: 'Email', teams_chat: 'Teams', teams_file: 'Teams',
  clickup_private_task: 'ClickUp', clickup_private_file: 'ClickUp',
} as const;

const timestamp = new Intl.DateTimeFormat('en-US', {
  month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit',
  timeZone: 'America/New_York', timeZoneName: 'short',
});
const coverageDate = new Intl.DateTimeFormat('en-US', {
  dateStyle: 'medium', timeZone: 'America/New_York',
});

export const buttonClass = 'rounded-lg bg-sky-800 px-4 py-2.5 font-medium text-white hover:bg-sky-900 disabled:opacity-50 dark:bg-sky-700';
export const inputClass = 'w-full rounded-lg border border-slate-300 bg-transparent px-3 py-2.5 dark:border-slate-600';

export function EvidenceList({ rows, empty }: { rows: Sentence[]; empty: string }) {
  if (!rows.length) return <p className="text-sm text-slate-600 dark:text-slate-300">{empty}</p>;
  return (
    <ol className="space-y-3">
      {rows.map(({ finding, badge, citations }, rowIndex) => (
        <li key={rowIndex} className="rounded-xl border border-slate-200 p-4 dark:border-slate-700">
          <span className={`inline-block rounded-full px-2.5 py-1 text-xs font-medium ${badge === 'Certified Business Rule'
            ? 'bg-emerald-100 text-emerald-900' : 'bg-sky-100 text-sky-900'}`}>{badge}</span>
          <p className="my-2 text-base">{finding}</p>
          <ul aria-label="Evidence" className="grid gap-2 sm:grid-cols-2">
            {citations.map((source, index) => (
              <li key={index} className="min-w-0 rounded-lg bg-slate-100 p-3 text-sm break-words dark:bg-slate-800">
                <p className="mb-1 font-medium capitalize">{'raw_withheld' in source ? 'said' : source.kind}</p>
                {'raw_withheld' in source ? (
                  <p>{systems[source.origin]} · {timestamp.format(new Date(source.said_at))}</p>
                ) : source.kind === 'said' ? (
                  <>
                    {'said_by' in source && <p>{source.said_by} · {timestamp.format(new Date(source.said_at))}</p>}
                    <blockquote className="border-l-2 border-slate-400 pl-2">{source.quote}</blockquote>
                  </>
                ) : source.kind === 'recorded' ? (
                  <p>{source.system} · {source.record_key} · {timestamp.format(new Date(source.occurred_at))}</p>
                ) : (
                  <p>Calculation {source.calc_run_id} · {source.cohort_n} in cohort<br />
                    {coverageDate.format(new Date(source.coverage.start))} to {coverageDate.format(new Date(source.coverage.end))}
                    {source.coverage.complete ? ' · complete coverage' : ' · partial coverage'}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ol>
  );
}

export function ErrorMessage() {
  return <p role="alert" className="text-sm text-red-700 dark:text-red-300">Oracle could not complete the request. Please try again.</p>;
}

function OpsAskForm() {
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState<AnswerResponse>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(false);

  async function submit(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (!question.trim() || pending) return;
    const continuation = !event && answer?.continuation;
    setPending(true);
    if (!continuation) setAnswer(undefined);
    setError(false);
    try {
      const page = await client.answer({ question: question.trim(), ...(continuation || {}) });
      setAnswer(continuation && answer ? { ...page, sentences: [...answer.sentences, ...page.sentences] } : page);
    } catch {
      setError(true);
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="space-y-5">
      <form className="space-y-3" onSubmit={submit}>
        <label className="block font-medium" htmlFor="ops-question">What do you need to decide?</label>
        <textarea id="ops-question" rows={3} maxLength={2000} required
          className={inputClass} value={question} onChange={(event) => {
            setQuestion(event.target.value);
            setAnswer(undefined);
          }} disabled={pending} />
        <button type="submit" className={buttonClass} disabled={pending || !question.trim()}>
          {pending ? 'Searching…' : 'Ask Oracle'}
        </button>
      </form>
      {error && <ErrorMessage />}
      {answer && <div aria-live="polite">
        <EvidenceList rows={answer.sentences} empty={answer.message ?? 'Not found.'} />
        {answer.continuation && <button type="button" className={buttonClass} disabled={pending}
          onClick={() => void submit()}>Read more of this file</button>}
      </div>}
    </div>
  );
}

export function Operations() {
  const [panel, setPanel] = useState<(typeof panels)[number]>('Ask Oracle');

  return (
    <main className="mx-auto w-full max-w-6xl space-y-8 px-5 py-8 sm:px-8">
      <header className="space-y-3">
        <Link href="/map" className="text-sm font-medium text-sky-800 underline dark:text-sky-300">Company Map</Link>
        <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">Operations</h1>
      </header>
      <nav aria-label="Operations views" className="flex flex-wrap gap-2 border-b border-slate-200 pb-4 dark:border-slate-700">
        {panels.map((name) => (
          <button key={name} type="button" aria-pressed={panel === name} onClick={() => setPanel(name)}
            className={`rounded-lg px-3 py-2 text-sm font-medium ${panel === name
              ? 'bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900'
              : 'hover:bg-slate-100 dark:hover:bg-slate-800'}`}>{name}</button>
        ))}
      </nav>
      <section aria-label={panel}>
        {panel === 'Ask Oracle' && <OpsAskForm />}
        {panel === 'Needs Attention' && <NeedsAttention />}
        {panel === 'Follow the Work' && <FollowWork />}
        {panel === 'Patterns & Recommendations' && <PatternsView client={client} />}
      </section>
    </main>
  );
}
