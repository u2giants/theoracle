import { requireAdmin } from '@/lib/auth-guard';
import { PopAdminEmbed } from '../_components/pop-admin-embed';

export default async function AdminAiSettingsPage() {
  await requireAdmin({ allowPreview: false });

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">AI Settings</h1>
        <p className="text-sm text-muted-foreground">
          Manage The Oracle model pool, provider keys, AI seats, and company-wide OpenRouter host rules.
        </p>
      </div>
      <PopAdminEmbed
        path="/ai-settings"
        params={{ app: 'oracle' }}
        title="The Oracle AI Settings"
      />
    </div>
  );
}
