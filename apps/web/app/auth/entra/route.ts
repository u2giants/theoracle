import { NextResponse, type NextRequest } from 'next/server';
import {
  authProvider, cookieOptions, FLOW_COOKIE, FLOW_SECONDS, getEntraConfig, startEntraLogin,
} from '@oracle/auth/server';
import { signInReturnPath } from '@/lib/sign-in-return';

export function GET(request: NextRequest) {
  if (authProvider() !== 'entra') return new NextResponse(null, { status: 404 });

  const params = request.nextUrl.searchParams;
  const target = signInReturnPath(params.get('return_to') ?? params.get('next'));
  let flow: ReturnType<typeof startEntraLogin>;
  try {
    flow = startEntraLogin(getEntraConfig(), target);
  } catch {
    return new NextResponse('Microsoft sign-in is unavailable. Please try again.', {
      status: 503, headers: { 'Cache-Control': 'no-store' },
    });
  }
  const response = NextResponse.redirect(flow.url);
  response.headers.set('Cache-Control', 'no-store');
  response.cookies.set(FLOW_COOKIE, flow.cookie, cookieOptions(FLOW_SECONDS, '/auth/callback'));
  return response;
}
