'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import { createSupabaseBrowserClient } from '@oracle/auth/client';

const DEFAULT_POP_ADMIN_URL = 'https://admin.designflow.app';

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
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(minHeight);

  const portalBase = useMemo(() => {
    const raw = process.env.NEXT_PUBLIC_POP_ADMIN_URL?.trim() || DEFAULT_POP_ADMIN_URL;
    return raw.replace(/\/+$/, '');
  }, []);

  const portalOrigin = useMemo(() => new URL(portalBase).origin, [portalBase]);

  const { embedUrl, standaloneUrl } = useMemo(() => {
    const cleanPath = path.startsWith('/') ? path : `/${path}`;
    const standalone = new URL(`${portalBase}${cleanPath}`);
    const embed = new URL(`${portalBase}${cleanPath}`);
    for (const [k, v] of Object.entries(params)) {
      if (v) {
        standalone.searchParams.set(k, v);
        embed.searchParams.set(k, v);
      }
    }
    embed.searchParams.set('embed', '1');
    return { embedUrl: embed.toString(), standaloneUrl: standalone.toString() };
  }, [params, path, portalBase]);

  useEffect(() => {
    let active = true;
    let client: ReturnType<typeof createSupabaseBrowserClient> | null = null;
    try {
      client = createSupabaseBrowserClient();
    } catch {
      client = null;
    }

    const sendToken = async () => {
      const targetWindow = iframeRef.current?.contentWindow;
      if (!targetWindow || !client) return;
      try {
        const { data } = await client.auth.getSession();
        const token = data.session?.access_token;
        if (active && token) {
          targetWindow.postMessage({ type: 'pop-admin:auth', accessToken: token }, portalOrigin);
        }
      } catch {
        // Ignore session lookup errors; iframe provides standalone SSO fallback.
      }
    };

    const onMessage = (event: MessageEvent) => {
      if (event.origin !== portalOrigin || event.source !== iframeRef.current?.contentWindow) return;
      const msg = event.data as { type?: unknown; height?: unknown } | null;
      if (!msg || typeof msg !== 'object') return;
      if (msg.type === 'pop-admin:ready' || msg.type === 'pop-admin:auth-request') {
        void sendToken();
      } else if (msg.type === 'pop-admin:resize' && typeof msg.height === 'number' && Number.isFinite(msg.height)) {
        const next = Math.max(minHeight, Math.min(Math.ceil(msg.height) + 24, 4200));
        setHeight(next);
      }
    };

    window.addEventListener('message', onMessage);
    const subscription = client
      ? client.auth.onAuthStateChange((_event, nextSession) => {
          const targetWindow = iframeRef.current?.contentWindow;
          if (active && targetWindow && nextSession?.access_token) {
            targetWindow.postMessage({ type: 'pop-admin:auth', accessToken: nextSession.access_token }, portalOrigin);
          }
        }).data.subscription
      : null;

    return () => {
      active = false;
      window.removeEventListener('message', onMessage);
      subscription?.unsubscribe();
    };
  }, [minHeight, portalOrigin]);

  return (
    <div className="space-y-3">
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
      <iframe
        ref={iframeRef}
        src={embedUrl}
        title={title}
        className="w-full rounded-lg border bg-white"
        style={{ height: `${height}px`, minHeight: `${minHeight}px` }}
        allow="clipboard-write"
      />
    </div>
  );
}
