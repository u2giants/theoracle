// Public MCP transport. The Brain enforces the read-only Ops contract and daily usage.
import { NextResponse, type NextRequest } from 'next/server';

import { dispatchOpsMcp } from '@/lib/mcp/ops';

export const dynamic = 'force-dynamic';
// Answer-generating capabilities can take a while.
export const maxDuration = 300;

type RouteContext = { params: Promise<{ transport: string }> };

const FORWARDED_REQUEST_HEADERS = [
  'authorization',
  'content-type',
  'accept',
  'mcp-protocol-version',
  'mcp-session-id',
];

async function handle(req: NextRequest, ctx: RouteContext): Promise<Response> {
  const { transport } = await ctx.params;
  if (transport !== 'mcp') {
    return NextResponse.json({ error: 'Not found' }, { status: 404 });
  }
  const base = process.env.BRAIN_BASE_URL;
  if (!base) {
    return NextResponse.json({ error: 'brain is not configured' }, { status: 503 });
  }

  const headers = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = req.headers.get(name);
    if (value) headers.set(name, value);
  }

  if (!headers.has('authorization') && req.headers.has('cookie')) {
    try {
      const { getViewContext } = await import('@/lib/auth-guard');
      const context = await getViewContext();
      if (context?.effectiveAuthUserId && process.env.BRAIN_SHARED_TOKEN) {
        headers.set('x-user-id', context.effectiveAuthUserId);
        headers.set('x-brain-token', process.env.BRAIN_SHARED_TOKEN);
      }
    } catch {
      return NextResponse.json({ error: 'Sign-in could not be verified' }, { status: 503 });
    }
  }

  const forward = (body?: string) => fetch(`${base.replace(/\/+$/, '')}/mcp`, {
    method: req.method, headers, body, redirect: 'manual', cache: 'no-store', signal: req.signal,
  });
  let upstream: Response;
  try {
    upstream = req.method === 'POST' ? await dispatchOpsMcp(await req.text(), forward) : await forward();
  } catch {
    return NextResponse.json({ error: 'brain unreachable' }, { status: 502 });
  }

  const responseHeaders = new Headers();
  for (const name of ['content-type', 'allow', 'mcp-session-id', 'www-authenticate']) {
    const value = upstream.headers.get(name);
    if (value) responseHeaders.set(name, value);
  }
  responseHeaders.set('cache-control', 'no-store');
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
}

export async function POST(req: NextRequest, ctx: RouteContext) {
  return handle(req, ctx);
}

export async function GET(req: NextRequest, ctx: RouteContext) {
  return handle(req, ctx);
}

export async function DELETE(req: NextRequest, ctx: RouteContext) {
  return handle(req, ctx);
}
