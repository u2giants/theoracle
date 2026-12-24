import { requireEmployee } from '@/lib/auth-guard';
import { ProcessFlow } from '../../_components/process-flows';

export const dynamic = 'force-dynamic';

// #520 E5: one process, its steps in order, one lane per performer.
export default async function ProcessFlowPage({ params }: { params: Promise<{ id: string }> }) {
  await requireEmployee();
  const { id } = await params;
  return <ProcessFlow flowId={id} />;
}
