import { requireEmployee } from '@/lib/auth-guard';
import { FlowsRealityClient } from '../_components/flows-reality-client';

export const dynamic = 'force-dynamic';

// #768 Step 9.2: observed reality next to the ideal flows. Any signed-in
// employee may read; only qualified, current snapshots show paths.
export default async function MapFlowsPage() {
  await requireEmployee();
  return <FlowsRealityClient />;
}
