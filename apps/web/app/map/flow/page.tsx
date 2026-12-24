import { requireEmployee } from '@/lib/auth-guard';
import { CompanyFlows } from '../_components/process-flows';

export const dynamic = 'force-dynamic';

// #520 E5: how the company runs, stage by stage, with unknown links shown.
export default async function CompanyFlowsPage() {
  await requireEmployee();
  return <CompanyFlows />;
}
