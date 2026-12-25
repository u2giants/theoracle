'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { cn } from '@/lib/utils';
import { brainGet, describeLocator, type SourceChunks } from './brain';
import { LoadState } from './bits';
import { FunctionAssign } from './function-assign';

// Where the source's effective date came from (repair D1).
const DATE_ORIGIN_LABELS: Record<string, string> = {
  admin: 'entered by admin',
  meeting_start: 'meeting start',
  interview_answer: 'interview answer',
  document_text: 'document text',
  file_metadata: 'file metadata',
  upload_time: 'upload time',
};

export function SourceViewer({
  sourceId,
  chunkId,
  isAdmin,
}: {
  sourceId: string;
  chunkId: string | null;
  isAdmin: boolean;
}) {
  const [data, setData] = useState<SourceChunks | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    brainGet<SourceChunks>(`sources/${encodeURIComponent(sourceId)}/chunks`)
      .then((body) => {
        if (!cancelled) setData(body);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'load failed');
      });
    return () => {
      cancelled = true;
    };
  }, [sourceId]);

  useEffect(() => {
    if (!data || !chunkId) return;
    const element = document.getElementById(`chunk-${chunkId}`);
    element?.scrollIntoView({ block: 'center' });
  }, [data, chunkId]);

  if (!data) {
    return (
      <main className="mx-auto max-w-4xl p-6">
        <LoadState error={error} loading={!error} />
      </main>
    );
  }
  const { source, chunks } = data;
  const unreadable = source.read_notes?.unreadable_regions ?? [];
  return (
    <main className="mx-auto max-w-4xl space-y-4 p-6">
      <Link href="/map" className="text-sm underline">
        ← Company Map
      </Link>
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold" data-testid="source-title">
          {source.title}
        </h1>
        <p className="text-sm text-muted-foreground" data-testid="source-meta">
          {source.kind}
          {source.original_filename ? ` · ${source.original_filename}` : ''}
          {source.department_hint ? ` · ${source.department_hint}` : ''}
          {source.effective_date ? (
            <span data-testid="source-date">
              {' · effective '}
              <time dateTime={source.effective_date}>{source.effective_date}</time>
              {source.date_origin
                ? ` (${DATE_ORIGIN_LABELS[source.date_origin] ?? source.date_origin})`
                : ''}
            </span>
          ) : (
            ' · effective date unknown'
          )}
          {source.created_at ? ` · added ${source.created_at.slice(0, 10)}` : ''}
          {` · ${chunks.length} passage${chunks.length === 1 ? '' : 's'}`}
        </p>
      </header>
      <FunctionAssign
        kind="sources"
        itemId={source.id}
        initial={data.functions ?? []}
        isAdmin={isAdmin}
      />
      {unreadable.length > 0 ? (
        <section
          className="rounded border border-amber-500 bg-amber-50 p-3"
          data-testid="source-unreadable"
        >
          <h2 className="text-sm font-semibold">Parts that could not be read</h2>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-sm">
            {unreadable.map((region, index) => (
              <li key={index}>
                {describeLocator(region.locator) ? `${describeLocator(region.locator)}: ` : ''}
                {region.note}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {source.raw_withheld && (
        <p className="rounded border p-3 text-sm" data-testid="source-withheld">
          Oracle uses this in its answers, but nobody can read its text or see its name here.
        </p>
      )}
      <ol className="space-y-3">
        {(source.raw_withheld ? [] : chunks).map((chunk) => {
          const active = chunk.id === chunkId;
          return (
            <li
              key={chunk.id}
              id={`chunk-${chunk.id}`}
              data-testid="source-chunk"
              data-chunk-id={chunk.id}
              data-highlighted={active ? 'true' : 'false'}
              aria-current={active ? 'true' : undefined}
              className={cn(
                'scroll-mt-24 rounded border p-3',
                active && 'border-amber-500 bg-amber-50 ring-2 ring-amber-400',
              )}
            >
              <div className="mb-1 text-xs text-muted-foreground">
                #{chunk.ordinal + 1}
                {describeLocator(chunk.locator) ? ` · ${describeLocator(chunk.locator)}` : ''}
              </div>
              <p className="whitespace-pre-wrap text-sm">{chunk.text}</p>
            </li>
          );
        })}
      </ol>
    </main>
  );
}
