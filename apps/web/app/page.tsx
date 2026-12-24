// Root page — landing / sign-in entry.
// For an authenticated approved employee, redirect to /map.
// For an authenticated unapproved user, send to /denied.
// For everyone else, render the login form.

import { redirect } from 'next/navigation';
import { getServerSupabase } from '@/lib/supabase/server';
import { getEmployeeForAuthUser } from '@/lib/auth-guard';
import { signInReturnPath } from '@/lib/sign-in-return';
import { LoginForm } from './_components/login-form';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';

export const dynamic = 'force-dynamic';

export default async function HomePage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string | string[] }>;
}) {
  let userId: string | null = null;
  try {
    const supabase = await getServerSupabase();
    const { data } = await supabase.auth.getUser();
    userId = data.user?.id ?? null;
  } catch {
    // Supabase env missing — see DECISIONS.md D0.4. Fall through to login screen.
  }

  if (userId) {
    const me = await getEmployeeForAuthUser(userId);
    const target: '/map' | '/denied' = me && !me.disabledAt ? '/map' : '/denied';
    redirect(target);
  }

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>The Oracle</CardTitle>
          <CardDescription>
            Operations intelligence for POP Creations / Spruce Line. Sign in with your
            company email to continue.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <LoginForm returnPath={signInReturnPath((await searchParams).next)} />
        </CardContent>
      </Card>
    </main>
  );
}
