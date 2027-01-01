// Which brain paths the employee-facing proxy may forward (#2079). The proxy
// attaches the shared token to every call, so bot-only paths must never be
// reachable through it. The brain enforces the same rule itself; this is the
// second layer. Pure, so the node test runner can exercise it.

export function brainPathAllowed(path: string[]): boolean {
  // fetch() resolves dot segments, and the brain decodes an encoded slash, so
  // either could turn an innocent-looking path into another one.
  if (path.some((s) => s === '' || s === '.' || s === '..' || /[\\/]/.test(s))) return false;
  const root = path[0]?.toLowerCase();
  if (root === 'internal') return false;
  if (root === 'ops') {
    return (path.length === 2 && ['answer', 'needs-attention', 'patterns'].includes(path[1] ?? ''))
      || (path.length === 3 && path[1] === 'work')
      || (path.length === 4 && path[1] === 'beliefs' && /^[1-9]\d{0,18}$/.test(path[2] ?? '')
        && path[3] === 'correct');
  }
  return !(root === 'interview' && path[1]?.toLowerCase() === 'teams');
}
