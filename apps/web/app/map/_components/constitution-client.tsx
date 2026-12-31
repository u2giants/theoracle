'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { Button } from '@/components/ui/button';
import { LoadState } from './bits';
import { brainGet, brainPost, brainPut } from './brain';

type Constitution = {
  version: number;
  body_md: string;
  token_count: number;
  updated_at: string | null;
  auto_drafted: boolean;
};

type Term = {
  id: string;
  term: string;
  definition: string;
  aliases: string[];
  owning_function_name: string | null;
  linked_metric_key: string | null;
  status: 'proposed' | 'canonical' | 'deprecated';
  version: number;
  sources: { id: string; title: string }[];
  avoid?: string;
  from_page?: boolean;
};

const STATUS_STYLES: Record<Term['status'], string> = {
  proposed: 'bg-amber-100 text-amber-900',
  canonical: 'bg-green-100 text-green-900',
  deprecated: 'bg-gray-200 text-gray-700',
};

function TermRow({
  term,
  isAdmin,
  onChange,
}: {
  term: Term;
  isAdmin: boolean;
  onChange: (id: string, patch: Partial<Term>) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [definition, setDefinition] = useState(term.definition);
  return (
    <li className="space-y-1 rounded border p-3" data-testid="glossary-term" data-status={term.status}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{term.term}</span>
        <span className={`rounded px-1.5 py-0.5 text-xs ${STATUS_STYLES[term.status]}`}>
          {term.status}
        </span>
        {term.aliases.length > 0 && (
          <span className="text-xs text-muted-foreground">also: {term.aliases.join(', ')}</span>
        )}
        {term.owning_function_name && (
          <span className="text-xs text-muted-foreground">owner: {term.owning_function_name}</span>
        )}
      </div>
      {editing ? (
        <textarea
          value={definition}
          onChange={(event) => setDefinition(event.target.value)}
          rows={2}
          className="w-full rounded border p-2 text-sm"
          aria-label={`Definition of ${term.term}`}
        />
      ) : (
        <p className="text-sm">{term.definition}</p>
      )}
      {term.avoid && (
        <p className="text-xs text-muted-foreground">Do not use: {term.avoid}</p>
      )}
      {term.sources.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Seen in:{' '}
          {term.sources.map((source, index) => (
            <span key={source.id}>
              {index > 0 && ', '}
              <Link href={`/map/source/${source.id}`} className="underline">
                {source.title}
              </Link>
            </span>
          ))}
        </p>
      )}
      {/* POP's glossary page owns these terms; a change here would be undone. */}
      {isAdmin && !term.from_page && (
        <div className="flex flex-wrap gap-2">
          {editing ? (
            <Button
              size="sm"
              onClick={async () => {
                await onChange(term.id, { definition });
                setEditing(false);
              }}
            >
              Save definition
            </Button>
          ) : (
            <Button size="sm" variant="outline" onClick={() => setEditing(true)}>
              Edit
            </Button>
          )}
          {term.status !== 'canonical' && (
            <Button size="sm" onClick={() => onChange(term.id, { status: 'canonical' })}>
              Approve
            </Button>
          )}
          {term.status !== 'deprecated' && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => onChange(term.id, { status: 'deprecated' })}
            >
              Retire
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

export function ConstitutionClient({ isAdmin }: { isAdmin: boolean }) {
  const [constitution, setConstitution] = useState<Constitution | null>(null);
  const [maxTokens, setMaxTokens] = useState(1000);
  const [draft, setDraft] = useState('');
  const [tokens, setTokens] = useState<number | null>(null);
  const [terms, setTerms] = useState<Term[] | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [con, glossary] = await Promise.all([
        brainGet<{ constitution: Constitution | null; max_tokens: number }>('constitution'),
        brainGet<{ terms: Term[] }>('glossary'),
      ]);
      setConstitution(con.constitution);
      setMaxTokens(con.max_tokens);
      setDraft(con.constitution?.body_md ?? '');
      setTokens(con.constitution?.token_count ?? 0);
      setTerms(glossary.terms);
      setLoaded(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'load failed');
    }
  }, []);

  useEffect(() => {
    const handle = setTimeout(() => void load(), 0);
    return () => clearTimeout(handle);
  }, [load]);

  useEffect(() => {
    if (!isAdmin) return;
    const handle = setTimeout(() => {
      brainPost<{ token_count: number }>('constitution/count', { body_md: draft })
        .then((body) => setTokens(body.token_count))
        .catch(() => undefined);
    }, 400);
    return () => clearTimeout(handle);
  }, [draft, isAdmin]);

  async function save() {
    setNotice(null);
    try {
      const { constitution: saved } = await brainPut<{ constitution: Constitution }>(
        'constitution',
        { body_md: draft },
      );
      setConstitution(saved);
      setDraft((current) => (current === draft ? saved.body_md : current));
      setNotice('Saved as a new version.');
    } catch (err) {
      setNotice(err instanceof Error ? err.message : 'save failed');
    }
  }

  async function changeTerm(id: string, patch: Partial<Term>) {
    setNotice(null);
    try {
      await brainPut(`glossary/${id}`, patch);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : 'update failed');
      return;
    }
    try {
      const glossary = await brainGet<{ terms: Term[] }>('glossary');
      setTerms(glossary.terms);
    } catch {
      setNotice('The term was updated, but the glossary could not be refreshed.');
    }
  }

  if (!loaded) return <LoadState error={error} loading={!error} />;

  const over = tokens !== null && tokens > maxTokens;
  const proposed = (terms ?? []).filter((term) => term.status === 'proposed');
  const others = (terms ?? []).filter((term) => term.status !== 'proposed');

  return (
    <main className="mx-auto max-w-3xl space-y-6 p-6" data-testid="constitution-page">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <h1 className="text-2xl font-semibold">Company constitution &amp; glossary</h1>
      <p className="text-sm text-muted-foreground">
        A short description of the company and its words. The Oracle reads it for context only;
        answers still cite real sources.
      </p>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">
          Constitution {constitution ? `v${constitution.version}` : ''}
        </h2>
        {constitution?.auto_drafted && (
          <p
            className="rounded bg-amber-100 px-2 py-1 text-sm text-amber-900"
            data-testid="auto-drafted"
          >
            Auto-drafted — review. Written by the Oracle from the company report; an admin should
            check and save it.
          </p>
        )}
        {!constitution && (
          <p className="text-sm text-muted-foreground">
            Not drafted yet. It appears once the company map has a company-wide report.
          </p>
        )}
        {isAdmin ? (
          <>
            <textarea
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              rows={12}
              className="w-full rounded border p-2 font-mono text-sm"
              aria-label="Constitution text"
            />
            <div className="flex items-center gap-3">
              <span
                className={over ? 'text-sm text-red-700' : 'text-sm text-muted-foreground'}
                data-testid="token-counter"
              >
                {tokens ?? '…'} / {maxTokens} tokens
              </span>
              <Button onClick={save} disabled={over || !draft.trim()}>
                Save new version
              </Button>
            </div>
          </>
        ) : (
          constitution && (
            <pre className="whitespace-pre-wrap rounded border bg-muted p-3 text-sm">
              {constitution.body_md}
            </pre>
          )
        )}
        <div role="status">{notice && <p className="text-sm">{notice}</p>}</div>
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Suggested terms ({proposed.length})</h2>
        {proposed.length === 0 ? (
          <p className="text-sm text-muted-foreground">No suggestions waiting.</p>
        ) : (
          <ul className="space-y-2">
            {proposed.map((term) => (
              <TermRow key={term.id} term={term} isAdmin={isAdmin} onChange={changeTerm} />
            ))}
          </ul>
        )}
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold">Glossary ({others.length})</h2>
        {others.length === 0 ? (
          <p className="text-sm text-muted-foreground">No approved terms yet.</p>
        ) : (
          <ul className="space-y-2">
            {others.map((term) => (
              <TermRow key={term.id} term={term} isAdmin={isAdmin} onChange={changeTerm} />
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}
