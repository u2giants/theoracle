'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Button } from '@/components/ui/button';
import { LoadState } from './bits';
import { brainDelete, brainGet, brainPost, brainPut } from './brain';
import {
  approverName,
  questionRouting,
  type ApproverEntry,
  type ApproverLoad,
  type Approvers,
} from './eval-routing';

// Evaluation page (plan step 11): admins write the cross-source questions;
// everyone sees runs over time, the per-question table and the change
// against the previous run.

type Question = {
  id: string;
  question: string;
  expected_points: string[];
  expected_source_titles: string[];
  author: string;
  approved_at: string | null;
  retired_at: string | null;
  abstention: boolean;
  recommendation: string | null;
  function: string[];
  function_id: string | null;
  division: string | null;
  approved_by: string | null;
  draft_origin: string | null;
};

type Department = { function_id: string; name: string; has_approver: boolean };

type Me = {
  employee_id: string;
  is_admin: boolean;
  function_ids: string[];
  question_ids: string[];
};

type Result = {
  question_id: string;
  question: string;
  expected_points: string[];
  expected_sources: string[];
  score: number;
  score_legacy: number;
  covered: number[];
  missing: number[];
  contradicted: number[];
  cited_sources: string[];
  expected_sources_cited: string[];
  mode_used: string | null;
  answer_md: string;
  error: string | null;
};

type Diff = { question: string; score: number; previous: number | null; delta: number | null };

type Run = {
  id: string;
  created_at: string;
  graph_version: number;
  mean_score: number;
  mean_score_legacy: number | null;
  retrieval_recall?: number | null;
  budget_survival_recall?: number | null;
  department_scores?: Record<string, number> | null;
  stopped_reason?: string | null;
  previous_mean: number | null;
  mean_delta: number | null;
  results: Result[];
  diff: Diff[];
};

type Runs = {
  runs: Run[];
  latest_job: { state: string; error: string | null; created_at: string } | null;
};

const pct = (value: number) => `${Math.round(value * 100)}%`;

function Delta({ value }: { value: number | null }) {
  if (value === null) return <span className="text-muted-foreground">new</span>;
  if (Math.abs(value) < 0.005) return <span className="text-muted-foreground">±0</span>;
  const up = value > 0;
  return (
    <span className={up ? 'text-green-700' : 'text-red-700'}>
      {up ? '+' : '−'}
      {pct(Math.abs(value))}
    </span>
  );
}

function when(iso: string): string {
  return new Date(iso).toLocaleString('en-US', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
  });
}

function lines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
}

function commaList(text: string): string[] {
  return text
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
}

function QuestionForm({
  onAdded,
  departments,
}: {
  onAdded: () => void;
  departments: Department[];
}) {
  const [functionId, setFunctionId] = useState('');
  const [division, setDivision] = useState('');
  const [question, setQuestion] = useState('');
  const [points, setPoints] = useState('');
  const [titles, setTitles] = useState('');
  const [functions, setFunctions] = useState('');
  const [message, setMessage] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setMessage(null);
    try {
      await brainPost('eval/questions', {
        question,
        expected_points: lines(points),
        expected_source_titles: lines(titles),
        function: commaList(functions),
        function_id: functionId || null,
        division: division.trim() || null,
      });
      setQuestion('');
      setPoints('');
      setTitles('');
      setFunctions('');
      setMessage('Question added.');
      onAdded();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'could not add the question');
    }
  }

  return (
    <form onSubmit={submit} className="space-y-2 rounded border p-4" data-testid="eval-form">
      <h2 className="font-semibold">Add a question</h2>
      <label className="block text-sm">
        Question
        <input
          className="mt-1 w-full rounded border px-2 py-1"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          required
        />
      </label>
      <label className="block text-sm">
        Expected points (3 to 6, one per line)
        <textarea
          className="mt-1 w-full rounded border px-2 py-1"
          rows={4}
          value={points}
          onChange={(event) => setPoints(event.target.value)}
          required
        />
      </label>
      <label className="block text-sm">
        Expected source titles (one per line)
        <textarea
          className="mt-1 w-full rounded border px-2 py-1"
          rows={3}
          value={titles}
          onChange={(event) => setTitles(event.target.value)}
        />
      </label>
      <label className="block text-sm">
        Functions (comma-separated; pre-filled from the question set)
        <input
          className="mt-1 w-full rounded border px-2 py-1"
          value={functions}
          onChange={(event) => setFunctions(event.target.value)}
          data-testid="question-functions"
        />
      </label>
      <label className="block text-sm">
        Department (one per question; split a question that spans several)
        <select
          className="mt-1 w-full rounded border px-2 py-1"
          value={functionId}
          onChange={(event) => setFunctionId(event.target.value)}
          data-testid="question-department-select"
        >
          <option value="">no department</option>
          {departments.map((dept) => (
            <option key={dept.function_id} value={dept.function_id}>
              {dept.name}
            </option>
          ))}
        </select>
      </label>
      <label className="block text-sm">
        Division (blank when the question covers the whole department)
        <input
          className="mt-1 w-full rounded border px-2 py-1"
          value={division}
          onChange={(event) => setDivision(event.target.value)}
        />
      </label>
      <div className="flex items-center gap-3">
        <Button type="submit">Add question</Button>
        {message && <span className="text-sm text-muted-foreground">{message}</span>}
      </div>
    </form>
  );
}

function QuestionEditForm({
  item,
  onSaved,
  onCancel,
  departments,
}: {
  item: Question;
  onSaved: () => void;
  onCancel: () => void;
  departments: Department[];
}) {
  const [functionId, setFunctionId] = useState(item.function_id ?? '');
  const [division, setDivision] = useState(item.division ?? '');
  const [question, setQuestion] = useState(item.question);
  const [points, setPoints] = useState(item.expected_points.join('\n'));
  const [titles, setTitles] = useState(item.expected_source_titles.join('\n'));
  const [functions, setFunctions] = useState((item.function ?? []).join(', '));
  const [message, setMessage] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setMessage(null);
    try {
      await brainPut(`eval/questions/${encodeURIComponent(item.id)}`, {
        question,
        expected_points: lines(points),
        expected_source_titles: lines(titles),
        abstention: item.abstention,
        recommendation: item.recommendation,
        function: commaList(functions),
        function_id: functionId || null,
        division: division.trim(),
      });
      onSaved();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'edit failed');
    }
  }

  return (
    <form
      onSubmit={submit}
      className="space-y-2 rounded border p-2"
      data-testid="question-edit-form"
    >
      <label className="block text-sm">
        Question
        <input
          className="mt-1 w-full rounded border px-2 py-1"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          required
        />
      </label>
      <label className="block text-sm">
        Expected points (3 to 6, one per line)
        <textarea
          className="mt-1 w-full rounded border px-2 py-1"
          rows={4}
          value={points}
          onChange={(event) => setPoints(event.target.value)}
          required
        />
      </label>
      <label className="block text-sm">
        Expected source titles (one per line)
        <textarea
          className="mt-1 w-full rounded border px-2 py-1"
          rows={3}
          value={titles}
          onChange={(event) => setTitles(event.target.value)}
        />
      </label>
      <label className="block text-sm">
        Functions (comma-separated)
        <input
          className="mt-1 w-full rounded border px-2 py-1"
          value={functions}
          onChange={(event) => setFunctions(event.target.value)}
          data-testid="question-functions"
        />
      </label>
      <label className="block text-sm">
        Department (one per question; split a question that spans several)
        <select
          className="mt-1 w-full rounded border px-2 py-1"
          value={functionId}
          onChange={(event) => setFunctionId(event.target.value)}
          data-testid="question-department-select"
        >
          <option value="">no department</option>
          {departments.map((dept) => (
            <option key={dept.function_id} value={dept.function_id}>
              {dept.name}
            </option>
          ))}
        </select>
      </label>
      <label className="block text-sm">
        Division (blank when the question covers the whole department)
        <input
          className="mt-1 w-full rounded border px-2 py-1"
          value={division}
          onChange={(event) => setDivision(event.target.value)}
        />
      </label>
      <div className="flex items-center gap-3">
        <Button type="submit" data-testid="question-save">
          Save
        </Button>
        <Button type="button" variant="outline" onClick={onCancel} data-testid="question-cancel">
          Cancel
        </Button>
        {message && <span className="text-sm text-muted-foreground">{message}</span>}
      </div>
    </form>
  );
}

function QuestionStatus({ item }: { item: Question }) {
  if (item.retired_at) {
    return (
      <span className="text-xs text-muted-foreground" data-testid="question-status">
        Retired {when(item.retired_at)} — does not count toward the eval bar
      </span>
    );
  }
  if (item.approved_at) {
    return (
      <span className="text-xs text-green-700" data-testid="question-status">
        Approved {when(item.approved_at)} — counts toward the eval bar
      </span>
    );
  }
  return (
    <span className="text-xs text-muted-foreground" data-testid="question-status">
      Draft — does not count toward the eval bar yet
    </span>
  );
}

function RunTable({ run }: { run: Run }) {
  const deltas = new Map(run.diff.map((item) => [item.question, item.delta]));
  return (
    <table className="w-full text-left text-sm" data-testid="eval-results">
      <thead>
        <tr className="border-b">
          <th className="py-1 pr-2">Question</th>
          <th className="py-1 pr-2">Score</th>
          <th className="py-1 pr-2">vs previous</th>
          <th className="py-1 pr-2">Missing points</th>
          <th className="py-1">Expected sources cited</th>
        </tr>
      </thead>
      <tbody>
        {run.results.map((item) => (
          <tr key={item.question_id} className="border-b align-top">
            <td className="py-1 pr-2">
              {item.question}
              {item.error && <div className="text-xs text-red-700">{item.error}</div>}
            </td>
            <td className="py-1 pr-2 font-medium">
              {item.error ? (
                <span className="text-red-700">error</span>
              ) : (
                <>
                  {pct(item.score)}
                  <span
                    className="ml-1 text-xs font-normal text-muted-foreground"
                    data-testid="eval-score-legacy"
                  >
                    legacy {pct(item.score_legacy)}
                  </span>
                </>
              )}
            </td>
            <td className="py-1 pr-2">
              <Delta value={deltas.get(item.question) ?? null} />
            </td>
            <td className="py-1 pr-2 text-xs">
              {[...item.missing, ...item.contradicted].length === 0
                ? '—'
                : [
                    ...item.missing.map((index) => item.expected_points[index]),
                    ...item.contradicted.map(
                      (index) => `${item.expected_points[index]} (contradicted)`,
                    ),
                  ].join('; ')}
            </td>
            <td className="py-1 text-xs">
              {item.expected_sources_cited.length} / {item.expected_sources.length}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** #768 Step 5.5: who approves eval questions for each department (admin only). */
function ApproverTable({ data, onSaved }: { data: Approvers; onSaved: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [rows, setRows] = useState<ApproverEntry[]>([]);
  if (error) return <p className="text-sm text-muted-foreground">Approvers: {error}</p>;
  const nameOf = (row: ApproverEntry) => approverName(row, data.employees) || row.employee_id;

  async function save(functionId: string) {
    try {
      await brainPut('eval/approvers', {
        function_id: functionId,
        rows: rows.map((row) => ({ ...row, division: row.division?.trim() || null })),
      });
      setEditing(null);
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'save failed');
    }
  }

  return (
    <section className="space-y-2" data-testid="eval-approvers">
      <h2 className="text-lg font-semibold">Question approvers</h2>
      <p className="text-sm text-muted-foreground">
        Each department&apos;s questions are approved by its designated approver. A division row
        covers that division. The default covers questions without a division-specific approver.
      </p>
      {!data.employees && (
        <p className="text-sm text-muted-foreground">
          Employee list unavailable. Reload to edit approvers.
        </p>
      )}
      <table className="w-full text-left text-sm">
        <thead>
          <tr className="border-b">
            <th className="py-1 pr-2">Department</th>
            <th className="py-1 pr-2">Division approvers</th>
            <th className="py-1 pr-2">Default approver</th>
            <th className="py-1" />
          </tr>
        </thead>
        <tbody>
          {data.departments.map((dept) => {
            const fallback = dept.approvers.find((a) => a.is_default);
            const divisions = dept.approvers.filter((a) => !a.is_default);
            return (
              <tr key={dept.function_id} className="border-b align-top" data-testid="approver-row">
                <td className="py-1 pr-2">{dept.name}</td>
                <td className="py-1 pr-2">
                  {editing === dept.function_id ? (
                    <div className="space-y-1">
                      {rows.map((row, index) => (
                        <div key={index} className="flex flex-wrap items-center gap-1">
                          <input
                            className="w-28 rounded border px-1"
                            placeholder="division"
                            value={row.division ?? ''}
                            onChange={(e) =>
                              setRows(
                                rows.map((r, i) =>
                                  i === index ? { ...r, division: e.target.value } : r,
                                ),
                              )
                            }
                          />
                          <select
                            className="rounded border px-1"
                            value={row.employee_id}
                            onChange={(e) =>
                              setRows(
                                rows.map((r, i) =>
                                  i === index ? { ...r, employee_id: e.target.value } : r,
                                ),
                              )
                            }
                          >
                            <option value="">choose…</option>
                            {data.employees?.map((e) => (
                              <option key={e.id} value={e.id}>
                                {e.name}
                              </option>
                            ))}
                          </select>
                          <label className="text-xs">
                            <input
                              type="radio"
                              name={`default-${dept.function_id}`}
                              checked={row.is_default}
                              onChange={() =>
                                setRows(rows.map((r, i) => ({ ...r, is_default: i === index })))
                              }
                            />{' '}
                            default
                          </label>
                          <button
                            type="button"
                            className="text-xs text-red-700 underline"
                            onClick={() => setRows(rows.filter((_, i) => i !== index))}
                          >
                            remove
                          </button>
                        </div>
                      ))}
                      <button
                        type="button"
                        className="text-xs underline"
                        onClick={() =>
                          setRows([
                            ...rows,
                            { division: null, employee_id: '', is_default: rows.length === 0 },
                          ])
                        }
                      >
                        Add row
                      </button>
                    </div>
                  ) : divisions.length === 0 ? (
                    '—'
                  ) : (
                    divisions.map((a) => (
                      <div key={a.division ?? ''}>
                        {a.division}: {nameOf(a)}
                      </div>
                    ))
                  )}
                </td>
                <td className="py-1 pr-2">
                  {fallback ? (
                    nameOf(fallback)
                  ) : (
                    <span className="text-muted-foreground">no approver set</span>
                  )}
                </td>
                <td className="py-1 text-right">
                  {editing === dept.function_id ? (
                    <span className="flex gap-2">
                      <button
                        type="button"
                        className="text-xs underline"
                        onClick={() => save(dept.function_id)}
                      >
                        Save
                      </button>
                      <button
                        type="button"
                        className="text-xs underline"
                        onClick={() => setEditing(null)}
                      >
                        Cancel
                      </button>
                    </span>
                  ) : (
                    <button
                      type="button"
                      className="text-xs underline"
                      disabled={!data.employees}
                      onClick={() => {
                        setRows(
                          dept.approvers.map(({ division, employee_id, is_default }) => ({
                            division,
                            employee_id,
                            is_default,
                          })),
                        );
                        setEditing(dept.function_id);
                      }}
                    >
                      Edit
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

function DepartmentScores({ run }: { run: Run }) {
  const scores = run.department_scores ?? {};
  const names = Object.keys(scores);
  if (names.length === 0 && !run.stopped_reason) return null;
  return (
    <div className="text-sm" data-testid="eval-department-scores">
      {run.stopped_reason && <p className="text-red-700">Run stopped: {run.stopped_reason}</p>}
      {names.length > 0 && (
        <p>
          By department:{' '}
          {names.map((name, index) => (
            <span key={name}>
              {index > 0 && ', '}
              {name} {pct(scores[name] ?? 0)}
            </span>
          ))}
        </p>
      )}
    </div>
  );
}

type MixRow = {
  total: number;
  catch_all: number;
  catch_all_share: number;
  who_does_what: number;
  step_to_step: number;
};
type RelationQuality = { counting: boolean } & ({ counted_at: null } | RelationCount);
type RelationCount = {
  counted_at: string;
  overall: MixRow;
  person_role_links: number;
  functions: (MixRow & { id: string; name: string })[];
};

/** #768 Step 3.4: how much of the map is the vague APPLIES_TO catch-all. */
function RelationQualityTable() {
  const [data, setData] = useState<RelationQuality | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    brainGet<RelationQuality>('relations/quality')
      .then(setData)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : 'could not load'));
  }, []);

  async function countAgain() {
    try {
      await brainPost('relations/quality/count', {});
      setData((old) => old && { ...old, counting: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'could not queue the count');
    }
  }

  if (error) return <p className="text-sm text-muted-foreground">Relation quality: {error}</p>;
  if (!data) return null;
  const rows = data.counted_at
    ? [{ id: 'all', name: 'All functions', ...data.overall }, ...data.functions]
    : [];
  return (
    <section className="space-y-2" data-testid="relation-quality">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-lg font-semibold">Relation quality</h2>
        <Button variant="outline" onClick={countAgain} disabled={data.counting}>
          Count again
        </Button>
        <span className="text-sm text-muted-foreground">
          {data.counted_at ? `Counted ${when(data.counted_at)}.` : 'Not counted yet.'}
          {data.counting && ' A new count is on its way; reload the page later to see it.'}
        </span>
      </div>
      <p className="text-sm text-muted-foreground">
        Catch-all share is the part of current relations typed only as APPLIES_TO (baseline 91%).
        {data.counted_at && ` Person-to-role links: ${data.person_role_links}.`}
      </p>
      <table className="w-full text-left text-sm">
        <thead>
          <tr>
            <th className="py-1">Function</th>
            <th className="py-1">Relations</th>
            <th className="py-1">Catch-all share</th>
            <th className="py-1">Who does what</th>
            <th className="py-1">Step to step</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id}>
              <td className="py-1">{row.name}</td>
              <td className="py-1">{row.total}</td>
              <td className="py-1">{(row.catch_all_share * 100).toFixed(1)}%</td>
              <td className="py-1">{row.who_does_what}</td>
              <td className="py-1">{row.step_to_step}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function ApproverGuide({ waiting }: { waiting: number }) {
  return (
    <section
      className="space-y-3 rounded border bg-muted/40 p-4 text-sm"
      data-testid="approver-guide"
    >
      <h2 className="text-lg font-semibold">If you were asked to review questions, start here</h2>
      <p>
        Oracle is POP Creations&apos; internal question-and-answer assistant. Staff type a question
        in plain English, and Oracle answers from company records (orders, emails, files and the ERP
        and PLM systems). To check that Oracle gives the right answers, we keep a short list of test
        questions. Each one has the facts a correct answer must contain. Oracle is tested against
        this list again and again. Only you know your department well enough to say whether a
        question and its facts are right.
      </p>
      <p className="font-medium">
        {waiting > 0
          ? `You have ${waiting} question${waiting === 1 ? '' : 's'} waiting for you below.`
          : 'Nothing is waiting for you right now. Questions you approved stay listed below.'}
      </p>
      <p className="font-medium">
        What we need from you, for each question marked &quot;Draft&quot;:
      </p>
      <ol className="list-decimal space-y-1 pl-5">
        <li>Read the question. Would someone in your department really ask this?</li>
        <li>
          Read the &quot;points a good answer must contain&quot;. Are they correct and complete?
        </li>
        <li>
          If both are right, click <strong>Approve</strong>. Approved questions are used to test
          Oracle.
        </li>
        <li>
          If something is wrong or missing, click <strong>Edit</strong>, fix the wording or the
          points, save, then click <strong>Approve</strong>.
        </li>
        <li>
          If the question is not useful for your department, click <strong>Retire</strong>. It will
          no longer be used.
        </li>
      </ol>
      <div>
        <p className="font-medium">Example of good answer points</p>
        <p className="text-muted-foreground">
          Question: &quot;Who approves a new licensed design before it goes to the factory?&quot;
          <br />
          Good points: &quot;The licensor must approve the artwork&quot;; &quot;Approval is tracked
          in the PLM&quot;; &quot;The factory may not start production before approval&quot;.
          <br />
          Each point is one short fact that is true today. Avoid vague points like &quot;explains
          the process&quot;.
        </p>
      </div>
      <p>
        When every question under your name says Approved or Retired, you are done. There is nothing
        to send back. Most people finish in 10 to 15 minutes. Ignore the score tables on this page;
        they are for the Oracle team.
      </p>
    </section>
  );
}

function QuestionRouting({
  item,
  adminRouting,
  assignedDraft,
}: {
  item: Question;
  adminRouting: ApproverLoad | null;
  assignedDraft: boolean;
}) {
  const label = questionRouting(item.function_id, item.division, adminRouting, assignedDraft);
  if (!label) return null;
  return (
    <div className="text-xs font-medium text-blue-800" data-testid="question-send-to">
      {label}
    </div>
  );
}

export function EvalClient({ isAdmin }: { isAdmin: boolean }) {
  const [questions, setQuestions] = useState<Question[]>([]);
  const [runs, setRuns] = useState<Runs | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [departments, setDepartments] = useState<Department[]>([]);
  const [approvers, setApprovers] = useState<ApproverLoad>({ status: 'loading' });
  const [approverTick, setApproverTick] = useState(0);
  useEffect(() => {
    if (!isAdmin) return;
    let cancelled = false;
    brainGet<Approvers>('eval/approvers')
      .then((data) => {
        if (!cancelled) setApprovers({ status: 'ready', data });
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setApprovers({
            status: 'error',
            message: err instanceof Error ? err.message : 'could not load',
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [isAdmin, approverTick]);
  const [me, setMe] = useState<Me | null>(null);

  const [tick, setTick] = useState(0);
  const load = useCallback(() => setTick((value) => value + 1), []);

  function approversSaved() {
    setApprovers({ status: 'loading' });
    setApproverTick((value) => value + 1);
    load();
  }

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      brainGet<{ questions: Question[]; departments?: Department[] }>('eval/questions'),
      brainGet<Runs>('eval/runs'),
      brainGet<Me>('eval/me').catch(() => null),
    ])
      .then(([qs, rs, who]) => {
        if (cancelled) return;
        setQuestions(qs.questions);
        setDepartments(qs.departments ?? []);
        setMe(who);
        setRuns(rs);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'could not load');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [tick]);

  async function runNow() {
    setMessage(null);
    try {
      const body = await brainPost<{ queued: boolean; detail?: string }>('eval/run', {});
      setMessage(body.queued ? 'Eval run queued.' : (body.detail ?? 'already queued'));
      load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'could not queue the run');
    }
  }

  async function remove(id: string) {
    try {
      await brainDelete(`eval/questions/${encodeURIComponent(id)}`);
      load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'delete failed');
    }
  }

  async function approve(id: string) {
    setMessage(null);
    try {
      await brainPost(`eval/questions/${encodeURIComponent(id)}/approve`, {});
      load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'approve failed');
    }
  }

  async function retire(id: string) {
    setMessage(null);
    try {
      await brainPost(`eval/questions/${encodeURIComponent(id)}/retire`, {});
      load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'retire failed');
    }
  }

  const list = runs?.runs ?? [];
  // Step 5.5: approval belongs to the department's designated approver, not
  // to admins. The API enforces it; the page only shows the matching buttons.
  const mine = new Set(me?.question_ids ?? []);
  const deptName = (id: string | null) =>
    id ? (departments.find((d) => d.function_id === id)?.name ?? 'Unknown department') : null;
  const hasApprover = (id: string | null) =>
    id ? (departments.find((d) => d.function_id === id)?.has_approver ?? false) : false;
  const [showRetired, setShowRetired] = useState(false);
  const listed = questions.filter(
    (item) => isAdmin || mine.has(item.id) || item.approved_at || item.retired_at,
  );
  // Retired questions no longer count; keep them out of the way unless asked.
  const retiredCount = listed.filter((item) => item.retired_at).length;
  const visible = showRetired ? listed : listed.filter((item) => !item.retired_at);
  const current = list.find((run) => run.id === selected) ?? list[0] ?? null;

  return (
    <main className="mx-auto max-w-6xl space-y-6 p-6">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-semibold">Company Map evaluation</h1>
          <p className="text-sm text-muted-foreground">
            Questions with the points a good answer must contain. Each run answers every question
            and grades the answer.
          </p>
        </div>
        <Link className="text-sm underline" href="/map">
          Back to the map
        </Link>
      </header>
      <ApproverGuide
        waiting={questions.filter((q) => mine.has(q.id) && !q.approved_at && !q.retired_at).length}
      />
      <LoadState error={error} loading={loading} />
      {isAdmin && <RelationQualityTable />}
      {isAdmin && approvers.status === 'ready' && (
        <ApproverTable data={approvers.data} onSaved={approversSaved} />
      )}
      {isAdmin && approvers.status === 'error' && (
        <p className="text-sm text-muted-foreground">Could not load approvers: {approvers.message}</p>
      )}

      <section className="space-y-2">
        <div className="flex flex-wrap items-center gap-3">
          <h2 className="text-lg font-semibold">Runs</h2>
          {isAdmin && (
            <Button variant="outline" onClick={runNow}>
              Run evaluation
            </Button>
          )}
          {message && <span className="text-sm text-muted-foreground">{message}</span>}
          {runs?.latest_job && runs.latest_job.state !== 'done' && (
            <span className="text-sm text-muted-foreground" data-testid="eval-job">
              Latest run: {runs.latest_job.state}
              {runs.latest_job.error ? ` (${runs.latest_job.error})` : ''}
            </span>
          )}
        </div>
        {!loading && list.length === 0 && (
          <p className="text-sm text-muted-foreground">No eval runs yet.</p>
        )}
        {list.length > 0 && (
          <table className="w-full text-left text-sm" data-testid="eval-runs">
            <thead>
              <tr className="border-b">
                <th className="py-1 pr-2">When (EST/EDT)</th>
                <th className="py-1 pr-2">Mean score</th>
                <th className="py-1 pr-2">Retrieval recall</th>
                <th className="py-1 pr-2">Budget survival</th>
                <th className="py-1 pr-2">vs previous</th>
                <th className="py-1 pr-2">Graph version</th>
                <th className="py-1">Questions</th>
              </tr>
            </thead>
            <tbody>
              {list.map((run) => (
                <tr
                  key={run.id}
                  className={`cursor-pointer border-b ${current?.id === run.id ? 'bg-muted' : ''}`}
                  onClick={() => setSelected(run.id)}
                >
                  <td className="py-1 pr-2">{when(run.created_at)}</td>
                  <td className="py-1 pr-2 font-medium">
                    <span data-testid="eval-mean">{pct(run.mean_score)}</span>
                    {run.mean_score_legacy !== null && (
                      <span
                        className="ml-1 text-xs font-normal text-muted-foreground"
                        data-testid="eval-mean-legacy"
                      >
                        legacy {pct(run.mean_score_legacy)}
                      </span>
                    )}
                  </td>
                  <td className="py-1 pr-2" data-testid="eval-retrieval-recall">
                    {run.retrieval_recall == null ? '—' : pct(run.retrieval_recall)}
                  </td>
                  <td className="py-1 pr-2" data-testid="eval-budget-survival">
                    {run.budget_survival_recall == null ? '—' : pct(run.budget_survival_recall)}
                  </td>
                  <td className="py-1 pr-2">
                    <Delta value={run.mean_delta} />
                  </td>
                  <td className="py-1 pr-2">{run.graph_version}</td>
                  <td className="py-1">{run.results.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {current && (
        <section className="space-y-2">
          <h2 className="text-lg font-semibold">Run of {when(current.created_at)}</h2>
          <DepartmentScores run={current} />
          <RunTable run={current} />
        </section>
      )}

      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-semibold">Questions ({visible.length})</h2>
          {retiredCount > 0 && (
            <button
              type="button"
              className="text-sm underline"
              onClick={() => setShowRetired((value) => !value)}
            >
              {showRetired ? 'Hide' : 'Show'} retired questions ({retiredCount})
            </button>
          )}
        </div>
        <ul className="space-y-2 text-sm">
          {visible.map((item) => (
            <li
              key={item.id}
              className={`rounded border p-3 ${item.retired_at ? 'opacity-60' : ''}`}
              data-testid="eval-question"
              data-question-id={item.id}
              data-status={item.retired_at ? 'retired' : item.approved_at ? 'approved' : 'draft'}
            >
              <div className="flex items-start justify-between gap-2">
                <span className="font-medium">{item.question}</span>
                {(isAdmin || mine.has(item.id)) && (
                  <span className="flex shrink-0 items-center gap-2">
                    {mine.has(item.id) && !item.approved_at && !item.retired_at && (
                      <button
                        type="button"
                        className="text-xs text-green-700 underline"
                        data-testid="question-approve"
                        onClick={() => approve(item.id)}
                      >
                        Approve
                      </button>
                    )}
                    {(mine.has(item.id) || !item.approved_at) && (
                      <button
                        type="button"
                        className="text-xs underline"
                        data-testid="question-edit"
                        onClick={() => setEditing(editing === item.id ? null : item.id)}
                      >
                        Edit
                      </button>
                    )}
                    {mine.has(item.id) && !item.retired_at && (
                      <button
                        type="button"
                        className="text-xs text-red-700 underline"
                        data-testid="question-retire"
                        onClick={() => retire(item.id)}
                      >
                        Retire
                      </button>
                    )}
                    {!item.approved_at && !item.retired_at && (
                      <button
                        type="button"
                        className="text-xs text-red-700 underline"
                        onClick={() => remove(item.id)}
                      >
                        Remove
                      </button>
                    )}
                  </span>
                )}
              </div>
              <QuestionStatus item={item} />
              <QuestionRouting
                item={item}
                adminRouting={isAdmin ? approvers : null}
                assignedDraft={mine.has(item.id) && !item.approved_at && !item.retired_at}
              />
              <div className="text-xs text-muted-foreground" data-testid="question-department">
                {item.function_id
                  ? `${deptName(item.function_id)}${item.division ? ` / ${item.division}` : ''}${
                      isAdmin || mine.has(item.id) || hasApprover(item.function_id)
                        ? ''
                        : ' — no approver set'
                    }`
                  : 'No department — split into one question per department before approval'}
              </div>
              {isAdmin && item.recommendation && (
                <div
                  className="mt-1 rounded bg-muted px-2 py-1 text-xs"
                  data-testid="question-recommendation"
                >
                  Recommended: {item.recommendation}
                </div>
              )}
              {item.abstention && (
                <div
                  className="mt-1 rounded bg-muted px-2 py-1 text-xs italic"
                  data-testid="question-abstention"
                >
                  The documents do not say — the correct answer admits ignorance.
                </div>
              )}
              {editing === item.id && (isAdmin || mine.has(item.id)) ? (
                <QuestionEditForm
                  item={item}
                  departments={departments}
                  onSaved={() => {
                    setEditing(null);
                    load();
                  }}
                  onCancel={() => setEditing(null)}
                />
              ) : (
                <>
                  <div className="mt-1 text-xs font-medium">Points a good answer must contain:</div>
                  <ul className="list-disc pl-5 text-xs">
                    {item.expected_points.map((point) => (
                      <li key={point}>{point}</li>
                    ))}
                  </ul>
                  {item.expected_source_titles.length > 0 && (
                    <div className="text-xs text-muted-foreground">
                      Sources: {item.expected_source_titles.join(', ')}
                    </div>
                  )}
                </>
              )}
            </li>
          ))}
        </ul>
        {isAdmin && <QuestionForm onAdded={load} departments={departments} />}
      </section>
    </main>
  );
}
