// The one place the browser calls the brain through the /api/brain proxy (#2105).
// Plain file with no React or "@/" imports, so Node's test runner can load it.

export type BrainRequest = {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  /** Sent as JSON. */
  json?: unknown;
  /** Sent as an upload; the browser sets the content type and its boundary. */
  form?: FormData;
  /** Cancels the underlying fetch request when aborted. */
  signal?: AbortSignal;
};

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null;
}

/** The reason a person sees: `detail`, then `error`, then the status number. */
export function errorText(body: unknown, status: number): string {
  const { detail, error } = (body ?? {}) as { detail?: unknown; error?: unknown };
  // A rejected form field arrives as a list of { msg }.
  const fields = Array.isArray(detail)
    ? detail.map((item) => text((item as { msg?: unknown } | null)?.msg)).filter(Boolean).join('; ')
    : detail;
  return text(fields) ?? text(error) ?? `request failed (${status})`;
}

export async function brainRequest<T>(path: string, options: BrainRequest = {}): Promise<T> {
  const { method = 'GET', json, form, signal } = options;
  const init: RequestInit = { method };
  if (method === 'GET') init.cache = 'no-store';
  if (signal) init.signal = signal;
  if (form) {
    init.body = form;
  } else if (json !== undefined) {
    init.headers = { 'content-type': 'application/json' };
    init.body = JSON.stringify(json);
  }
  const response = await fetch(`/api/brain/${path.replace(/^\/+/, '')}`, init);
  if (!response.ok) {
    throw new Error(errorText(await response.json().catch(() => null), response.status));
  }
  return (await response.json()) as T;
}
