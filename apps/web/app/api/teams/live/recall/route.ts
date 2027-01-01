// POST /api/teams/live/recall
//
// Recall.ai finished transcript endpoint. Acknowledge only after the Brain
// durably stages the transcript, so Recall can retry an interrupted delivery.
//
// Company Map (plan step 12): when Recall reports a finished transcript
// (`transcript.done` or `bot.done`), the final transcript is also recorded
// in the Brain for meeting review. Both events share its content deduplication.

import { NextResponse, type NextRequest } from 'next/server';
import { verifyRecallRequest } from '@/lib/recall';
import { finishedTranscriptRef, recordFinishedTranscript } from '@/lib/recall-cmap';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';
export const maxDuration = 110;

export async function POST(req: NextRequest): Promise<Response> {
  const raw = await req.text();
  const secret = process.env.RECALL_WEBHOOK_SECRET;
  if (!secret) {
    console.warn('[teams/live/recall] RECALL_WEBHOOK_SECRET missing');
    return NextResponse.json({ error: 'not_configured' }, { status: 503 });
  }

  try {
    verifyRecallRequest({ secret, headers: req.headers, payload: raw });
  } catch {
    console.warn('[teams/live/recall] signature verification failed');
    return NextResponse.json({ error: 'invalid_signature' }, { status: 400 });
  }

  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return NextResponse.json({ error: 'bad_json' }, { status: 400 });
  }

  if (finishedTranscriptRef(body)) {
    try {
      if (!(await recordFinishedTranscript(body))) {
        // bot.done can precede transcript.done. Leave the callback retryable.
        return NextResponse.json({ error: 'transcript_pending' }, { status: 503 });
      }
    } catch {
      console.warn('[teams/live/recall] meeting transcript capture failed');
      return NextResponse.json({ error: 'transcript_capture_failed' }, { status: 503 });
    }
  }

  return new NextResponse(null, { status: 202 });
}
