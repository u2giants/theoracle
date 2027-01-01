import { authProvider } from '@oracle/auth/server';
import { listEntraViewAsEmployees } from '@/lib/entra-brain-client';
import { asc, isNull, sql } from 'drizzle-orm';
import { getPooledDb } from '@oracle/db/client';
import { employees, employeeIdentities } from '@oracle/db/schema';
import { Button } from '@/components/ui/button';
import { requireAdmin } from '@/lib/auth-guard';

export const dynamic = 'force-dynamic';

export default async function ViewAsPage({
  searchParams,
}: {
  searchParams: Promise<{ error?: string }>;
}) {
  const me = await requireAdmin();
  const { error } = await searchParams;
  // One query on the transaction pooler (same pool as the login lookup);
  // the session pool is often full with brain jobs.
  const people = authProvider() === 'entra' ? await listEntraViewAsEmployees() : await getPooledDb()
    .select({
      id: employees.id,
      name: employees.name,
      role: employees.role,
      isAdmin: employees.isAdmin,
      // Drizzle strips column qualifiers in single-table selections.
      hasLogin: sql<boolean>`exists (select 1 from ${employeeIdentities} where ${employeeIdentities.employeeId} = "employees"."id")`,
    })
    .from(employees)
    .where(isNull(employees.disabledAt))
    .orderBy(asc(employees.name));

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">View as</h1>
        <p className="text-sm text-muted-foreground">
          See Oracle exactly as one employee sees it, with their own access. Read-only; every
          use is logged. Ends after one hour or when you press Exit.
        </p>
      </div>
      {error && <p className="rounded border border-red-300 bg-red-50 p-3 text-sm text-red-800">{error}</p>}
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-left text-muted-foreground">
            <th className="py-2">Name</th>
            <th>Role</th>
            <th>Access</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {people
            .filter((p) => p.id !== me.id)
            .map((p) => (
              <tr key={p.id} className="border-b">
                <td className="py-2">{p.name}</td>
                <td>{p.role}</td>
                <td>{p.isAdmin ? 'Admin' : 'Employee'}</td>
                <td className="text-right">
                  {p.hasLogin ? (
                    <form action="/impersonate/start" method="post">
                      <input type="hidden" name="employeeId" value={p.id} />
                      <Button type="submit" size="sm" variant="outline">
                        View as
                      </Button>
                    </form>
                  ) : (
                    <span className="text-xs text-muted-foreground">never signed in</span>
                  )}
                </td>
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  );
}
