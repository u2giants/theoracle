'use client';

// Systems of Record (#768 Step 3.2): per function, entity type or concept,
// the source origin / system / role the company trusts most. Admin only;
// matching evidence is weighted up in the map and in answers.

import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Button } from '@/components/ui/button';
import { brainGet, brainPost } from './brain';

type AuthorityRule = {
  id: string;
  scope_kind: 'function' | 'entity_type' | 'concept';
  scope_key: string;
  authoritative_origin: string | null;
  authoritative_system: string | null;
  authoritative_role: string | null;
  weight_multiplier: number;
  rationale: string;
  active: boolean;
};

const SCOPE_LABELS: Record<AuthorityRule['scope_kind'], string> = {
  function: 'Function',
  entity_type: 'Kind of thing',
  concept: 'Concept',
};

export function AuthorityRules() {
  const [rules, setRules] = useState<AuthorityRule[]>([]);
  const [message, setMessage] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const load = useCallback(() => setTick((value) => value + 1), []);
  const [scopeKind, setScopeKind] = useState<AuthorityRule['scope_kind']>('function');
  const [scopeKey, setScopeKey] = useState('');
  const [origin, setOrigin] = useState('');
  const [role, setRole] = useState('');
  const [multiplier, setMultiplier] = useState('4');
  const [rationale, setRationale] = useState('');

  useEffect(() => {
    let cancelled = false;
    brainGet<{ rules: AuthorityRule[] }>('authority-rules')
      .then((body) => {
        if (!cancelled) setRules(body.rules);
      })
      .catch((err: unknown) => {
        if (!cancelled) setMessage(err instanceof Error ? err.message : 'could not load');
      });
    return () => {
      cancelled = true;
    };
  }, [tick]);

  async function add(event: FormEvent) {
    event.preventDefault();
    setMessage(null);
    try {
      await brainPost('authority-rules', {
        scope_kind: scopeKind,
        scope_key: scopeKey,
        authoritative_origin: origin || null,
        authoritative_role: role || null,
        weight_multiplier: Number(multiplier),
        rationale,
      });
      setScopeKey('');
      setOrigin('');
      setRole('');
      setRationale('');
      load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'could not add the rule');
    }
  }

  async function remove(id: string) {
    setMessage(null);
    const response = await fetch(`/api/brain/authority-rules/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
    if (!response.ok) setMessage(`delete failed (${response.status})`);
    load();
  }

  return (
    <section className="space-y-2" data-testid="authority-rules">
      <h2 className="text-lg font-semibold">Systems of Record (Authority Rules)</h2>
      <p className="text-sm text-muted-foreground">
        Which source the company trusts most for a function, kind of thing or concept. Matching
        evidence counts more in the map and in answers.
      </p>
      {message && <p className="text-sm text-muted-foreground">{message}</p>}
      <ul className="space-y-1 text-sm">
        {rules.map((rule) => (
          <li
            key={rule.id}
            className="flex items-start justify-between gap-2 rounded border p-2"
            data-testid="authority-rule-row"
          >
            <span>
              <span className="font-medium">
                {SCOPE_LABELS[rule.scope_kind]}: {rule.scope_key}
              </span>{' '}
              → trust{' '}
              {[rule.authoritative_origin, rule.authoritative_system, rule.authoritative_role]
                .filter(Boolean)
                .join(' / ')}{' '}
              ×{rule.weight_multiplier}
              {rule.rationale && (
                <span className="block text-xs text-muted-foreground">{rule.rationale}</span>
              )}
            </span>
            <button
              type="button"
              className="text-xs text-red-700 underline"
              onClick={() => remove(rule.id)}
            >
              Remove
            </button>
          </li>
        ))}
        {rules.length === 0 && <li className="text-muted-foreground">No rules yet.</li>}
      </ul>
      <form onSubmit={add} className="flex flex-wrap items-end gap-2 rounded border p-3 text-sm">
        <label>
          Scope
          <select
            className="ml-1 rounded border px-2 py-1"
            value={scopeKind}
            onChange={(event) => setScopeKind(event.target.value as AuthorityRule['scope_kind'])}
          >
            {Object.entries(SCOPE_LABELS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          Name / key
          <input
            className="ml-1 rounded border px-2 py-1"
            value={scopeKey}
            onChange={(event) => setScopeKey(event.target.value)}
            required
          />
        </label>
        <label>
          Trusted source
          <input
            className="ml-1 rounded border px-2 py-1"
            placeholder="clickup, document…"
            value={origin}
            onChange={(event) => setOrigin(event.target.value)}
          />
        </label>
        <label>
          or role
          <input
            className="ml-1 rounded border px-2 py-1"
            placeholder="ideal_policy"
            value={role}
            onChange={(event) => setRole(event.target.value)}
          />
        </label>
        <label>
          Weight
          <input
            className="ml-1 w-16 rounded border px-2 py-1"
            type="number"
            min={1}
            max={20}
            step={0.5}
            value={multiplier}
            onChange={(event) => setMultiplier(event.target.value)}
          />
        </label>
        <label>
          Why
          <input
            className="ml-1 rounded border px-2 py-1"
            value={rationale}
            onChange={(event) => setRationale(event.target.value)}
          />
        </label>
        <Button type="submit">Add rule</Button>
      </form>
    </section>
  );
}
