// Who may bring the recorder into a meeting from Teams (#2083). Teams proves
// that Microsoft delivered a message, not that its sender works here. Kept free
// of imports so the node test runner can exercise it.

export const JOIN_REFUSED = 'Only current POP employees can bring Oracle into a meeting.';
export const JOIN_STARTED =
  'Oracle is joining now. If Teams shows a lobby prompt, admit it like any other meeting attendee.';
export const JOIN_FAILED =
  'I could not join the meeting. Please try again, or ask an administrator.';

export type EmployeeCheck = (
  email: string,
) => Promise<{ status: number; body: { active?: unknown } | null }>;

/**
 * True only when the sender is a confirmed active employee. `tenants` are the
 * company ids Teams put on the message and the sender; an outsider's own
 * company controls their address, so another company is refused whatever it says.
 */
export async function mayStartRecorder(
  sender: { email: string } | null,
  tenants: (string | undefined)[],
  ownTenant: string | undefined,
  check: EmployeeCheck,
): Promise<boolean> {
  if (!sender) return false;
  const own = ownTenant?.toLowerCase();
  if (own && tenants.some((t) => t && t.toLowerCase() !== own)) return false;
  try {
    const result = await check(sender.email);
    return result.status === 200 && result.body?.active === true;
  } catch {
    return false;
  }
}

/** Starts the recorder and returns the chat message; failure detail stays in the log. */
export async function startRecorder(
  start: () => Promise<unknown>,
  log: (err: unknown) => void,
): Promise<string> {
  try {
    await start();
    return JOIN_STARTED;
  } catch (err) {
    log(err);
    return JOIN_FAILED;
  }
}
