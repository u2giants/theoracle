import { requireEmployee } from '@/lib/auth-guard';
import { AskClient } from '../_components/ask-client';

export const dynamic = 'force-dynamic';

export default async function AskPage() {
  const me = await requireEmployee();
  return <AskClient isAdmin={me.isAdmin} />;
}
