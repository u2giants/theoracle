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

/**
 * Add the page section ("#results") to a return path. Browsers never send it to
 * the server but keep it across the redirect to the sign-in page, so only the
 * browser can put it back. An OAuth reply in the fragment is not a section.
 */
export function withPageSection(returnPath: string | null, hash: string): string | null {
  if (!returnPath || returnPath.includes('#') || /[#&](error|access_token)=/.test(hash)) {
    return returnPath;
  }
  return signInReturnPath(returnPath + hash);
}
