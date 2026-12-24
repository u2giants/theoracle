import { requireEmployee } from '@/lib/auth-guard';
import { InsightsView } from '../_components/insights-view';

export const dynamic = 'force-dynamic';

// #520 I1/I2: computed bottlenecks and single points of failure.
export default async function InsightsPage() {
  await requireEmployee();
  return <InsightsView />;
}
