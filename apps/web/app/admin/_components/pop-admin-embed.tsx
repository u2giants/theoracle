'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, ExternalLink, Loader2, RotateCw } from 'lucide-react';
import { createSupabaseBrowserClient } from '@oracle/auth/client';

const DEFAULT_POP_ADMIN_URL = 'https://admin.designflow.app';
const HANDSHAKE_TIMEOUT_MS = 9000;

interface ResolvedPopAdminConfig {
  portalOrigin: string;
  embedUrl: string;
  standaloneUrl: string;
  configWarning: string | null;
}

function getSafeSupabaseClient() {
  try {
    return createSupabaseBrowserClient();
  } catch {
    return null;
  }
}

function parsePopAdminBaseUrl(rawUrl: string | undefined): {
  baseUrl: URL;
  configWarning: string | null;
} {
  const trimmed = rawUrl?.trim();
  if (!trimmed) {
    return { baseUrl: new URL(DEFAULT_POP_ADMIN_URL), configWarning: null };
  }

  try {
    const parsed = new URL(trimmed);
    if ((parsed.protocol !== 'https:' && parsed.protocol !== 'http:') || parsed.origin === 'null') {
      return {
        baseUrl: new URL(DEFAULT_POP_ADMIN_URL),
        configWarning: `NEXT_PUBLIC_POP_ADMIN_URL must use an http or https URL; falling back to ${DEFAULT_POP_ADMIN_URL}.`,
      };
    }
    return { baseUrl: parsed, configWarning: null };
  } catch {
    return {
      baseUrl: new URL(DEFAULT_POP_ADMIN_URL),
      configWarning: `Invalid NEXT_PUBLIC_POP_ADMIN_URL configuration; falling back to ${DEFAULT_POP_ADMIN_URL}.`,
    };
  }
}

function buildPortalUrl(
  baseUrl: URL,
  path: string,
  params: Record<string, string>,
  embed: boolean,
): string {
  const basePath = baseUrl.pathname.replace(/\/+$/, '');
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  const target = new URL(baseUrl.origin);
  target.pathname = `${basePath}${cleanPath}`;
  for (const [k, v] of Object.entries(params)) {
    if (v) {
      target.searchParams.set(k, v);
    }
  }
  if (embed) {
    target.searchParams.set('embed', '1');
  }
  return target.toString();
}

export function resolvePopAdminConfig(
  rawBaseUrl: string | undefined,
  path: string,
  params: Record<string, string> = {},
): ResolvedPopAdminConfig {
  const { baseUrl, configWarning } = parsePopAdminBaseUrl(rawBaseUrl);
  return {
    portalOrigin: baseUrl.origin,
    standaloneUrl: buildPortalUrl(baseUrl, path, params, false),
    embedUrl: buildPortalUrl(baseUrl, path, params, true),
    configWarning,
  };
}

function PopAdminEmbedFrame({
  portalOrigin,
  embedUrl,
  standaloneUrl,
  title,
  minHeight,
  onRetry,
}: {
  portalOrigin: string;
  embedUrl: string;
  standaloneUrl: string;
  title: string;
  minHeight: number;
  onRetry: () => void;
}) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(minHeight);
  const [ready, setReady] = useState(false);
  const [timedOut, setTimedOut] = useState(false);

  const supabase = useMemo(() => getSafeSupabaseClient(), []);

  const sendToken = useCallback(async () => {
    const targetWindow = iframeRef.current?.contentWindow;
    if (!targetWindow || !supabase?.auth?.getSession) return;
    try {
      const { data } = await supabase.auth.getSession();
      const token = data.session?.access_token;
      if (token) {
        targetWindow.postMessage({ type: 'pop-admin:auth', provider: 'oracle', accessToken: token }, portalOrigin);
      }
    } catch {
      // Ignore session lookup errors; iframe provides standalone SSO fallback.
    }
  }, [portalOrigin, supabase]);

  useEffect(() => {
    let active = true;
    const timeoutId = window.setTimeout(() => {
      if (active) {
        setTimedOut(true);
      }
    }, HANDSHAKE_TIMEOUT_MS);

    const markReady = () => {
      window.clearTimeout(timeoutId);
      setReady(true);
      setTimedOut(false);
    };

    const onMessage = (event: MessageEvent) => {
      if (event.origin !== portalOrigin || event.source !== iframeRef.current?.contentWindow) return;
      const msg = event.data as { type?: unknown; height?: unknown } | null;
      if (!msg || typeof msg !== 'object') return;
      if (msg.type === 'pop-admin:ready' || msg.type === 'pop-admin:auth-request') {
        markReady();
        void sendToken();
      } else if (msg.type === 'pop-admin:resize') {
        markReady();
        if (typeof msg.height === 'number' && Number.isFinite(msg.height)) {
          const next = Math.max(minHeight, Math.min(Math.ceil(msg.height) + 24, 4200));
          setHeight(next);
        }
      }
    };

    window.addEventListener('message', onMessage);
    const subscription =
      supabase && typeof supabase.auth?.onAuthStateChange === 'function'
        ? supabase.auth.onAuthStateChange((_event, nextSession) => {
            const targetWindow = iframeRef.current?.contentWindow;
            if (active && targetWindow && nextSession?.access_token) {
              targetWindow.postMessage(
                { type: 'pop-admin:auth', provider: 'oracle', accessToken: nextSession.access_token },
                portalOrigin,
              );
            }
          }).data.subscription
        : null;

    return () => {
      active = false;
      window.clearTimeout(timeoutId);
      window.removeEventListener('message', onMessage);
      subscription?.unsubscribe();
    };
  }, [minHeight, portalOrigin, sendToken, supabase]);

  return (
    <div
      className="relative w-full overflow-hidden rounded-lg border bg-white"
      style={{ minHeight: `${minHeight}px` }}
    >
      <iframe
        ref={iframeRef}
        src={embedUrl}
        title={title}
        onLoad={() => {
          void sendToken();
        }}
        className="block w-full bg-white"
        style={{ height: `${height}px`, minHeight: `${minHeight}px` }}
        allow="clipboard-write"
      />
      {!ready && (
        <div
          role={timedOut ? 'alert' : 'status'}
          className="absolute inset-0 flex flex-col items-center justify-center gap-4 bg-background/95 p-6 text-center"
        >
          {timedOut ? (
            <>
              <div className="flex h-11 w-11 items-center justify-center rounded-full bg-amber-100 text-amber-700">
                <AlertTriangle className="h-5 w-5" aria-hidden="true" />
              </div>
              <div className="max-w-md space-y-1.5">
                <h2 className="text-base font-semibold text-foreground">
                  Embedded POP Admin panel could not be verified
                </h2>
                <p className="text-sm text-muted-foreground">
                  {title} did not confirm readiness within {Math.round(HANDSHAKE_TIMEOUT_MS / 1000)} seconds.
                  Browser privacy settings or framing restrictions may be blocking the inline view.
                </p>
              </div>
              <div className="flex flex-wrap items-center justify-center gap-3">
                <a
                  href={standaloneUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground shadow-sm transition hover:bg-primary/90"
                >
                  <span>Open in POP Admin Portal</span>
                  <ExternalLink className="h-4 w-4" aria-hidden="true" />
                </a>
                <button
                  type="button"
                  onClick={onRetry}
                  className="inline-flex items-center gap-1.5 rounded-md border px-3 py-2 text-sm font-medium text-foreground transition hover:bg-muted"
                >
                  <RotateCw className="h-4 w-4" aria-hidden="true" />
                  <span>Retry embed</span>
                </button>
              </div>
            </>
          ) : (
            <>
              <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-hidden="true" />
              <div className="space-y-1">
                <p className="text-sm font-medium text-foreground">Loading {title}…</p>
                <p className="text-xs text-muted-foreground">
                  Connecting to POP Admin Portal.
                </p>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function PopAdminEmbed({
  path,
  params = {},
  title,
  minHeight = 760,
}: {
  path: string;
  params?: Record<string, string>;
  title: string;
  minHeight?: number;
}) {
  const [retryCount, setRetryCount] = useState(0);

  const { portalOrigin, embedUrl, standaloneUrl, configWarning } = useMemo(
    () => resolvePopAdminConfig(process.env.NEXT_PUBLIC_POP_ADMIN_URL, path, params),
    [params, path],
  );

  return (
    <div className="space-y-3">
      {configWarning && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" aria-hidden="true" />
          <span>{configWarning}</span>
        </div>
      )}
      <div className="flex justify-end">
        <a
          href={standaloneUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium text-muted-foreground transition hover:bg-muted hover:text-foreground"
        >
          <span>Open in POP Admin Portal</span>
          <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
        </a>
      </div>
      <PopAdminEmbedFrame
        key={`${embedUrl}:${retryCount}`}
        portalOrigin={portalOrigin}
        embedUrl={embedUrl}
        standaloneUrl={standaloneUrl}
        title={title}
        minHeight={minHeight}
        onRetry={() => setRetryCount((count) => count + 1)}
      />
    </div>
  );
}
