// POST /api/teams/bot/proactive  (plan step 12)
//
// Sends { employee_id, text } into the employee's Teams chat using the
// stored conversation reference. When none is stored (Teams never delivered
// a conversation update and the employee never opened the chat — 11
// install-wave employees were stuck this way), the bot opens the 1:1 chat
// itself, stores the reference with the brain, and sends. 404 not_reachable
// when no Teams chat can be opened at all.
//
// Gating (#591): the shared token alone is no longer enough. The brain's
// conversation lookup behind this route accepts either an admin user
// context (x-brain-token + x-user-id of an is_admin employee — the
// sanctioned nudge/invite pattern) or a token-only service call while the
// interview feature is enabled — the shape the interview tick sends under.
// Anything else gets the brain's 401/403 passed straight back.

import { NextResponse, type NextRequest } from 'next/server';
import {
  ActivityTypes,
  TurnContext,
  type ConversationParameters,
  type ConversationReference,
} from 'botbuilder';
import { brainService, isBrainToken } from '@/lib/brain-service';
import { getTeamsBotAdapter, teamsBotAppId } from '@/lib/teams-bot-adapter';
import { listTenantUsers } from '@/lib/microsoft-graph';
import { serviceUrlForNewChat, trustedRef } from '@/lib/teams-service-url';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

type Body = { employee_id?: unknown; text?: unknown; typing?: unknown };

type EmployeeLookup = {
  conversation_ref?: Partial<ConversationReference> | null;
  name?: string | null;
  emails?: string[];
  service_url?: string | null;
  detail?: string;
};

const TEAMS_CHANNEL_ID = 'msteams';
const BOT_CONNECTOR_AUDIENCE = 'https://api.botframework.com';
const DEFAULT_TEAMS_SERVICE_URL = 'https://smba.trafficmanager.net/amer/';

function botTenantId(): string {
  const tenant = process.env.MICROSOFT_BOT_TENANT_ID ?? process.env.AZURE_TENANT_ID;
  if (!tenant) throw new Error('MICROSOFT_BOT_TENANT_ID / AZURE_TENANT_ID is not configured');
  return tenant;
}

// Teams refuses some accounts with 4xx (no Teams license, shared mailbox,
// disabled) — those are unreachable, everything else is retried later.
function isClientError(err: unknown): boolean {
  const record = err as { statusCode?: unknown; code?: unknown } | null;
  for (const value of [record?.statusCode, record?.code]) {
    if (typeof value === 'number' && value >= 400 && value < 500) return true;
    if (typeof value === 'string' && /^4\d\d$/.test(value)) return true;
  }
  return false;
}

// F4 chat safety: only a personal (1:1) chat is ever used to send interview
// questions. A stored group/meeting reference (from before the F4 gate) must
// never be the write-back target — it is ignored and a 1:1 chat is opened.
function isPersonalRef(ref: Partial<ConversationReference> | null): boolean {
  const kind = ref?.conversation?.conversationType;
  return !kind || kind === 'personal';
}

async function resolveTeamsUser(emails: string[]): Promise<{ id: string; name?: string } | null> {
  const wanted = new Set(emails.map((e) => e.trim().toLowerCase()).filter(Boolean));
  if (wanted.size === 0) return null;
  for (const user of await listTenantUsers()) {
    if (wanted.has(user.email.toLowerCase())) return { id: user.id, name: user.displayName };
  }
  return null;
}

// Open the 1:1 chat the employee never opened themselves and hand the
// reference to the brain so later sends reuse the same chat.
async function openConversation(
  employeeId: string,
  lookup: EmployeeLookup,
  authUserId: string | null,
): Promise<Partial<ConversationReference>> {
  const user = await resolveTeamsUser(lookup.emails ?? []);
  if (!user) {
    throw Object.assign(new Error('no tenant user matches this employee'), { unreachable: true });
  }
  const appId = teamsBotAppId();
  const tenantId = botTenantId();
  const serviceUrl = serviceUrlForNewChat(
    lookup.service_url,
    process.env.TEAMS_SERVICE_URL ?? DEFAULT_TEAMS_SERVICE_URL,
  );
  const displayName = user.name ?? lookup.name ?? 'employee';
  const holder: { ref: Partial<ConversationReference> | null } = { ref: null };
  const parameters: ConversationParameters = {
    isGroup: false,
    bot: { id: appId, name: 'theoracle' },
    members: [{ id: user.id, name: displayName }],
    tenantId,
    channelData: { tenant: { id: tenantId } },
  };
  await getTeamsBotAdapter().createConversationAsync(
    appId,
    TEAMS_CHANNEL_ID,
    serviceUrl,
    BOT_CONNECTOR_AUDIENCE,
    parameters,
    async (context) => {
      const ref = TurnContext.getConversationReference(context.activity);
      ref.user = { id: user.id, name: displayName };
      holder.ref = ref;
    },
  );
  if (!holder.ref) throw new Error('createConversation produced no reference');
  try {
    await brainService('interview/teams/conversation', {
      method: 'POST',
      body: { employee_id: employeeId, conversation_ref: holder.ref },
      ...(authUserId ? { userId: authUserId } : {}),
    });
  } catch (err) {
    console.warn('[teams/bot/proactive] could not store the new conversation reference', err);
  }
  return holder.ref;
}

export async function POST(req: NextRequest): Promise<NextResponse> {
  if (!isBrainToken(req.headers.get('x-brain-token'))) {
    return NextResponse.json({ error: 'unauthorized' }, { status: 401 });
  }
  const body = (await req.json().catch(() => null)) as Body | null;
  const employeeId = typeof body?.employee_id === 'string' ? body.employee_id : '';
  const text = typeof body?.text === 'string' ? body.text.trim() : '';
  const typing = body?.typing === true;
  if (!employeeId || (!text && !typing)) {
    return NextResponse.json({ error: 'employee_id and text are required' }, { status: 400 });
  }
  // Forwarded so the brain can enforce the #591 gate: an admin user context
  // is the sanctioned nudge/invite; without it only the interview tick's
  // shape (token only, interviews enabled) may send.
  const authUserId = req.headers.get('x-user-id');

  let lookup: EmployeeLookup;
  try {
    const response = await brainService<EmployeeLookup>(
      `interview/teams/conversation/${encodeURIComponent(employeeId)}`,
      authUserId ? { userId: authUserId } : {},
    );
    if (response.status === 401 || response.status === 403) {
      const detail = (response.body as unknown as { detail?: string } | null)?.detail;
      return NextResponse.json(
        { error: 'forbidden', detail: detail ?? 'proactive sends are gated (#591)' },
        { status: response.status },
      );
    }
    if (response.status === 404) {
      return NextResponse.json(
        { error: 'not_reachable', detail: response.body?.detail ?? 'no such employee' },
        { status: 404 },
      );
    }
    if (response.status !== 200 || !response.body) {
      return NextResponse.json({ error: 'brain unreachable' }, { status: 502 });
    }
    lookup = response.body;
  } catch {
    return NextResponse.json({ error: 'brain unreachable' }, { status: 502 });
  }

  // An old row may name an untrusted address: open a fresh chat instead (#2079).
  let ref = trustedRef(lookup.conversation_ref);
  if (ref && !isPersonalRef(ref)) ref = null;
  if (!ref) {
    try {
      ref = await openConversation(employeeId, lookup, authUserId);
    } catch (err) {
      if ((err as { unreachable?: boolean }).unreachable || isClientError(err)) {
        console.warn('[teams/bot/proactive] cannot open a chat for', employeeId, err);
        return NextResponse.json(
          { error: 'not_reachable', detail: err instanceof Error ? err.message : String(err) },
          { status: 404 },
        );
      }
      console.error('[teams/bot/proactive] open chat failed', err);
      return NextResponse.json({ error: 'send_failed' }, { status: 502 });
    }
  }

  let activityId: string | null = null;
  try {
    await getTeamsBotAdapter().continueConversationAsync(teamsBotAppId(), ref, async (context) => {
      if (typing) {
        await context.sendActivity({ type: ActivityTypes.Typing });
        return;
      }
      // Plan #604 Step 2: the id lets the brain match a later quote reply.
      const sent = await context.sendActivity(text);
      activityId = sent?.id ?? null;
    });
  } catch (err) {
    console.error('[teams/bot/proactive] send failed', err);
    return NextResponse.json({ error: 'send_failed' }, { status: 502 });
  }
  return NextResponse.json({ sent: true, activity_id: activityId });
}
