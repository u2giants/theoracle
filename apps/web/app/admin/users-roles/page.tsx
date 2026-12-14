import { requireAdmin } from '@/lib/auth-guard';
import { PopAdminEmbed } from '../_components/pop-admin-embed';

export default async function AdminUsersRolesPage() {
  await requireAdmin({ allowPreview: false });

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Users &amp; Roles</h1>
        <p className="text-sm text-muted-foreground">
          Manage centralized staff roles and application access across POP Creations systems.
        </p>
      </div>
      <PopAdminEmbed
        path="/users"
        params={{ app: 'oracle' }}
        title="POP Users & Roles"
      />
    </div>
  );
}
