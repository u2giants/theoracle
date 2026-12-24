// Which brain paths the employee-facing proxy may forward (#2079). The proxy
// attaches the shared token to every call, so bot-only paths must never be
// reachable through it. The brain enforces the same rule itself; this is the
// second layer. Pure, so the node test runner can exercise it.

export function brainPathAllowed(path: string[]): boolean {
  // fetch() resolves dot segments, and the brain decodes an encoded slash, so
  // either could turn an innocent-looking path into another one.
  if (path.some((s) => s === '' || s === '.' || s === '..' || /[\\/]/.test(s))) return false;
  return !(path[0]?.toLowerCase() === 'interview' && path[1]?.toLowerCase() === 'teams');
}
