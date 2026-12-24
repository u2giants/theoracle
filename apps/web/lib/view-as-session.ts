export const VIEW_AS_HEADER = 'x-oracle-view-as';

export function viewAsMarker(employeeId: string, expiration: number): string {
  return `${employeeId}.${expiration}`;
}

export function bindViewAsRequest(
  pageUrl: string,
  marker: string,
  input: RequestInfo | URL,
  init?: RequestInit,
): RequestInit | undefined {
  const request = input instanceof Request ? input : null;
  const page = new URL(pageUrl);
  const url = new URL(request?.url ?? String(input), page);
  if (url.origin !== page.origin) return init;

  const headers = new Headers(init?.headers ?? request?.headers);
  headers.set(VIEW_AS_HEADER, marker);
  return { ...init, headers };
}
