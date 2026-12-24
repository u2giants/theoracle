import { requireEmployee } from '@/lib/auth-guard';
import { CoverageView } from '../_components/coverage-view';

export const dynamic = 'force-dynamic';

// #520 F6: coverage by function with its open questions.
export default async function CoveragePage() {
  const me = await requireEmployee();
  return <CoverageView isAdmin={me.isAdmin} />;
}
