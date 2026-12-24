// The bot sends its access token to the Teams service address, and the Bot
// Framework library trusts any address it is given (#2079). Only Microsoft's
// documented commercial-cloud host is accepted, by exact name over HTTPS:
// anyone can register another *.trafficmanager.net name.
// https://learn.microsoft.com/microsoftteams/platform/bots/how-to/conversations/send-proactive-messages
// Brain twin: is_trusted_service_url in apps/brain/brain/interview/inbound.py.

const TRUSTED_SERVICE_URL = /^https:\/\/smba\.trafficmanager\.net(?:\/[A-Za-z0-9._~/-]*)?$/i;

export function isTrustedServiceUrl(value: unknown): value is string {
  return typeof value === 'string' && TRUSTED_SERVICE_URL.test(value);
}

/** The stored reference, or null when its address must not be used. */
export function trustedRef<T extends { serviceUrl?: string }>(ref: T | null | undefined): T | null {
  return ref && isTrustedServiceUrl(ref.serviceUrl) ? ref : null;
}

/** The address for opening a new chat: the stored hint only if trusted. */
export function serviceUrlForNewChat(hint: unknown, fallback: string): string {
  return isTrustedServiceUrl(hint) ? hint : fallback;
}
