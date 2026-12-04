'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, ExternalLink, Loader2, RotateCw } from 'lucide-react';
import { createSupabaseBrowserClient } from '@oracle/auth/client';
import { resolvePopAdminConfig } from './pop-admin-config';

const HANDSHAKE_TIMEOUT_MS = 9000;

function getSafeSupabaseClient() {
  try {
    return createSupabaseBrowserClient();
  } catch {
    return null;
  }
}

function PopAdminEmbedFrame({
  portalOrigin,
  canSendToken,
  embedUrl,
  standaloneUrl,
  title,
  minHeight,
  onRetry,
}: {
  portalOrigin: string;
  canSendToken: boolean;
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

  const supabase = useMemo(
    () => (canSendToken ? getSafeSupabaseClient() : null),
    [canSendToken],
  );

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
    // Start navigation after listening, even when the server-rendered frame hydrates late.
    const iframe = iframeRef.current;
    if (iframe && iframe.getAttribute('src') !== embedUrl) iframe.src = embedUrl;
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
  }, [embedUrl, minHeight, portalOrigin, sendToken, supabase]);

  return (
    <div
      className="relative w-full overflow-hidden rounded-lg border bg-white"
      style={{ minHeight: `${minHeight}px` }}
    >
      {!ready && timedOut && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-center gap-4 border-b bg-background p-4 text-center"
        >
          <div className="flex h-11 w-11 items-center justify-center rounded-full bg-amber-100 text-amber-700">
            <AlertTriangle className="h-5 w-5" aria-hidden="true" />
          </div>
          <div className="max-w-md space-y-1.5">
            <h2 className="text-base font-semibold text-foreground">
              POP Admin is taking longer than expected
            </h2>
            <p className="text-sm text-muted-foreground">
              {title} did not confirm readiness within {Math.round(HANDSHAKE_TIMEOUT_MS / 1000)} seconds.
              You can use the panel below if it has loaded.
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
        </div>
      )}
      <iframe
        ref={iframeRef}
        title={title}
        onLoad={() => {
          void sendToken();
        }}
        className="block w-full bg-white"
        style={{ height: `${height}px`, minHeight: `${minHeight}px` }}
        allow="clipboard-write"
      />
      {!ready && !timedOut && (
        <div
          role="status"
          className="absolute inset-0 flex flex-col items-center justify-center gap-4 bg-background/95 p-6 text-center"
        >
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-hidden="true" />
          <div className="space-y-1">
            <p className="text-sm font-medium text-foreground">Loading {title}…</p>
            <p className="text-xs text-muted-foreground">
              Connecting to POP Admin Portal.
            </p>
          </div>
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

  const { portalOrigin, canSendToken, embedUrl, standaloneUrl, configWarning } = useMemo(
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
        canSendToken={canSendToken}
        embedUrl={embedUrl}
        standaloneUrl={standaloneUrl}
        title={title}
        minHeight={minHeight}
        onRetry={() => setRetryCount((count) => count + 1)}
      />
    </div>
  );
}
