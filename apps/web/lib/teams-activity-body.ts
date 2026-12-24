// The Teams library checks a message's shape before it checks who sent it, and
// that check uses about 400 times the message's size in memory (zod
// GHSA-mrhx-c7xc-m3w5, which has no fixed 3.x release). Teams messages are at
// most about 100 KB, so anything much larger is refused before the library
// sees it.
export const MAX_TEAMS_ACTIVITY_BYTES = 256 * 1024;

export type ActivityBody =
  | { ok: true; body: unknown }
  | { ok: false; error: 'too_large' | 'bad_json'; status: 413 | 400 };

export async function readActivityBody(req: Request): Promise<ActivityBody> {
  const tooLarge = { ok: false, error: 'too_large', status: 413 } as const;
  if (Number(req.headers.get('content-length') ?? 0) > MAX_TEAMS_ACTIVITY_BYTES) return tooLarge;
  try {
    const raw = await req.arrayBuffer();
    if (raw.byteLength > MAX_TEAMS_ACTIVITY_BYTES) return tooLarge;
    return { ok: true, body: JSON.parse(new TextDecoder().decode(raw)) as unknown };
  } catch {
    return { ok: false, error: 'bad_json', status: 400 };
  }
}
