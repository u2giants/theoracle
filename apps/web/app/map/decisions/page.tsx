import { requireEmployee } from '@/lib/auth-guard';
import { DecisionsClient } from '../_components/decisions-client';

export const dynamic = 'force-dynamic';

// #768 Step 4.2: decisions, approvals and exceptions with their quotes and
// sources. Any signed-in employee may read; admins can supersede or revert.
export default async function MapDecisionsPage() {
  const me = await requireEmployee();
  return <DecisionsClient isAdmin={me.isAdmin} />;
}
