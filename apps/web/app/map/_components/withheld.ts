// The brain removes the names and text nobody may read (emails, Teams chats,
// files and calls, private ClickUp tasks) and marks what is left. Give those a plain label.

const SYSTEMS: Record<string, string> = {
  email: 'Email',
  teams_chat: 'Teams file or chat',
  teams_meeting: 'Teams meeting',
  clickup: 'ClickUp task',
};

export function labelWithheld<T>(value: T): T {
  if (Array.isArray(value)) return value.map(labelWithheld) as T;
  if (value === null || typeof value !== 'object') return value;
  const out: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) out[key] = labelWithheld(item);
  if (out.raw_withheld === true) {
    const system = (out.reference as { system?: string } | undefined)?.system ?? '';
    const name = SYSTEMS[system] ?? 'Private source';
    out.title ??= name;
    out.source_title ??= name;
    out.quote ??= 'text not shown';
    out.text ??= 'text not shown';
  }
  return out as T;
}
