// Root page — landing / sign-in entry.
// For an authenticated approved employee, redirect to the page they asked for, else /map.
// For an authenticated unapproved user, send to /denied.
// For everyone else, render the login form.

import { redirect } from 'next/navigation';
import { authProvider } from '@oracle/auth/server';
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
  const returnPath = signInReturnPath((await searchParams).next);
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
    // Signing in from another tab leaves this one holding the link's destination.
    redirect(me && !me.disabledAt ? (returnPath ?? '/map') : '/denied');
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
          <LoginForm returnPath={returnPath} provider={authProvider()} />
        </CardContent>
      </Card>
    </main>
  );
}
