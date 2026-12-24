// Shown on every page while an admin is viewing Oracle as someone else.
import { getViewContext } from '@/lib/auth-guard';
import { ViewAsSession } from './view-as-session';
import type { ReactNode } from 'react';

export async function ViewAsBanner({ children }: { children: ReactNode }) {
  const ctx = await getViewContext().catch(() => null);
  if (!ctx?.previewMarker) return children;
  return (
    <>
      <div
        role="alert"
        data-testid="view-as-banner"
        className="sticky top-0 z-50 flex items-center justify-center gap-4 bg-amber-500 px-4 py-2 text-sm font-medium text-black"
      >
        <span>
          Viewing as {ctx.effective.name} ({ctx.effective.role}, {ctx.effective.isAdmin ? 'admin' : 'employee'}) ·
          read-only · you are {ctx.real.name}
        </span>
        <form action="/impersonate/stop" method="post">
          <button type="submit" className="rounded bg-black px-3 py-1 text-white">
            Exit View as
          </button>
        </form>
      </div>
      <ViewAsSession marker={ctx.previewMarker}>{children}</ViewAsSession>
    </>
  );
}
