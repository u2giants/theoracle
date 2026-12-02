// Read-only Company Map MCP endpoint (#768 Step 7.1). A thin pass-through to
// the brain's POST/GET /mcp: the caller's Authorization header (a bearer
// ORACLE_MCP_TOKEN) is forwarded as-is and checked only by the brain. No
// business logic lives here and the brain shared token is never attached.
// Public URL: /api/mcp/mcp (the doubled segment is the Streamable-HTTP path).

import { NextResponse, type NextRequest } from 'next/server';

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

  const init: RequestInit = { method: req.method, headers, redirect: 'manual' };
  if (req.method === 'POST') {
    init.body = await req.text();
  }

  let upstream: Response;
  try {
    upstream = await fetch(`${base.replace(/\/+$/, '')}/mcp`, init);
  } catch {
    return NextResponse.json({ error: 'brain unreachable' }, { status: 502 });
  }

  const responseHeaders = new Headers();
  for (const name of ['content-type', 'allow', 'mcp-session-id']) {
    const value = upstream.headers.get(name);
    if (value) responseHeaders.set(name, value);
  }
  return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
}

export async function POST(req: NextRequest, ctx: RouteContext) {
  return handle(req, ctx);
}

export async function GET(req: NextRequest, ctx: RouteContext) {
  return handle(req, ctx);
}
