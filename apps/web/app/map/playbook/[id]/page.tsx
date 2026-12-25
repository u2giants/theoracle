import { requireEmployee } from '@/lib/auth-guard';
import { PlaybookView } from '../../_components/playbook-view';

export const dynamic = 'force-dynamic';

// #520 I6: how one role's or person's job works here.
export default async function PlaybookPage({ params }: { params: Promise<{ id: string }> }) {
  await requireEmployee();
  const { id } = await params;
  return <PlaybookView entityId={id} />;
}
