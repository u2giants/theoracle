import { requireEmployee } from '@/lib/auth-guard';
import { MetricsView } from '../_components/metrics-view';

export const dynamic = 'force-dynamic';

// #520 J1: operational numbers with their definitions.
export default async function MetricsPage() {
  const me = await requireEmployee();
  return <MetricsView isAdmin={me.isAdmin} />;
}
