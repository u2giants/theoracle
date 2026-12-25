// POST /api/teams/bot/messages
//
// Microsoft Teams Bot Framework endpoint. This is the Teams-native entry point
// so users can add The Oracle app inside Teams and type:
//
//   @theoracle join <Teams meeting link>
//
// In meeting scope, TeamsInfo.getMeetingInfo() may provide the join URL, so a
// plain "join" can work there. If Teams does not provide it, we ask for the
// link. The actual live listener is still Recall.ai; this bot is the Teams UX
// wrapper that summons Recall into the meeting.
//
// Company Map interviews (plan step 12): after any join permission check, messages go to
// the brain, which stores the sender's conversation reference (the only way
// the bot may later write to them), handles "stop"/"skip", and records a
// reply to an asked question as a source. Messages the brain does not claim
// fall through to the join-meeting behaviour below.

import { NextResponse, type NextRequest } from 'next/server';
import { ActivityTypes, TeamsInfo, TurnContext, type Activity } from 'botbuilder';
import { createRecallLiveBot, type RecallSttProvider } from '@/lib/recall';
import { brainService } from '@/lib/brain-service';
import { getTeamsBotAdapter } from '@/lib/teams-bot-adapter';
import { readActivityBody } from '@/lib/teams-activity-body';
import { JOIN_REFUSED, mayStartRecorder, startRecorder } from '@/lib/teams-join';
import { parseQuote } from '@/lib/teams-quote';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

function removeBotMention(context: TurnContext): string {
  const activity = context.activity;
  const botId = activity.recipient?.id;
  let text = activity.text ?? '';
  for (const entity of activity.entities ?? []) {
    if (entity.type !== 'mention') continue;
    const mentioned = entity.mentioned as { id?: string } | undefined;
    if (mentioned?.id && mentioned.id === botId) {
      text = text.replace(entity.text ?? '', '');
    }
  }
  return text.replace(/\s+/g, ' ').trim();
}

function extractTeamsUrl(text: string): string | null {
  const m = text.match(/https:\/\/teams\.microsoft\.com\/[^\s<>"']+/i);
  return m?.[0] ?? null;
}

function extractProvider(text: string): RecallSttProvider {
  if (/\bassembly\b|\bassemblyai\b/i.test(text)) return 'assembly_ai_v3_streaming';
  return 'elevenlabs_streaming';
}

function isJoinCommand(text: string): boolean {
  return /^(join|listen|start|bring oracle in)\b/i.test(text) || extractTeamsUrl(text) !== null;
}

async function meetingJoinUrlFromContext(context: TurnContext): Promise<string | null> {
  const channelData = context.activity.channelData as { meeting?: { id?: string } } | undefined;
  const meetingId = channelData?.meeting?.id;
  if (!meetingId) return null;
  try {
    const info = await TeamsInfo.getMeetingInfo(context, meetingId);
    return info.details?.joinUrl ?? null;
  } catch (err) {
    console.warn('[teams/bot] could not load meeting info', err);
    return null;
  }
}

type InboundResult = { handled?: boolean; reply?: string | null };

type SenderProfile = { email: string; name?: string; tenantId?: string };

async function senderProfile(context: TurnContext): Promise<SenderProfile | null> {
  const from = context.activity.from;
  if (!from?.id) return null;
  try {
    const member = await TeamsInfo.getMember(context, from.id);
    const email = member.email ?? member.userPrincipalName ?? null;
    if (!email) return null;
    return { email, name: member.name ?? undefined, tenantId: member.tenantId ?? undefined };
  } catch (err) {
    console.warn('[teams/bot] could not load sender profile', err);
    return null;
  }
}

// Returns true when the brain handled the message as an interview reply.
async function offerToInterviews(context: TurnContext, text: string): Promise<boolean> {
  if (!process.env.BRAIN_BASE_URL || !process.env.BRAIN_SHARED_TOKEN) return false;
  const sender = await senderProfile(context);
  if (!sender) return false;
  // F4 chat safety: only a personal (1:1) chat may become the bot's
  // write-back target. Group and meeting chats send the conversation type
  // alone so the brain can classify the message but can never store or reuse
  // the reference.
  const conversationType = context.activity.conversation?.conversationType;
  const personal = !conversationType || conversationType === 'personal';
  const conversationRef = personal
    ? TurnContext.getConversationReference(context.activity)
    : {
        conversation: {
          id: context.activity.conversation?.id ?? '',
          conversationType,
        },
      };
  // Plan #604 Step 2: forward Teams message ids so the brain files a quote
  // reply on the exact question quoted and ignores redelivered messages.
  const quote = parseQuote(context.activity.text, context.activity.attachments);
  try {
    const result = await brainService<InboundResult>('interview/teams/inbound', {
      method: 'POST',
      body: {
        email: sender.email,
        name: sender.name,
        conversation_ref: conversationRef,
        text,
        text_plain: quote.plainText,
        activity_id: context.activity.id ?? null,
        reply_to_id: context.activity.replyToId ?? null,
        quoted_ids: quote.quotedIds,
      },
    });
    if (result.status !== 200 || !result.body?.handled) return false;
    if (result.body.reply) {
      await context.sendActivity(result.body.reply);
    } else {
      // The real reply is sent proactively once the answer is processed.
      await context.sendActivity({ type: ActivityTypes.Typing });
    }
    return true;
  } catch (err) {
    console.warn('[teams/bot] interview hand-off failed', err);
    return false;
  }
}

async function handleTurn(context: TurnContext, req: NextRequest): Promise<void> {
  if (context.activity.type !== ActivityTypes.Message) {
    if (context.activity.type === ActivityTypes.ConversationUpdate) {
      // Phase 4: a personal install (including a tenant-wide proactive one)
      // stores the conversation and greets the employee with the intro.
      const personal = context.activity.conversation?.conversationType === 'personal';
      const botAdded = (context.activity.membersAdded ?? []).some(
        (m) => m.id === context.activity.recipient?.id,
      );
      if (personal && botAdded && (await offerToInterviews(context, 'hi'))) return;
      await context.sendActivity('theoracle is ready. In a meeting chat, type "join" or "join <Teams meeting link>".');
    }
    return;
  }

  const commandText = removeBotMention(context);
  if (!isJoinCommand(commandText)) {
    if (await offerToInterviews(context, commandText)) return;
    await context.sendActivity('To bring Oracle into this meeting, type "join" or "join <Teams meeting link>".');
    return;
  }

  // Interview intake can register new employees, so check membership first.
  const sender = await senderProfile(context);
  const channelData = context.activity.channelData as { tenant?: { id?: string } } | undefined;
  const allowed = await mayStartRecorder(
    sender,
    [channelData?.tenant?.id, context.activity.conversation?.tenantId, sender?.tenantId],
    process.env.MICROSOFT_BOT_TENANT_ID,
    (email) =>
      brainService<{ active?: unknown }>('interview/teams/is-employee', {
        method: 'POST',
        body: { email },
      }),
  );
  console.info('[teams/bot] join command', { senderKnown: sender !== null, allowed });
  if (!allowed) {
    await context.sendActivity(JOIN_REFUSED);
    return;
  }

  if (await offerToInterviews(context, commandText)) return;
  const meetingUrl = extractTeamsUrl(commandText) ?? (await meetingJoinUrlFromContext(context));
  if (!meetingUrl) {
    await context.sendActivity('I can join, but I need the Teams meeting link. Type "join" followed by the meeting link.');
    return;
  }

  const provider = extractProvider(commandText);
  const webhookUrl =
    process.env.RECALL_REALTIME_WEBHOOK_URL ??
    `${req.nextUrl.origin.replace(/\/+$/, '')}/api/teams/live/recall`;

  const reply = await startRecorder(
    () =>
      createRecallLiveBot({
        meetingUrl,
        webhookUrl,
        provider,
        botName: 'theoracle',
        metadata: {
          source: 'teams_bot_command',
          teams_conversation_id: context.activity.conversation?.id ?? '',
          teams_service_url: context.activity.serviceUrl ?? '',
        },
      }),
    (err) => console.error('[teams/bot] could not start the recorder', err),
  );
  await context.sendActivity(reply);
}

export async function POST(req: NextRequest): Promise<NextResponse> {
  const parsed = await readActivityBody(req);
  if (!parsed.ok) return NextResponse.json({ error: parsed.error }, { status: parsed.status });
  const body = parsed.body as Activity;

  try {
    const adapter = getTeamsBotAdapter();
    await adapter.processActivityDirect(req.headers.get('authorization') ?? '', body, async (context) => {
      await handleTurn(context, req);
    });
    return new NextResponse(null, { status: 200 });
  } catch (err) {
    console.error('[teams/bot] turn failed', err);
    // Anyone can post here, so the detail stays in the server log (#2083).
    return NextResponse.json({ error: 'bot_turn_failed' }, { status: 500 });
  }
}
