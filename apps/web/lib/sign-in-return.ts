export const SIGN_IN_RETURN_HEADER = 'x-oracle-sign-in-return';

const base = new URL('https://oracle.invalid');

export function signInReturnPath(value: unknown): string | null {
  if (typeof value !== 'string' || !value.startsWith('/')) return null;

  let url: URL;
  try {
    url = new URL(value, base);
  } catch {
    return null;
  }
  if (
    url.origin !== base.origin ||
    url.pathname === '/' ||
    url.pathname.startsWith('//') ||
    /^\/(auth|api)(\/|$)/i.test(url.pathname)
  ) {
    return null;
  }

  return url.pathname + url.search + url.hash;
}
