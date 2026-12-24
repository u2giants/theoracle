'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { FileText, RefreshCw, Trash2, UploadCloud } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { cn } from '@/lib/utils';
import { labelWithheld } from '../../_components/withheld';
import { ProactiveFeed } from './proactive-feed';

type VersionLink = {
  source_id: string;
  title: string;
  origin: string;
  decided: boolean;
};

type SourceRole = 'ideal_policy' | 'observed_practice' | 'reference';
type AuthorityTier = 'authoritative' | 'standard';

type SourceRow = {
  id: string;
  kind: string;
  title: string;
  original_filename: string | null;
  bytes: number;
  department_hint: string | null;
  effective_date: string | null;
  source_role?: SourceRole;
  authority_tier?: AuthorityTier;
  read_state: 'queued' | 'reading' | 'extracting' | 'read' | 'partial' | 'failed' | 'skipped';
  read_error: string | null;
  created_at: string | null;
  superseded_by: VersionLink[];
  supersedes: VersionLink[];
};

const SOURCE_ROLE_LABELS: Record<SourceRole, string> = {
  ideal_policy: 'Ideal policy',
  observed_practice: 'Observed practice',
  reference: 'Reference',
};

type LogLine = { text: string; ok: boolean };

const READ_STATE_STYLES: Record<SourceRow['read_state'], string> = {
  queued: 'bg-amber-100 text-amber-900',
  reading: 'bg-sky-100 text-sky-900',
  extracting: 'bg-sky-100 text-sky-900',
  partial: 'bg-orange-100 text-orange-900',
  read: 'bg-emerald-100 text-emerald-900',
  failed: 'bg-red-100 text-red-900',
  skipped: 'bg-gray-100 text-gray-700',
};

function formatBytes(value: number): string {
  if (value >= 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  if (value >= 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${value} B`;
}

export function SourcesClient({ isAdmin }: { isAdmin: boolean }) {
  const [sources, setSources] = useState<SourceRow[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [busy, setBusy] = useState<
    'idle' | 'upload' | 'transcript' | 'delete' | 'version' | 'authority'
  >('idle');
  const [log, setLog] = useState<LogLine[]>([]);
  const [uploadRole, setUploadRole] = useState<SourceRole>('observed_practice');
  const [uploadTier, setUploadTier] = useState<AuthorityTier>('standard');
  const [transcriptTitle, setTranscriptTitle] = useState('');
  const [transcriptText, setTranscriptText] = useState('');
  const [transcriptRole, setTranscriptRole] = useState<SourceRole>('observed_practice');
  const [transcriptTier, setTranscriptTier] = useState<AuthorityTier>('standard');
  const inputRef = useRef<HTMLInputElement>(null);

  const fetchSources = useCallback(async (): Promise<{
    rows: SourceRow[];
    error: string | null;
  }> => {
    try {
      const response = await fetch('/api/brain/sources');
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.error ?? `load failed (${response.status})`);
      }
      const body = labelWithheld(await response.json());
      return { rows: body.sources ?? [], error: null };
    } catch (err) {
      return {
        rows: [],
        error: err instanceof Error ? err.message : 'load failed',
      };
    }
  }, []);

  const refresh = useCallback(async () => {
    const result = await fetchSources();
    setSources(result.rows);
    setLoadError(result.error);
    setLoaded(true);
  }, [fetchSources]);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      const result = await fetchSources();
      if (cancelled) return;
      setSources(result.rows);
      setLoadError(result.error);
      setLoaded(true);
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [fetchSources]);

  function addFiles(list: FileList | null) {
    if (!list || list.length === 0) return;
    setFiles((prev) => [...prev, ...Array.from(list)]);
    setLog([]);
  }

  function appendLog(text: string, ok: boolean) {
    setLog((prev) => [...prev, { text, ok }]);
  }

  async function uploadFiles() {
    if (files.length === 0) return;
    setBusy('upload');
    setLog([]);
    for (const file of files) {
      const form = new FormData();
      form.append('file', file, file.name);
      form.append('source_role', uploadRole);
      form.append('authority_tier', uploadTier);
      try {
        const response = await fetch('/api/brain/sources', {
          method: 'POST',
          body: form,
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
          appendLog(
            `${file.name}: ${body.detail ?? body.error ?? `upload failed (${response.status})`}`,
            false,
          );
          continue;
        }
        appendLog(
          body.duplicate
            ? `${file.name}: duplicate of an existing source`
            : `${file.name}: queued for reading`,
          true,
        );
      } catch {
        appendLog(`${file.name}: upload failed`, false);
      }
    }
    setFiles([]);
    setBusy('idle');
    await refresh();
  }

  async function submitTranscript() {
    if (!transcriptText.trim()) return;
    setBusy('transcript');
    setLog([]);
    try {
      const response = await fetch('/api/brain/sources/transcript', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          text: transcriptText,
          title: transcriptTitle.trim() || undefined,
          source_role: transcriptRole,
          authority_tier: transcriptTier,
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        appendLog(
          body.detail ?? body.error ?? `transcript failed (${response.status})`,
          false,
        );
      } else {
        appendLog(
          body.duplicate
            ? 'Transcript duplicate of an existing source'
            : 'Transcript queued for reading',
          true,
        );
        setTranscriptText('');
        setTranscriptTitle('');
      }
    } catch {
      appendLog('Transcript failed to send', false);
    }
    setBusy('idle');
    await refresh();
  }

  async function removeSource(id: string, title: string) {
    setBusy('delete');
    try {
      const response = await fetch(`/api/brain/sources/${id}`, { method: 'DELETE' });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        appendLog(body.detail ?? body.error ?? `delete failed (${response.status})`, false);
      } else {
        appendLog(`${title}: deleted`, true);
      }
    } catch {
      appendLog(`${title}: delete failed`, false);
    }
    setBusy('idle');
    await refresh();
  }

  async function postAction(path: string, label: string) {
    setBusy('delete');
    try {
      const response = await fetch(path, { method: 'POST' });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        appendLog(body.detail ?? body.error ?? `${label} failed (${response.status})`, false);
      } else {
        appendLog(`${label}: queued`, true);
      }
    } catch {
      appendLog(`${label} failed`, false);
    }
    setBusy('idle');
    await refresh();
  }

  async function confirmSupersession(newerId: string, newerTitle: string, olderId: string) {
    setBusy('version');
    try {
      const response = await fetch(`/api/brain/sources/${newerId}/supersession/confirm`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ supersedes_source_id: olderId }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        appendLog(
          body.detail ?? body.error ?? `version confirm failed (${response.status})`,
          false,
        );
      } else {
        appendLog(`${newerTitle}: confirmed as the newer version`, true);
      }
    } catch {
      appendLog('Version confirm failed', false);
    }
    setBusy('idle');
    await refresh();
  }

  async function updateAuthority(
    id: string,
    title: string,
    patch: { source_role?: SourceRole; authority_tier?: AuthorityTier },
  ) {
    setBusy('authority');
    try {
      const response = await fetch(`/api/brain/sources/${id}/authority`, {
        method: 'PATCH',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(patch),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        appendLog(body.detail ?? body.error ?? `${title}: authority update failed`, false);
      } else {
        appendLog(`${title}: source scoring updated`, true);
      }
    } catch {
      appendLog(`${title}: authority update failed`, false);
    }
    setBusy('idle');
    await refresh();
  }

  return (
    <div className="space-y-6">
      {isAdmin && <ProactiveFeed />}
      <Card>
        <CardHeader>
          <CardTitle>Upload documents and diagrams</CardTitle>
          <CardDescription>
            PDF, DOCX, XLSX, PPTX, Markdown/Text and PNG/JPG/SVG files. Drag
            them in or choose files, then upload.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div
            className={cn(
              'flex min-h-32 cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed p-6 text-sm text-muted-foreground',
              dragOver ? 'border-primary bg-primary/5' : 'border-border',
            )}
            onClick={() => inputRef.current?.click()}
            onDragOver={(event) => {
              event.preventDefault();
              setDragOver(true);
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(event) => {
              event.preventDefault();
              setDragOver(false);
              addFiles(event.dataTransfer.files);
            }}
          >
            <UploadCloud className="h-6 w-6" />
            <span>Drop files here, or click to choose</span>
            <input
              ref={inputRef}
              type="file"
              multiple
              className="hidden"
              onChange={(event) => addFiles(event.target.files)}
            />
          </div>
          {files.length > 0 && (
            <ul className="space-y-1 text-sm">
              {files.map((file, index) => (
                <li key={`${file.name}-${index}`} className="flex items-center gap-2">
                  <FileText className="h-4 w-4 text-muted-foreground" />
                  <span className="flex-1 truncate">{file.name}</span>
                  <span className="text-muted-foreground">{formatBytes(file.size)}</span>
                </li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <label className="flex items-center gap-2">
              <span className="text-muted-foreground">Role</span>
              <select
                className="rounded-md border border-input bg-background px-2 py-1 text-sm"
                value={uploadRole}
                onChange={(event) => setUploadRole(event.target.value as SourceRole)}
              >
                <option value="observed_practice">Observed practice</option>
                <option value="ideal_policy">Ideal policy</option>
                <option value="reference">Reference</option>
              </select>
            </label>
            <label className="flex items-center gap-2">
              <span className="text-muted-foreground">Authority</span>
              <select
                className="rounded-md border border-input bg-background px-2 py-1 text-sm"
                value={uploadTier}
                onChange={(event) => setUploadTier(event.target.value as AuthorityTier)}
              >
                <option value="standard">Standard</option>
                <option value="authoritative">Authoritative</option>
              </select>
            </label>
          </div>
          <Button onClick={uploadFiles} disabled={files.length === 0 || busy !== 'idle'}>
            {busy === 'upload' ? 'Uploading…' : `Upload ${files.length || ''} file(s)`}
          </Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Add a transcript</CardTitle>
          <CardDescription>
            Paste VTT, a Teams or Recall JSON export, or plain
            &quot;Speaker: text&quot; lines.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <Input
            placeholder="Title (optional)"
            value={transcriptTitle}
            onChange={(event) => setTranscriptTitle(event.target.value)}
          />
          <textarea
            className="min-h-40 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
            placeholder={'Ilona: Morning Marco, did the spring program POs go out yet?\nMarco: Not yet…'}
            value={transcriptText}
            onChange={(event) => setTranscriptText(event.target.value)}
          />
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <label className="flex items-center gap-2">
              <span className="text-muted-foreground">Role</span>
              <select
                className="rounded-md border border-input bg-background px-2 py-1 text-sm"
                value={transcriptRole}
                onChange={(event) => setTranscriptRole(event.target.value as SourceRole)}
              >
                <option value="observed_practice">Observed practice</option>
                <option value="ideal_policy">Ideal policy</option>
                <option value="reference">Reference</option>
              </select>
            </label>
            <label className="flex items-center gap-2">
              <span className="text-muted-foreground">Authority</span>
              <select
                className="rounded-md border border-input bg-background px-2 py-1 text-sm"
                value={transcriptTier}
                onChange={(event) => setTranscriptTier(event.target.value as AuthorityTier)}
              >
                <option value="standard">Standard</option>
                <option value="authoritative">Authoritative</option>
              </select>
            </label>
          </div>
          <Button
            onClick={submitTranscript}
            disabled={transcriptText.trim().length === 0 || busy !== 'idle'}
          >
            {busy === 'transcript' ? 'Sending…' : 'Add transcript'}
          </Button>
        </CardContent>
      </Card>

      {log.length > 0 && (
        <Card>
          <CardContent className="space-y-1 pt-6 text-sm">
            {log.map((line, index) => (
              <p key={index} className={line.ok ? 'text-emerald-700' : 'text-red-700'}>
                {line.text}
              </p>
            ))}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader className="flex-row items-center justify-between space-y-0">
          <div>
            <CardTitle>Sources</CardTitle>
            <CardDescription>
              {loaded ? `${sources.length} source(s) in the map queue` : 'Loading…'}
            </CardDescription>
          </div>
          <div className="flex gap-2">
            {isAdmin && (
              <>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy !== 'idle'}
                  onClick={() => postAction('/api/brain/jobs/retry-failed', 'Retry failed jobs')}
                >
                  Retry failed jobs
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy !== 'idle'}
                  onClick={() => {
                    if (window.confirm('Read every source again? This takes a while.')) {
                      void postAction('/api/brain/sources/reread-all', 'Re-read everything');
                    }
                  }}
                >
                  Re-read everything
                </Button>
              </>
            )}
            <Button variant="outline" size="sm" onClick={refresh}>
              <RefreshCw className="h-4 w-4" />
              Refresh
            </Button>
          </div>
        </CardHeader>
        <CardContent>
          {loadError && <p className="text-sm text-red-700">{loadError}</p>}
          {!loadError && loaded && sources.length === 0 && (
            <p className="text-sm text-muted-foreground">No sources yet.</p>
          )}
          {sources.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b text-left text-muted-foreground">
                    <th className="py-2 pr-3 font-medium">Title</th>
                    <th className="py-2 pr-3 font-medium">Kind</th>
                    <th className="py-2 pr-3 font-medium">Authority</th>
                    <th className="py-2 pr-3 font-medium">Read state</th>
                    <th className="py-2 pr-3 font-medium">Department</th>
                    <th className="py-2 pr-3 font-medium">Size</th>
                    <th className="py-2 pr-3 font-medium">Added</th>
                    {isAdmin && <th className="py-2 font-medium" />}
                  </tr>
                </thead>
                <tbody>
                  {sources.map((source) => (
                    <tr key={source.id} className="border-b last:border-0">
                      <td className="py-2 pr-3">
                        <div className="font-medium">{source.title}</div>
                        {source.read_error && (
                          <div className="text-xs text-red-700">{source.read_error}</div>
                        )}
                        {source.superseded_by.map((link) => (
                          <div
                            key={`by-${link.source_id}`}
                            data-testid="source-version"
                            className="flex flex-wrap items-center gap-2 text-xs"
                          >
                            {link.decided ? (
                              <span className="text-amber-800">
                                Superseded by &quot;{link.title}&quot;
                              </span>
                            ) : (
                              <>
                                <span className="text-amber-800">
                                  Newer version proposed: &quot;{link.title}&quot;
                                </span>
                                {isAdmin && (
                                  <Button
                                    data-testid="source-version-confirm"
                                    variant="outline"
                                    size="sm"
                                    disabled={busy !== 'idle'}
                                    onClick={() =>
                                      confirmSupersession(link.source_id, link.title, source.id)
                                    }
                                  >
                                    Confirm
                                  </Button>
                                )}
                              </>
                            )}
                          </div>
                        ))}
                        {source.supersedes.map((link) => (
                          <div
                            key={`over-${link.source_id}`}
                            data-testid="source-supersedes"
                            className="text-xs text-muted-foreground"
                          >
                            {link.decided ? (
                              <span>Supersedes &quot;{link.title}&quot;</span>
                            ) : (
                              <span>
                                Proposed as a newer version of &quot;{link.title}&quot;
                              </span>
                            )}
                          </div>
                        ))}
                      </td>
                      <td className="py-2 pr-3 capitalize">{source.kind}</td>
                      <td className="py-2 pr-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={cn(
                              'rounded-full px-2 py-0.5 text-xs font-medium',
                              source.authority_tier === 'authoritative'
                                ? 'bg-indigo-100 text-indigo-900'
                                : 'bg-muted text-muted-foreground',
                            )}
                          >
                            {source.authority_tier === 'authoritative' ? 'Authoritative' : 'Standard'}
                          </span>
                          <span className="rounded-full bg-secondary px-2 py-0.5 text-xs font-medium text-secondary-foreground">
                            {SOURCE_ROLE_LABELS[source.source_role ?? 'observed_practice']}
                          </span>
                        </div>
                        {isAdmin && (
                          <div className="mt-1 flex flex-wrap items-center gap-1 text-xs">
                            <select
                              aria-label={`Role for ${source.title}`}
                              className="rounded border border-input bg-background px-1.5 py-0.5 text-xs"
                              disabled={busy !== 'idle'}
                              value={source.source_role ?? 'observed_practice'}
                              onChange={(event) =>
                                updateAuthority(source.id, source.title, {
                                  source_role: event.target.value as SourceRole,
                                })
                              }
                            >
                              <option value="observed_practice">Observed practice</option>
                              <option value="ideal_policy">Ideal policy</option>
                              <option value="reference">Reference</option>
                            </select>
                            <select
                              aria-label={`Authority for ${source.title}`}
                              className="rounded border border-input bg-background px-1.5 py-0.5 text-xs"
                              disabled={busy !== 'idle'}
                              value={source.authority_tier ?? 'standard'}
                              onChange={(event) =>
                                updateAuthority(source.id, source.title, {
                                  authority_tier: event.target.value as AuthorityTier,
                                })
                              }
                            >
                              <option value="standard">Standard</option>
                              <option value="authoritative">Authoritative</option>
                            </select>
                          </div>
                        )}
                      </td>
                      <td className="py-2 pr-3">
                        <span
                          className={cn(
                            'rounded-full px-2 py-0.5 text-xs font-medium',
                            READ_STATE_STYLES[source.read_state],
                          )}
                        >
                          {source.read_state}
                        </span>
                      </td>
                      <td className="py-2 pr-3">{source.department_hint ?? '—'}</td>
                      <td className="py-2 pr-3">{formatBytes(source.bytes)}</td>
                      <td className="py-2 pr-3">
                        {source.created_at ? source.created_at.slice(0, 10) : '—'}
                      </td>
                      {isAdmin && (
                        <td className="whitespace-nowrap py-2 text-right">
                          {(source.read_state === 'failed' || source.read_state === 'partial') && (
                            <Button
                              variant="outline"
                              size="sm"
                              disabled={busy !== 'idle'}
                              onClick={() =>
                                postAction(
                                  `/api/brain/sources/${source.id}/reread`,
                                  `${source.title}: retry`,
                                )
                              }
                            >
                              Retry
                            </Button>
                          )}
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={busy !== 'idle'}
                            onClick={() => removeSource(source.id, source.title)}
                          >
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
