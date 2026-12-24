'use client';

import { useLayoutEffect, useRef, type ReactNode } from 'react';
import { bindViewAsRequest } from '@/lib/view-as-session';

export function ViewAsSession({ marker, children }: { marker: string; children: ReactNode }) {
  const content = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    // Keep requests from this document bound to the identity it rendered.
    // The server rejects them if the cookie was removed, changed or expired.
    const originalFetch = window.fetch;
    window.fetch = (input, init) => originalFetch.call(
      window, input, bindViewAsRequest(window.location.href, marker, input, init),
    );

    let disposed = false;
    async function checkPreview() {
      if (document.hidden) return;
      const response = await window.fetch('/impersonate/stop', { method: 'HEAD', cache: 'no-store' })
        .catch(() => null);
      if (!disposed && response?.status === 409) window.location.replace('/map');
    }

    function preventNativeWrite(event: SubmitEvent) {
      // Exit lives outside this wrapper. Sign-out is safe in either identity.
      const form = event.target;
      if (form instanceof HTMLFormElement && form.action === new URL('/auth/signout', location.href).href) return;
      event.preventDefault();
    }

    const element = content.current!;
    element.addEventListener('submit', preventNativeWrite, true);
    window.addEventListener('pageshow', checkPreview);
    document.addEventListener('visibilitychange', checkPreview);
    const timer = window.setInterval(checkPreview, 5000);
    element.inert = false;
    void checkPreview();

    return () => {
      disposed = true;
      element.inert = true;
      window.fetch = originalFetch;
      element.removeEventListener('submit', preventNativeWrite, true);
      window.removeEventListener('pageshow', checkPreview);
      document.removeEventListener('visibilitychange', checkPreview);
      window.clearInterval(timer);
    };
  }, [marker]);

  return <div ref={content} inert>{children}</div>;
}
