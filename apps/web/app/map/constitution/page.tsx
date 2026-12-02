import { requireEmployee } from '@/lib/auth-guard';
import { ConstitutionClient } from '../_components/constitution-client';

export const dynamic = 'force-dynamic';

// #768 Step 6.2: the Living Company Constitution and the business glossary.
// Every signed-in employee may read; only admins edit, promote or deprecate.
export default async function MapConstitutionPage() {
  const me = await requireEmployee();
  return <ConstitutionClient isAdmin={me.isAdmin} />;
}
