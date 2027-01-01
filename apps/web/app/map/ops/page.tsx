import { requireEmployee } from '@/lib/auth-guard';
import { Operations } from '../_components/ask-client';

export const dynamic = 'force-dynamic';

export default async function OperationsPage() {
  await requireEmployee();
  return <Operations />;
}

