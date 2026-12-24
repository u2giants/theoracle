import { requireEmployee } from '@/lib/auth-guard';
import { JobList } from '../_components/playbook-view';

export const dynamic = 'force-dynamic';

export default async function JobsPage() {
  await requireEmployee();
  return <JobList />;
}
