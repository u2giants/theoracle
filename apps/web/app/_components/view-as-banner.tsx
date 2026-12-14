// Shown on every page while an admin is viewing Oracle as someone else.
import { getViewContext } from '@/lib/auth-guard';

export async function ViewAsBanner() {
  const ctx = await getViewContext().catch(() => null);
  if (!ctx?.impersonating) return null;
  return (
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
  );
}
