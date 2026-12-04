const DEFAULT_POP_ADMIN_URL = 'https://admin.designflow.app';

interface ResolvedPopAdminConfig {
  portalOrigin: string;
  embedUrl: string;
  standaloneUrl: string;
  configWarning: string | null;
  canSendToken: boolean;
}

function parsePopAdminBaseUrl(rawUrl: string | undefined): {
  baseUrl: URL;
  configWarning: string | null;
} {
  const trimmed = rawUrl?.trim();
  if (!trimmed) {
    return { baseUrl: new URL(DEFAULT_POP_ADMIN_URL), configWarning: null };
  }

  try {
    const parsed = new URL(trimmed);
    if ((parsed.protocol !== 'https:' && parsed.protocol !== 'http:') || parsed.origin === 'null') {
      return {
        baseUrl: new URL(DEFAULT_POP_ADMIN_URL),
        configWarning: `NEXT_PUBLIC_POP_ADMIN_URL must use an http or https URL; falling back to ${DEFAULT_POP_ADMIN_URL}.`,
      };
    }
    return {
      baseUrl: parsed,
      configWarning: parsed.search || parsed.hash
        ? 'NEXT_PUBLIC_POP_ADMIN_URL query parameters and fragments are ignored.'
        : null,
    };
  } catch {
    return {
      baseUrl: new URL(DEFAULT_POP_ADMIN_URL),
      configWarning: `Invalid NEXT_PUBLIC_POP_ADMIN_URL configuration; falling back to ${DEFAULT_POP_ADMIN_URL}.`,
    };
  }
}

function buildPortalUrl(
  baseUrl: URL,
  path: string,
  params: Record<string, string>,
  embed: boolean,
): string {
  const basePath = baseUrl.pathname.replace(/\/+$/, '');
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  const target = new URL(baseUrl.origin);
  target.pathname = `${basePath}${cleanPath}`;
  for (const [k, v] of Object.entries(params)) {
    if (v) {
      target.searchParams.set(k, v);
    }
  }
  if (embed) {
    target.searchParams.set('embed', '1');
  }
  return target.toString();
}

export function resolvePopAdminConfig(
  rawBaseUrl: string | undefined,
  path: string,
  params: Record<string, string> = {},
): ResolvedPopAdminConfig {
  const { baseUrl, configWarning } = parsePopAdminBaseUrl(rawBaseUrl);
  const canSendToken = baseUrl.protocol === 'https:'
    || ['localhost', '127.0.0.1', '[::1]'].includes(baseUrl.hostname);
  const transportWarning = canSendToken
    ? null
    : 'Automatic sign-in requires an HTTPS POP Admin Portal URL outside localhost.';

  return {
    portalOrigin: baseUrl.origin,
    canSendToken,
    standaloneUrl: buildPortalUrl(baseUrl, path, params, false),
    embedUrl: buildPortalUrl(baseUrl, path, params, true),
    configWarning: [configWarning, transportWarning].filter(Boolean).join(' ') || null,
  };
}
