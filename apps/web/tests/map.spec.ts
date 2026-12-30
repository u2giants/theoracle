// Company Map page and source viewer (plan step 10 done-when).
// Opens the map, clicks the licensing community, clicks the Jessica node on
// the graph canvas, clicks a quote and lands on the transcript source with the
// quoted chunk highlighted. Screenshots go to tests/__screenshots__/map/.
import { expect, test, type BrowserContext, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { e2eEnv, SEED_FILE, WEB_DIR } from './map/env';

type Seed = {
  transcript_id: string;
  jessica_id: string;
  jessica_name: string;
  licensing_function_id: string;
  licensing_community_id: string;
  licensing_process_id: string;
  licensing_process_name: string;
  eval_first_mean: number;
  eval_mean: number;
  interview_open: string;
  interview_answer: string;
  rec_licensing: string;
  rec_small: string;
  zh_entity_description: string;
  zh_community_title: string;
  zh_community_summary: string;
  contradiction_summary: string;
  decision_title: string;
  decision_quote: string;
  proactive_summary: string;
  contradiction_timeline_summary: string;
  contradiction_entity_id: string;
  restricted_source_id: string;
  flow_id: string;
};

const SHOTS = resolve(WEB_DIR, 'tests', '__screenshots__', 'map');

function seed(): Seed {
  return JSON.parse(readFileSync(SEED_FILE, 'utf8')) as Seed;
}

async function signIn(context: BrowserContext): Promise<void> {
  const session = {
    access_token: e2eEnv.accessToken,
    token_type: 'bearer',
    expires_in: 3600 * 24 * 365,
    expires_at: Math.floor(Date.now() / 1000) + 3600 * 24 * 365,
    refresh_token: 'map-e2e-refresh-token',
    user: { id: e2eEnv.authUserId, aud: 'authenticated', email: 'map-e2e@test.invalid' },
  };
  const value = `base64-${Buffer.from(JSON.stringify(session)).toString('base64url')}`;
  await context.addCookies([
    {
      name: 'sb-localhost-auth-token',
      value,
      domain: 'localhost',
      path: '/',
      httpOnly: false,
      secure: false,
      sameSite: 'Lax',
    },
  ]);
}

async function signInAsRestricted(context: BrowserContext): Promise<void> {
  const session = {
    access_token: e2eEnv.restrictedAccessToken,
    token_type: 'bearer',
    expires_in: 3600 * 24 * 365,
    expires_at: Math.floor(Date.now() / 1000) + 3600 * 24 * 365,
    refresh_token: 'map-e2e-restricted-refresh-token',
    user: { id: e2eEnv.restrictedAuthUserId, aud: 'authenticated', email: 'map-e2e-restricted@test.invalid' },
  };
  const value = `base64-${Buffer.from(JSON.stringify(session)).toString('base64url')}`;
  await context.addCookies([{
    name: 'sb-localhost-auth-token', value, domain: 'localhost', path: '/',
    httpOnly: false, secure: false, sameSite: 'Lax',
  }]);
}

async function nodePosition(page: Page, entityId: string): Promise<[number, number] | null> {
  const raw =
    (await page.getByTestId('community-graph').getAttribute('data-node-positions')) ?? '{}';
  return (JSON.parse(raw) as Record<string, [number, number]>)[entityId] ?? null;
}

async function clickGraphNode(page: Page, entityId: string): Promise<void> {
  // The dev server may hot-reload while screenshots are written, which
  // restarts the layout; wait until the node's position holds still.
  let settled: [number, number] | null = null;
  await expect
    .poll(
      async () => {
        const first = await nodePosition(page, entityId);
        await page.waitForTimeout(750);
        const second = await nodePosition(page, entityId);
        settled =
          first && second && first[0] === second[0] && first[1] === second[1] ? second : null;
        return settled !== null;
      },
      { timeout: 45_000 },
    )
    .toBe(true);
  const [x, y] = settled as unknown as [number, number];
  const canvas = page.locator('[data-testid="community-graph"] canvas').first();
  const box = await canvas.boundingBox();
  if (!box) throw new Error('graph canvas has no box');
  // Hover first: the graph picks the node under the pointer on its next
  // frame, then the click selects it (what a person's mouse does too).
  await page.mouse.move(box.x + x, box.y + y);
  await page.waitForTimeout(400);
  await page.mouse.click(box.x + x, box.y + y);
}

test('a sign-in link keeps the page and section it names (#1838)', async ({ page, context }) => {
  const wanted = '/map/ask?tab=recent#results';
  await page.goto(wanted);
  const signInUrl = `/?${new URLSearchParams({ next: '/map/ask?tab=recent' })}#results`;
  await expect(page).toHaveURL(signInUrl);

  // The emailed link must come back to the section, which only the browser knows.
  let returnTo = '';
  await page.route('**/auth/v1/otp**', async (route) => {
    returnTo = new URL(route.request().url()).searchParams.get('redirect_to') ?? '';
    await route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
  });
  await page.getByPlaceholder('you@popcreations.com').fill('someone@test.invalid');
  await page.getByRole('button', { name: 'Email me a magic link' }).click();
  await expect(page.getByText('A sign-in link has been sent to')).toBeVisible();
  expect(new URL(returnTo).searchParams.get('next')).toBe(wanted);

  // Sign-in finished in another tab: this one goes where its link pointed.
  await signIn(context);
  await page.goto('/map');
  await page.goto(signInUrl);
  await expect(page).toHaveURL(wanted);
  await page.goto(`/?${new URLSearchParams({ next: 'https://example.test/map' })}`);
  await expect(page).toHaveURL('/map');
});

test('map → licensing community → Jessica → quote → highlighted transcript chunk', async ({
  page,
  context,
}) => {
  const ids = seed();
  await signIn(context);

  await page.goto('/map');
  const card = page.locator(
    `[data-testid="function-card"][data-function-id="${ids.licensing_function_id}"]`,
  );
  await expect(card).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId('top-issues').locator('li').first()).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '01-map-home.png'), fullPage: true });

  // Repair C5: the card opens the function page; its report heading is the
  // level-1 community title (the function name).
  await card.click();
  await expect(page).toHaveURL(new RegExp('/map/function/licensing'));
  await expect(page.getByTestId('community-title')).toHaveText('Licensing approval');
  await expect(page.getByTestId('finding').first()).toBeVisible();
  await expect(page.getByTestId('stance-badge').first()).toBeVisible();
  await expect(page.getByTestId('source-chip').first()).toBeVisible();
  await expect(page.locator('[data-testid="community-graph"] canvas').first()).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '02-licensing-community.png'), fullPage: true });

  await clickGraphNode(page, ids.jessica_id);
  const drawer = page.getByTestId('entity-drawer');
  await expect(drawer).toBeVisible();
  await expect(drawer.getByTestId('entity-name')).toHaveText(ids.jessica_name);
  await page.screenshot({ path: resolve(SHOTS, '03-jessica-drawer.png') });

  const quote = drawer.locator(
    `[data-testid="entity-quote"][data-source-id="${ids.transcript_id}"]`,
  );
  await expect(quote.first()).toBeVisible();
  const chunkId = await quote.first().getAttribute('data-chunk-id');
  expect(chunkId).toBeTruthy();
  await quote.first().click();

  await expect(page).toHaveURL(new RegExp(`/map/source/${ids.transcript_id}\\?chunk=${chunkId}`));
  await expect(page.getByTestId('source-title')).toContainText('teams-approval');
  const highlighted = page.locator(`[data-testid="source-chunk"][data-chunk-id="${chunkId}"]`);
  await expect(highlighted).toHaveAttribute('data-highlighted', 'true');
  await expect(highlighted).toBeInViewport();
  await expect(page.locator('[data-testid="source-chunk"][data-highlighted="true"]')).toHaveCount(
    1,
  );
  await page.screenshot({ path: resolve(SHOTS, '04-transcript-highlighted.png') });
});

// Plan step 11 done-when: the eval page shows a run on the fixture corpus.
test('eval page shows runs, the per-question table and the change since last run', async ({
  page,
  context,
}) => {
  const ids = seed();
  await signIn(context);
  await page.goto('/map/eval');
  const runs = page.getByTestId('eval-runs');
  await expect(runs).toBeVisible({ timeout: 60_000 });
  await expect(runs.locator('tbody tr')).toHaveCount(2);
  const pct = (value: number) => `${Math.round(value * 100)}%`;
  await expect(page.getByTestId('eval-mean').first()).toHaveText(pct(ids.eval_mean));
  await expect(page.getByTestId('eval-mean').nth(1)).toHaveText(pct(ids.eval_first_mean));
  const results = page.getByTestId('eval-results');
  await expect(results.locator('tbody tr')).toHaveCount(14);
  await expect(results).toContainText('Where does licensing approval stall and why?');
  await expect(page.getByTestId('eval-form')).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '05-eval-page.png'), fullPage: true });
});

// Plan step 12: the admin open-question page shows the queue, history, the
// reachable people with a pause switch, and the global switch.
test('open-question page shows queue, history and per-person pause', async ({ page, context }) => {
  const ids = seed();
  await signIn(context);
  await page.goto('/map/questions');
  const open = page.getByTestId('open-questions');
  await expect(open).toBeVisible({ timeout: 60_000 });
  await expect(open).toContainText(ids.interview_open);
  await expect(open).toContainText('nobody reachable yet');
  await expect(page.getByTestId('question-history')).toContainText(ids.interview_answer);
  await expect(page.getByTestId('interview-switch')).toContainText('Teams interviews: off');
  const people = page.getByTestId('interview-employees');
  await expect(people).toContainText('Map Test Admin');
  await page.screenshot({ path: resolve(SHOTS, '06-questions-page.png'), fullPage: true });
  await people.getByRole('button', { name: 'Pause' }).click();
  await expect(people.getByRole('button', { name: 'Resume' })).toBeVisible();
  await people.getByRole('button', { name: 'Resume' }).click();
  await expect(people.getByRole('button', { name: 'Pause' })).toBeVisible();
});

// Plan step 13: cards sorted by distinct sources; admin status buttons;
// Rejected hides the card.
test('recommendations page sorts by sources and hides rejected cards', async ({
  page,
  context,
}) => {
  const ids = seed();
  await signIn(context);
  await page.goto('/map/recommendations');
  const cards = page.getByTestId('recommendation');
  await expect(cards).toHaveCount(2, { timeout: 60_000 });
  await expect(cards.first()).toContainText(ids.rec_licensing);
  await expect(cards.first()).toContainText('The data is incomplete');
  await expect(cards.first().getByTestId('recommendation-options')).toContainText('No change');
  await page.screenshot({ path: resolve(SHOTS, '07-recommendations-page.png'), fullPage: true });
  const first = cards.first();
  await first.getByLabel('Owner').fill('Licensing Manager');
  await first.getByLabel('Why').fill('One approver holds everything up');
  await first.getByRole('button', { name: 'Accept' }).click();
  await expect(first.getByTestId('recommendation-status')).toContainText('accepted');
  await expect(first.getByTestId('recommendation-decision')).toContainText(
    'Owner: Licensing Manager · One approver holds everything up',
  );
  await first.getByRole('button', { name: 'Done' }).click();
  await expect(first.getByTestId('recommendation-checks')).toContainText('After 90 days');
  await page.screenshot({ path: resolve(SHOTS, '38-recommendation-done.png'), fullPage: true });
  await cards.nth(1).getByRole('button', { name: 'Reject' }).click();
  await expect(cards).toHaveCount(1);
  await expect(page.getByTestId('recommendations')).not.toContainText(ids.rec_small);
});

// Issue #255 review gate: the admin marks an entity and a relation wrong with
// notes, the flags survive a reload, and the review page lists and resolves them.
test('admin marks entity and relation wrong and resolves them on the review page', async ({
  page,
  context,
}) => {
  const ids = seed();
  await signIn(context);

  await page.goto(`/map/entity/${ids.jessica_id}`);
  await expect(page.getByTestId('entity-panel')).toBeVisible({ timeout: 60_000 });

  const entityFlag = page.locator('[data-testid="mark-wrong"][data-item-type="entity"]');
  await entityFlag.getByTestId('mark-wrong-button').click();
  await entityFlag.getByTestId('mark-wrong-note').fill('Wrong person on this account');
  await entityFlag.getByTestId('mark-wrong-save').click();
  await expect(entityFlag.getByTestId('mark-wrong-flagged')).toContainText(
    'Wrong person on this account',
  );

  const relationFlag = page
    .locator('[data-testid="mark-wrong"][data-item-type="relation"]')
    .first();
  await relationFlag.getByTestId('mark-wrong-button').click();
  await relationFlag.getByTestId('mark-wrong-note').fill('This hand-off is made up');
  await relationFlag.getByTestId('mark-wrong-save').click();
  await expect(relationFlag.getByTestId('mark-wrong-flagged')).toContainText(
    'This hand-off is made up',
  );

  await page.reload();
  await expect(page.getByTestId('entity-panel')).toBeVisible({ timeout: 60_000 });
  await expect(
    page
      .locator('[data-testid="mark-wrong"][data-item-type="entity"]')
      .getByTestId('mark-wrong-flagged'),
  ).toContainText('Wrong person on this account');
  await expect(
    page
      .locator('[data-testid="mark-wrong"][data-item-type="relation"]')
      .first()
      .getByTestId('mark-wrong-flagged'),
  ).toContainText('This hand-off is made up');
  await page.screenshot({ path: resolve(SHOTS, '08-entity-flagged.png'), fullPage: true });

  await page.goto(`/map/community/${ids.licensing_community_id}`);
  await expect(page.getByTestId('community-title')).toBeVisible({ timeout: 60_000 });
  await expect(
    page.locator('[data-testid="mark-wrong"][data-item-type="community"]'),
  ).toBeVisible();
  await page.locator('details[data-testid="graph-links"] summary').click();
  await page.getByTestId('graph-link').first().click();
  const detail = page.getByTestId('relation-detail');
  await expect(detail).toBeVisible();
  await expect(
    detail.locator('[data-testid="mark-wrong"][data-item-type="relation"]'),
  ).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '09-relation-detail.png'), fullPage: true });

  await page.goto('/map/review');
  const rows = page.getByTestId('review-flag');
  await expect(rows).toHaveCount(2, { timeout: 60_000 });
  await expect(
    page.getByTestId('review-note').filter({ hasText: 'Wrong person on this account' }),
  ).toBeVisible();
  await expect(
    page.getByTestId('review-note').filter({ hasText: 'This hand-off is made up' }),
  ).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '10-review-flags.png'), fullPage: true });

  // G1: resolve requires choosing an action first, then the write creates a
  // correction keyed by content.
  await expect(
    rows.filter({ hasText: 'Wrong person on this account' }).getByTestId('review-resolve'),
  ).toBeDisabled();
  await rows
    .filter({ hasText: 'Wrong person on this account' })
    .getByTestId('review-action')
    .selectOption('reject');
  await page.screenshot({ path: resolve(SHOTS, '18-review-resolve-action.png'), fullPage: true });
  await rows
    .filter({ hasText: 'Wrong person on this account' })
    .getByTestId('review-resolve')
    .click();
  await expect(rows).toHaveCount(1);
  await expect(page.getByTestId('review-note')).toContainText('This hand-off is made up');
  await page.screenshot({ path: resolve(SHOTS, '11-review-resolved.png'), fullPage: true });
});

// Issue #597: the mark-as-wrong control is open to every logged-in employee
// so department people can review the Map; the employee stays non-admin here
// and still creates a flag (the admin-only review page is not visited).
async function setE2eEmployeeAdmin(admin: boolean): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const script =
    "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
    `conn.execute("UPDATE public.employees SET is_admin = ${admin} ` +
    `WHERE id = '00000000-0000-4000-8000-0000000000e1'"); conn.commit(); conn.close()`;
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: {
      ...process.env,
      DATABASE_URL: e2eEnv.databaseUrl,
      FALKORDB_URL: e2eEnv.falkordbUrl,
    },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('non-admin employee can mark a community wrong', async ({ page, context }) => {
  const ids = seed();
  await setE2eEmployeeAdmin(false);
  try {
    await signIn(context);
    await page.goto(`/map/community/${ids.licensing_community_id}`);
    await expect(page.getByTestId('community-title')).toBeVisible({ timeout: 60_000 });

    const communityFlag = page.locator('[data-testid="mark-wrong"][data-item-type="community"]');
    await expect(communityFlag.getByTestId('mark-wrong-button')).toBeVisible();
    await communityFlag.getByTestId('mark-wrong-button').click();
    await communityFlag.getByTestId('mark-wrong-note').fill('Not our department any more');
    await communityFlag.getByTestId('mark-wrong-save').click();
    await expect(communityFlag.getByTestId('mark-wrong-flagged')).toContainText(
      'Not our department any more',
    );
    await page.screenshot({
      path: resolve(SHOTS, '22-nonadmin-community-flag.png'),
      fullPage: true,
    });
  } finally {
    await setE2eEmployeeAdmin(true);
  }
});

test('zh locale shows translations and keeps chrome English', async ({ page, context }) => {
  const ids = seed();
  await signIn(context);

  // The admin Language dropdown puts this employee in the China group.
  await page.goto('/admin/employees');
  const localeSelect = page.locator('select[name="locale"]').first();
  await expect(localeSelect).toBeVisible({ timeout: 60_000 });
  await localeSelect.selectOption('zh-CN');
  // The form submits on change; wait for the server action to confirm.
  await expect(page.getByText('Saved.').first()).toBeVisible({ timeout: 30_000 });

  await page.goto(`/map/community/${ids.licensing_community_id}`);
  await expect(page.getByTestId('community-title')).toHaveText(ids.zh_community_title, {
    timeout: 60_000,
  });
  await expect(page.getByText(ids.zh_community_summary)).toBeVisible();
  // Chrome stays English.
  await expect(page.getByText('← Company Map')).toBeVisible();
  await expect(page.getByText('Findings')).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '12-zh-community.png'), fullPage: true });

  await page.goto(`/map/entity/${ids.jessica_id}`);
  await expect(page.getByText(ids.zh_entity_description)).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText('← Company Map')).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '13-zh-entity.png'), fullPage: true });

  // Back to English for any later run sharing the database.
  await page.goto('/admin/employees');
  await page.locator('select[name="locale"]').first().selectOption('en');
  await expect(page.getByText('Saved.').first()).toBeVisible({ timeout: 30_000 });
});

// Repair plan B1: the owner-approved question set. Admin sees a draft
// question with its recommendation, approves it, and the question now counts
// toward the eval bar; the abstention draft keeps its badge and its draft
// status. Times shown to humans are New York (EST/EDT).
test('admin approves a draft eval question and it counts', async ({ page, context }) => {
  await signIn(context);
  await page.goto('/map/eval');
  const draft = page
    .getByTestId('eval-question')
    .filter({ hasText: 'How long does the internal artwork review take in the procedure?' });
  await expect(draft).toHaveCount(1, { timeout: 60_000 });
  await expect(draft).toHaveAttribute('data-status', 'draft');
  await expect(draft.getByTestId('question-status')).toContainText(
    'does not count toward the eval bar yet',
  );
  await expect(draft.getByTestId('question-recommendation')).toContainText('Approve as written.');
  await page.screenshot({ path: resolve(SHOTS, '14-eval-draft-question.png'), fullPage: true });

  await draft.getByTestId('question-approve').click();
  await expect(draft).toHaveAttribute('data-status', 'approved');
  await expect(draft.getByTestId('question-status')).toContainText('EST');
  await expect(draft.getByTestId('question-status')).toContainText('counts toward the eval bar');
  await expect(draft.getByTestId('question-approve')).toHaveCount(0);

  const abstention = page
    .getByTestId('eval-question')
    .filter({ hasText: 'How many artwork reviews did the licensing team complete last quarter?' });
  await expect(abstention).toHaveCount(1);
  await expect(abstention).toHaveAttribute('data-status', 'draft');
  await expect(abstention.getByTestId('question-abstention')).toContainText(
    'The documents do not say',
  );
  await page.screenshot({ path: resolve(SHOTS, '15-eval-approved-question.png'), fullPage: true });

  // #768 Step 5.5: the approver table lists every department, its default
  // approver, and "no approver set" where none is configured.
  const approvers = page.getByTestId('eval-approvers');
  await expect(approvers).toBeVisible();
  await expect(approvers.getByTestId('approver-row').first()).toBeVisible();
  await expect(approvers).toContainText('Map Test Admin');
  await approvers.scrollIntoViewIfNeeded();
  await approvers.screenshot({ path: resolve(SHOTS, '15b-eval-approvers.png') });
});

test('saving a default approver updates question routing without reloading the page', async ({
  page,
  context,
}) => {
  await signIn(context);
  const functionId = seed().licensing_function_id;
  const employees = [
    { id: 'first', name: 'First approver' },
    { id: 'second', name: 'Second approver' },
  ] as const;
  let employeeId = employees[0].id;
  await page.route('**/api/brain/eval/approvers', async (route) => {
    if (route.request().method() === 'PUT') {
      employeeId = route.request().postDataJSON().rows[0].employee_id;
      await route.fulfill({ json: { ok: true } });
      return;
    }
    await route.fulfill({
      json: {
        departments: [
          {
            function_id: functionId,
            key: 'licensing',
            name: 'Licensing',
            approvers: [{ division: null, employee_id: employeeId, is_default: true }],
          },
        ],
        employees,
      },
    });
  });
  await page.goto('/map/eval');
  const question = page
    .getByTestId('eval-question')
    .filter({ hasText: 'How long does the internal artwork review take in the procedure?' });
  const routing = question.getByTestId('question-send-to');
  await expect(routing).toHaveText('Goes to: First approver');
  const row = page.getByTestId('approver-row');
  await row.getByRole('button', { name: 'Edit' }).click();
  await row.getByRole('combobox').selectOption('second');
  await row.getByRole('button', { name: 'Save' }).click();
  await expect(row).toContainText('Second approver');
  await expect(routing).toHaveText('Goes to: Second approver');
});

// Repair plan B4: the admin health panel on /map/sources surfaces a seeded
// failed job with its error text (nothing falls back silently).
const B4_SEED_ERROR = 'B4 seeded failure: provider returned 503';

async function b4SeedFailedJob(seed: boolean): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const script = seed
    ? "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      'conn.execute("DELETE FROM cmap.job WHERE error LIKE \'B4 seeded%\'"); ' +
      `conn.execute("INSERT INTO cmap.job (kind, payload, state, attempts, error) VALUES ` +
      `('read_source', '{\\"source_id\\": \\"99999999-9999-4999-8999-999999999999\\"}'::jsonb, ` +
      `'failed', 3, '${B4_SEED_ERROR}')"); conn.commit(); conn.close()`
    : "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      'conn.execute("DELETE FROM cmap.job WHERE error LIKE \'B4 seeded%\'"); ' +
      'conn.commit(); conn.close()';
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: {
      ...process.env,
      DATABASE_URL: e2eEnv.databaseUrl,
      FALKORDB_URL: e2eEnv.falkordbUrl,
    },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('health panel shows the seeded failed job with its error text', async ({ page, context }) => {
  await b4SeedFailedJob(true);
  try {
    await signIn(context);
    await page.goto('/map/sources');
    const panel = page.getByTestId('health-panel');
    await expect(panel).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId('health-sources-by-state')).toBeVisible();
    await expect(page.getByTestId('health-last-build')).toBeVisible();
    await expect(page.getByTestId('health-spend-today')).toBeVisible();
    const failedJob = page.getByTestId('health-job').filter({ hasText: B4_SEED_ERROR });
    await expect(failedJob).toHaveCount(1);
    await expect(failedJob.getByTestId('health-job-error')).toHaveText(B4_SEED_ERROR);
    await expect(page.getByTestId('health-failed-extractions')).toBeVisible();
    await page.screenshot({ path: resolve(SHOTS, '14-health-panel.png'), fullPage: true });
  } finally {
    await b4SeedFailedJob(false);
  }
});

// #768 Step 1.3: a seeded auth_expired connector appears on /map/sources with
// its recorded error and a Resume/Pause control.
const S13_SEED_ERROR = 'HTTP 401 auth expired (Step 1.3 seed)';

async function s13SeedConnector(seed: boolean): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const sql = seed
    ? "UPDATE cmap.connector_state SET status = 'auth_expired', " +
      "watermark_at = now() - interval '2 hours', consecutive_failures = 3, " +
      `last_error = '${S13_SEED_ERROR}' WHERE origin = 'email'`
    : "UPDATE cmap.connector_state SET status = 'healthy', watermark_at = NULL, " +
      "consecutive_failures = 0, last_error = NULL WHERE origin = 'email'";
  const script =
    "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
    `conn.execute("${sql}"); conn.commit(); conn.close()`;
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: {
      ...process.env,
      DATABASE_URL: e2eEnv.databaseUrl,
      FALKORDB_URL: e2eEnv.falkordbUrl,
    },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('health panel shows the seeded auth_expired connector', async ({ page, context }) => {
  await s13SeedConnector(true);
  try {
    await signIn(context);
    await page.goto('/map/sources');
    await expect(page.getByTestId('health-panel')).toBeVisible({ timeout: 60_000 });
    const email = page.locator('[data-testid="health-connector"][data-origin="email"]');
    await expect(email).toHaveAttribute('data-status', 'auth_expired');
    await expect(email.getByTestId('health-connector-error')).toContainText(S13_SEED_ERROR);
    await expect(email.getByRole('button', { name: 'Pause' })).toBeVisible();
    await expect(page.getByTestId('health-connector')).toHaveCount(3);
    await expect(page.getByTestId('health-roster')).toBeVisible();
    await page.getByTestId('health-connectors').screenshot({
      path: resolve(SHOTS, '23-health-connectors.png'),
    });
  } finally {
    await s13SeedConnector(false);
  }
});

// Repair plan C1: the curated business-function list. The page renders the
// 13 seeded functions with their aliases and the admin rename/merge/add/
// retire controls. Times shown to humans are New York (EST/EDT); this page
// shows none.
test('functions page renders the curated function list', async ({ page, context }) => {
  await signIn(context);
  await page.goto('/map/functions');
  const rows = page.getByTestId('function-row');
  await expect(rows).toHaveCount(13, { timeout: 60_000 });
  const sales = rows.filter({
    has: page.getByTestId('function-key').filter({ hasText: 'sales-customer-accounts' }),
  });
  await expect(sales.getByTestId('function-name')).toHaveText('Sales & Customer Accounts');
  await expect(sales.getByTestId('function-aliases')).toContainText('Sales Team');
  const licensing = rows.filter({
    has: page.getByTestId('function-key').filter({ hasText: /^licensing$/ }),
  });
  await expect(licensing.getByTestId('function-aliases')).toContainText('Licensing Team');
  await expect(
    rows
      .filter({ has: page.getByTestId('function-key').filter({ hasText: 'sampling' }) })
      .getByTestId('function-name'),
  ).toHaveText('Sampling');
  // Admin (the e2e employee) sees the edit, merge, retire and add controls.
  await expect(page.getByTestId('function-edit')).toHaveCount(13);
  await expect(page.getByTestId('function-retire')).toHaveCount(13);
  await expect(page.getByTestId('function-merge-submit')).toHaveCount(13);
  await expect(page.getByTestId('functions-add-form')).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '16-functions-list.png'), fullPage: true });
});

// Repair plan D1: the source page shows the effective date and where it
// came from. The seeded transcript is the teams-approval-2026-03-14 meeting.
test('source page shows the effective date and its origin', async ({ page, context }) => {
  const ids = seed();
  await signIn(context);
  await page.goto(`/map/source/${ids.transcript_id}`);
  const date = page.getByTestId('source-date');
  await expect(date).toBeVisible({ timeout: 60_000 });
  await expect(date).toContainText('effective 2026-03-14');
  await expect(date).toContainText('meeting start');
  await page.screenshot({ path: resolve(SHOTS, '17-source-date.png') });
});

// Repair plan C2: the function assignment control on the source and entity
// pages. Seeded rows show weight and origin (auto = the assignment job,
// admin = set here and never overwritten by a re-run — the re-run contract is
// proven in apps/brain/tests/test_functions.py). Times shown to humans are
// New York (EST/EDT); this control shows none.
async function c2SeedAssignments(assign: boolean): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const { jessica_id, transcript_id } = seed();
  const wipe =
    `conn.execute("DELETE FROM cmap.source_function WHERE source_id = '${transcript_id}'"); ` +
    `conn.execute("DELETE FROM cmap.entity_function WHERE entity_id = '${jessica_id}'"); `;
  const script = assign
    ? "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      wipe +
      `conn.execute("INSERT INTO cmap.source_function (source_id, function_id, weight, origin) ` +
      `SELECT '${transcript_id}', id, 0.8, 'auto' FROM cmap.function WHERE key = 'licensing'"); ` +
      `conn.execute("INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) ` +
      `SELECT '${jessica_id}', id, 0.9, 'admin' FROM cmap.function WHERE key = 'licensing'"); ` +
      `conn.execute("INSERT INTO cmap.entity_function (entity_id, function_id, weight, origin) ` +
      `SELECT '${jessica_id}', id, 0.4, 'auto' FROM cmap.function WHERE key = 'sampling'"); ` +
      'conn.commit(); conn.close()'
    : "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      wipe +
      'conn.commit(); conn.close()';
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: {
      ...process.env,
      DATABASE_URL: e2eEnv.databaseUrl,
      FALKORDB_URL: e2eEnv.falkordbUrl,
    },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('entity and source pages show function assignments and the admin sets one', async ({
  page,
  context,
}) => {
  await c2SeedAssignments(true);
  try {
    await signIn(context);
    const { jessica_id, transcript_id } = seed();
    await page.goto(`/map/entity/${jessica_id}`);
    const control = page.getByTestId('function-assign');
    await expect(control).toBeVisible({ timeout: 60_000 });
    const licensingRow = control
      .getByTestId('function-assign-row')
      .filter({ hasText: 'Licensing' });
    await expect(licensingRow).toHaveCount(1);
    await expect(licensingRow.getByTestId('function-assign-origin')).toHaveText('admin');
    const samplingRow = control.getByTestId('function-assign-row').filter({ hasText: 'Sampling' });
    await expect(samplingRow).toHaveCount(1);
    await expect(samplingRow.getByTestId('function-assign-origin')).toHaveText('auto');

    const designOption = control
      .getByTestId('function-assign-option')
      .filter({ hasText: 'Product Design & Development' });
    await designOption.getByTestId('function-assign-check').check();
    await designOption.getByTestId('function-assign-weight').fill('0.6');
    await control.getByTestId('function-assign-save').click();
    await expect(control.getByTestId('function-assign-message')).toHaveText('Saved.');
    const designRow = control
      .getByTestId('function-assign-row')
      .filter({ hasText: 'Product Design & Development' });
    await expect(designRow).toHaveCount(1);
    await expect(designRow.getByTestId('function-assign-origin')).toHaveText('admin');
    await expect(licensingRow).toHaveCount(1); // the seeded admin row survived the save
    await page.screenshot({ path: resolve(SHOTS, '17-function-assignment.png'), fullPage: true });

    await page.goto(`/map/source/${transcript_id}`);
    const sourceControl = page.getByTestId('function-assign');
    await expect(sourceControl).toBeVisible({ timeout: 60_000 });
    await expect(
      sourceControl.getByTestId('function-assign-row').filter({ hasText: 'Licensing' }),
    ).toHaveCount(1);
  } finally {
    await c2SeedAssignments(false);
  }
});

// Repair plan D2: source supersession on the sources page. A proposed
// "newer version of X" (cmap.source_version row with decided_at NULL) shows
// with a one-click confirm; confirming stamps it decided and the row then
// shows its supersession state. Times shown to humans are New York
// (EST/EDT); this page shows none.
const D2_OLD_ID = '00000000-0000-4000-8000-0000000000d1';
const D2_NEW_ID = '00000000-0000-4000-8000-0000000000d2';

async function d2SeedVersions(seed: boolean): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const wipe = `conn.execute("DELETE FROM cmap.source WHERE id IN ('${D2_OLD_ID}', '${D2_NEW_ID}')"); `;
  const script = seed
    ? "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      wipe +
      `conn.execute("INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, ` +
      `effective_date, date_origin) VALUES ('${D2_OLD_ID}', 'text', 'Widget Policy (D2)', ` +
      `'test/d2-old.txt', 'd2-e2e-old-sha', 10, '2025-01-15', 'admin'), ('${D2_NEW_ID}', 'text', ` +
      `'Widget Policy (D2)', 'test/d2-new.txt', 'd2-e2e-new-sha', 11, '2025-06-01', 'admin')"); ` +
      `conn.execute("INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, ` +
      `decided_at) VALUES ('${D2_NEW_ID}', '${D2_OLD_ID}', 'auto_similarity', NULL)"); ` +
      'conn.commit(); conn.close()'
    : "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      wipe +
      'conn.commit(); conn.close()';
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: {
      ...process.env,
      DATABASE_URL: e2eEnv.databaseUrl,
      FALKORDB_URL: e2eEnv.falkordbUrl,
    },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('sources page shows a newer-version proposal and the one-click confirm', async ({
  page,
  context,
}) => {
  await d2SeedVersions(true);
  try {
    await signIn(context);
    await page.goto('/map/sources');
    const proposal = page
      .getByTestId('source-version')
      .filter({ hasText: 'Newer version proposed' });
    await expect(proposal).toHaveCount(1, { timeout: 60_000 });
    await expect(proposal).toContainText('Widget Policy (D2)');
    await proposal.getByTestId('source-version-confirm').click();
    // Filter to this test's documents: other seeds (e.g. the #768 decisions
    // policy pair) also carry a decided version.
    const decided = page
      .getByTestId('source-version')
      .filter({ hasText: 'Superseded by' })
      .filter({ hasText: 'Widget Policy (D2)' });
    await expect(decided).toHaveCount(1, { timeout: 60_000 });
    await expect(
      page
        .getByTestId('source-supersedes')
        .filter({ hasText: 'Supersedes' })
        .filter({ hasText: 'Widget Policy (D2)' }),
    ).toHaveCount(1);
    await page.screenshot({ path: resolve(SHOTS, '19-source-versions.png'), fullPage: true });
  } finally {
    await d2SeedVersions(false);
  }
});

// Repair plan G2: the admin merge flow on the entity page. Two throwaway
// Person entities are seeded straight into the e2e database; the admin merges
// one into the other through the entity picker, and the destination then
// shows the moved mention. Times shown to humans are New York (EST/EDT);
// this flow shows none.
const G2_SRC_ID = '00000000-0000-4000-8000-0000000000f3';
const G2_CHUNK_ID = '00000000-0000-4000-8000-0000000000f4';
const G2_A_ID = '00000000-0000-4000-8000-0000000000f1';
const G2_B_ID = '00000000-0000-4000-8000-0000000000f2';

async function g2SeedMerge(seed: boolean): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const wipe =
    `conn.execute("DELETE FROM cmap.source WHERE id = '${G2_SRC_ID}'"); ` +
    `conn.execute("DELETE FROM cmap.entity WHERE id IN ('${G2_A_ID}', '${G2_B_ID}')"); ` +
    'conn.execute("DELETE FROM cmap.correction WHERE target_key LIKE \'%tester%\'"); ';
  const script = seed
    ? "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      wipe +
      `conn.execute("INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes) ` +
      `VALUES ('${G2_SRC_ID}', 'text', 'Widget Tester notes', 'test/g2-merge.txt', ` +
      `'g2-e2e-merge-sha', 12)"); ` +
      `conn.execute("INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) ` +
      `VALUES ('${G2_CHUNK_ID}', '${G2_SRC_ID}', 0, '{}'::jsonb, ` +
      `'Widget Tester was mentioned. W. Tester was mentioned.', 8)"); ` +
      `conn.execute("INSERT INTO cmap.entity (id, entity_type, canonical_name, ` +
      `mention_count, source_count) VALUES ('${G2_A_ID}', 'Person', 'Widget Tester', 1, 1), ` +
      `('${G2_B_ID}', 'Person', 'W. Tester', 1, 1)"); ` +
      `conn.execute("INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, ` +
      `normalized_name, quote, entity_id) VALUES ('${G2_CHUNK_ID}', 'Person', ` +
      `'Widget Tester', 'widget tester', 'Widget Tester was mentioned.', '${G2_A_ID}'), ` +
      `('${G2_CHUNK_ID}', 'Person', 'W. Tester', 'w tester', 'W. Tester was mentioned.', ` +
      `'${G2_B_ID}')"); ` +
      'conn.commit(); conn.close()'
    : "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
      wipe +
      'conn.commit(); conn.close()';
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: {
      ...process.env,
      DATABASE_URL: e2eEnv.databaseUrl,
      FALKORDB_URL: e2eEnv.falkordbUrl,
    },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('entity page admin merge flow merges one entity into another', async ({ page, context }) => {
  await g2SeedMerge(true);
  try {
    await signIn(context);
    await page.goto(`/map/entity/${G2_A_ID}`);
    const panel = page.getByTestId('entity-panel');
    await expect(panel).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId('entity-name')).toHaveText('Widget Tester');
    const admin = page.getByTestId('entity-admin');
    await expect(admin).toBeVisible();

    await admin.getByTestId('entity-admin-merge-open').click();
    const picker = admin.getByTestId('entity-admin-merge-picker');
    await picker.getByTestId('entity-picker-input').fill('Tester');
    const option = picker.getByTestId('entity-picker-option').filter({ hasText: 'W. Tester' });
    await expect(option).toHaveCount(1, { timeout: 30_000 });
    await option.click();
    await admin.getByTestId('entity-admin-merge-confirm').click();
    await expect(admin.getByTestId('entity-admin-message')).toContainText('Merged into W. Tester', {
      timeout: 30_000,
    });
    await page.screenshot({ path: resolve(SHOTS, '20-entity-merge.png'), fullPage: true });

    await page.goto(`/map/entity/${G2_B_ID}`);
    await expect(page.getByTestId('entity-name')).toHaveText('W. Tester');
    await expect(page.getByTestId('entity-panel')).toContainText('Widget Tester was mentioned', {
      timeout: 30_000,
    });
  } finally {
    await g2SeedMerge(false);
  }
});

// #768 Step 8.1: the admin feed card on /map/sources shows proactive runs.
test('sources page shows the admin feed card', async ({ page, context }) => {
  await signIn(context);
  await page.goto('/map/sources');
  const feed = page.getByTestId('proactive-feed');
  await expect(feed).toBeVisible({ timeout: 60_000 });
  await expect(feed.getByText(seed().proactive_summary)).toBeVisible();
  await feed.screenshot({ path: resolve(SHOTS, '23-admin-feed.png') });
});

// #768 Step 4.2: the decisions page lists the seeded exception with its quote,
// a source chip and the "policy changed since" badge.
test('decisions page lists precedents with quote, source and stale badge', async ({
  page,
  context,
}) => {
  await signIn(context);
  await page.goto('/map');
  await expect(page.getByTestId('decisions-link')).toBeVisible({ timeout: 60_000 });
  await page.goto('/map/decisions');
  await expect(page.getByTestId('decisions-page')).toBeVisible({ timeout: 60_000 });
  const row = page.getByTestId('decision-row').filter({ hasText: seed().decision_title });
  await expect(row).toBeVisible();
  await expect(row.getByText(seed().decision_quote)).toBeVisible();
  await expect(row.getByTestId('decision-source-chip')).toBeVisible();
  await expect(row.getByTestId('decision-policy-stale')).toBeVisible();
  await expect(row.getByTestId('decision-decider')).toHaveText(
    'named by Oracle, not confirmed: Pat Example',
  );
  await expect(page.getByTestId('decisions-stale-count')).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '22-decisions.png'), fullPage: true });
});

// Repair plan D3: the contradictions page lists open conflicts and the
// recorded timeline changes, and both entities show the disagreement.
test('contradictions page and entity section show the sources disagree', async ({
  page,
  context,
}) => {
  await signIn(context);
  await page.goto('/map/contradictions');
  await expect(page.getByTestId('contradictions-page')).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId('contradiction-row')).toHaveCount(2);
  await expect(
    page.getByTestId('contradiction-summary').filter({ hasText: seed().contradiction_summary }),
  ).toBeVisible();
  await expect(page.getByText(seed().contradiction_timeline_summary)).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '21-contradictions.png'), fullPage: true });

  await page.goto(`/map/entity/${seed().contradiction_entity_id}`);
  const panel = page.getByTestId('entity-panel');
  await expect(panel).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId('entity-contradiction')).toHaveCount(2);
  await expect(
    page
      .getByTestId('entity-contradiction-summary')
      .filter({ hasText: seed().contradiction_summary }),
  ).toBeVisible();
});

// Repair plan C5 gate: the map page is organised by function, and the path
// company → function → process → source is clickable end to end.
test('company map → function page → process → source', async ({ page, context }) => {
  const ids = seed();
  await signIn(context);

  // Company map: the function card carries counts and its top open issues.
  await page.goto('/map');
  const card = page.locator(
    `[data-testid="function-card"][data-function-id="${ids.licensing_function_id}"]`,
  );
  await expect(card).toBeVisible({ timeout: 60_000 });
  await expect(card.getByTestId('function-card-open')).toContainText('1 open disagreement');
  await expect(card.getByTestId('function-card-open')).toContainText('1 open gap');
  await expect(
    card.getByTestId('function-card-issue').filter({ hasText: ids.contradiction_summary }),
  ).toBeVisible();

  // Function page: report, processes, people, gaps and disagreements.
  await card.click();
  await expect(page).toHaveURL(new RegExp('/map/function/licensing'));
  await expect(page.getByTestId('function-name')).toHaveText('Licensing approval');
  await expect(page.getByTestId('community-title')).toHaveText('Licensing approval');
  await expect(page.getByTestId('finding').first()).toBeVisible();
  await expect(page.getByTestId('function-person').first()).toBeVisible();
  await expect(page.getByTestId('function-gap').first()).toBeVisible();
  await expect(
    page.getByTestId('function-contradiction').filter({ hasText: ids.contradiction_summary }),
  ).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '23-function-page.png'), fullPage: true });

  // Process: its row links to the entity page and shows its source chips.
  const process = page.locator(
    `[data-testid="function-process"][data-process-id="${ids.licensing_process_id}"]`,
  );
  await expect(process).toBeVisible();
  await expect(process.getByTestId('source-chip').first()).toBeVisible();
  await expect(process.getByTestId('function-process-name')).toHaveText(ids.licensing_process_name);
  await process.getByTestId('function-process-name').click();
  await expect(page).toHaveURL(new RegExp(`/map/entity/${ids.licensing_process_id}`));
  await expect(page.getByTestId('entity-panel')).toBeVisible({ timeout: 60_000 });

  // Source: the entity's sources land on the transcript page.
  const sourceChip = page.getByTestId('source-chip').first();
  await sourceChip.click();
  await expect(page.getByTestId('source-title')).toBeVisible({ timeout: 60_000 });
  await page.screenshot({ path: resolve(SHOTS, '24-function-process-source.png'), fullPage: true });
});

// #768 Step 6.2: the constitution page shows the auto-drafted constitution,
// the token counter and a suggested glossary term an admin can approve.
test('constitution page shows draft, token counter and glossary review', async ({
  page,
  context,
}) => {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const script =
    "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
    'conn.execute("INSERT INTO cmap.business_term (term, normalized_term, definition) ' +
    "VALUES ('CFA', 'cfa', 'Credit for artwork (synthetic test term).') " +
    "ON CONFLICT (normalized_term) DO UPDATE SET status = 'proposed'\"); " +
    'conn.commit(); conn.close()';
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: { ...process.env, DATABASE_URL: e2eEnv.databaseUrl, FALKORDB_URL: e2eEnv.falkordbUrl },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  await setE2eEmployeeAdmin(true);
  await signIn(context);
  await page.goto('/map');
  await page.getByTestId('constitution-link').click();
  await expect(page.getByTestId('constitution-page')).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId('token-counter')).toContainText('/ 1000 tokens');
  const term = page.locator('[data-testid="glossary-term"][data-status="proposed"]');
  await expect(term).toContainText('CFA');
  await page.screenshot({ path: resolve(SHOTS, '25-constitution-page.png'), fullPage: true });
  const draft = page.getByRole('textbox', { name: 'Constitution text' });
  await draft.fill('Unsaved constitution draft.');
  await term.getByRole('button', { name: 'Approve' }).click();
  const approved = page
    .locator('[data-testid="glossary-term"][data-status="canonical"]')
    .filter({ hasText: 'CFA' });
  await expect(approved).toBeVisible();
  await expect(draft).toHaveValue('Unsaved constitution draft.');
  await page.screenshot({ path: resolve(SHOTS, '26-glossary-approved.png'), fullPage: true });
  await page.route('**/api/brain/glossary', (route) => route.fulfill({ status: 503 }));
  await approved.getByRole('button', { name: 'Retire' }).click();
  await expect(page.getByTestId('constitution-page').getByRole('status')).toContainText(
    'the glossary could not be refreshed',
  );
  await expect(draft).toHaveValue('Unsaved constitution draft.');
  await page.goto('/map/ask');
  await expect(page.getByTestId('lens-select')).toBeVisible({ timeout: 60_000 });
  await page.getByTestId('lens-select').selectOption('finance');
  await page.screenshot({ path: resolve(SHOTS, '27-ask-lens.png'), fullPage: true });
});

// #768 Step 8.3: the ask page opens with the employee's starting point:
// their role and three starter prompts built from the Company Map.
test('ask page shows the onboarding starting point with three starter prompts', async ({
  page,
  context,
}) => {
  await signIn(context);
  await page.goto('/map/ask');
  const card = page.getByTestId('onboarding-card');
  await expect(card).toBeVisible({ timeout: 60_000 });
  await expect(card).toContainText('Your Company Map Starting Point');
  await expect(page.getByTestId('onboarding-role')).toBeVisible();
  await expect(page.getByTestId('starter-prompt')).toHaveCount(3);
  await page.screenshot({ path: resolve(SHOTS, '28-onboarding-card.png'), fullPage: true });
  const first = (await page.getByTestId('starter-prompt').first().textContent()) ?? '';
  await page.getByTestId('starter-prompt').first().click();
  await expect(page.getByRole('textbox', { name: 'Question' })).toHaveValue(first);
  await page.getByRole('button', { name: 'Hide' }).click();
  await expect(card).toBeHidden();
});

test('Ask warns about uncertain mail coverage for a failed check or an unverified mailbox', async ({
  page,
  context,
}) => {
  await signIn(context);
  // Both cases return the same UNKNOWN_FRESHNESS response.
  await page.route('**/api/brain/answer', (route) =>
    route.fulfill({
      json: {
        answer_md: 'Licensing signs off.',
        citations: [],
        mode_used: 'local',
        entities: [],
        communities: [],
        records_freshness: { behind: true, checked_through: null, behind_since: null },
      },
    }),
  );
  await page.goto('/map/ask');
  await page.getByLabel('Question').fill('Who signs off PO-4471?');
  await page.getByRole('button', { name: 'Ask' }).click();
  await expect(page.getByTestId('records-freshness')).toHaveText(
    'Mail coverage is uncertain. Recent events may not be reflected in this answer.',
  );
});

test('C2: ask page shows calculation references beside direct citations on desktop and mobile', async ({ page, context }) => {
  const ids = seed();
  await signIn(context);
  await page.route('**/api/brain/answer', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      answer_md: 'Synthetic count is 2 [1].',
      citations: [{ source_id: ids.transcript_id, title: 'Synthetic transcript', chunk_id: null, quote: 'Synthetic evidence supports this count.', locator: null }],
      calculations: [
        { id: 'a1b2c3d4', kind: 'count', method: 'count', label: 'Exception count', scope: 'synthetic records', unit: 'records', result: 2, display_value: '2', denominator: 2, verified_at: '2026-12-17T15:30:00Z', input_record_count: 2, input_source_count: 1, input_sources: [{ source_id: ids.transcript_id, title: 'Synthetic transcript' }] },
        { id: 'b2c3d4e5', kind: 'first_action', method: 'ranked first action by evidenced count', label: 'Recommended first action by evidenced count', scope: 'synthetic roll-up', unit: 'actions', result: 2, display_value: 'review exceptions in Design', denominator: 2, verified_at: '2026-12-17T15:30:00Z', input_record_count: 2, input_source_count: 1, input_sources: [{ source_id: ids.transcript_id, title: 'Synthetic transcript' }] },
      ],
      mode_used: 'local', entities: [], communities: [], unknowns: [],
    }),
  }));
  await page.goto('/map/ask');
  await page.getByLabel('Question').fill('What should be reviewed first?');
  await page.getByRole('button', { name: 'Ask' }).click();
  await expect(page.getByTestId('citation-marker')).toHaveAttribute('href', `/map/source/${ids.transcript_id}`);
  const refs = page.getByTestId('calculation-references');
  await expect(refs.getByTestId('calculation-reference')).toHaveCount(2);
  await expect(refs).toContainText('ranked first action by evidenced count');
  await expect(refs).toContainText('Scope: synthetic roll-up');
  await expect(refs.getByTestId('calculation-verified-at').first()).toContainText('Dec 17');
  const details = refs.getByTestId('calculation-inputs').first();
  await details.locator('summary').press('Enter');
  await expect(details.getByRole('link', { name: 'Synthetic transcript' })).toHaveAttribute('href', `/map/source/${ids.transcript_id}`);
  await page.screenshot({ path: resolve(SHOTS, '31-ask-calculations.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.locator('html').evaluate((node) => (node as HTMLElement).scrollWidth)).toBeLessThanOrEqual(392);
  await page.screenshot({ path: resolve(SHOTS, '32-ask-calculations-mobile.png'), fullPage: true });
});

test('C2: restricted employee verifies ask, flows, eval and cannot read private source', async ({ page, context }) => {
  const ids = seed();
  await signInAsRestricted(context);
  await page.route('**/api/brain/answer', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      answer_md: 'Synthetic restricted-reader answer [1].',
      citations: [{ source_id: ids.transcript_id, title: 'Synthetic transcript', chunk_id: null, quote: 'Synthetic permitted evidence.', locator: null }],
      calculations: [{ id: 'c3d4e5f6', kind: 'count', method: 'count', label: 'Synthetic count', scope: 'permitted evidence', unit: 'records', result: 1, display_value: '1', denominator: 1, verified_at: '2026-12-17T15:30:00Z', input_record_count: 1, input_source_count: 1, input_sources: [{ source_id: ids.transcript_id, title: 'Synthetic transcript' }] }],
      mode_used: 'local', entities: [], communities: [], unknowns: [], trace_id: 'synthetic-trace',
      records_freshness: { checked_through: '2026-12-17T15:00:00Z', behind: false, behind_since: null },
    }),
  }));
  await page.goto('/map/ask');
  await page.getByLabel('Question').fill('What does the permitted record show?');
  await page.getByRole('button', { name: 'Ask' }).click();
  await expect(page.getByTestId('answer')).toContainText('Synthetic restricted-reader answer');
  await expect(page.getByTestId('citation-marker')).toBeVisible();
  await expect(page.getByTestId('calculation-references')).toBeVisible();
  await expect(page.getByTestId('records-freshness')).toBeVisible();
  await expect(page.getByTestId('retrieval-trace')).toHaveCount(0);

  await page.route('**/api/brain/item-journey/ZZ0SYN001', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      item_number: 'ZZ0SYN001', end_to_end: false, delivery_status: 'pod_received',
      delivery_basis: 'Billed quantity; received quantity unverified.', stages_reached: ['Shipment'],
      handoffs: [], missing_evidence: ['Synthetic missing evidence'],
      records_freshness: { checked_through: '2026-12-17T15:00:00Z', behind: false, behind_since: null },
      lines: [
        { order_line: 'line-1', production_orders: ['PO-SYN-1'], pick_tickets: ['PICK-SYN-1'], invoices: ['INV-SYN-1'], receipts: [], chain_complete: false, production_allocation: 'order', dispatch: { status: 'partial', shipped_qty: 36, ordered_qty: 168 }, delivery_status: 'pod_received' },
        { order_line: 'line-2', production_orders: [], pick_tickets: [], invoices: [], receipts: [], chain_complete: false, production_allocation: 'none', dispatch: 'unproven', delivery_status: 'unknown' },
      ],
      stage_proof: Array.from({ length: 12 }, (_, index) => ({ stage: `stage-${index + 1}`, name: `Synthetic stage ${index + 1}`, status: index === 11 ? 'pod_received' : index === 0 ? 'evidenced' : 'unknown', evidence_ids: [], missing: index === 1 ? 'Synthetic evidence is missing.' : null })),
    }),
  }));
  await page.goto('/map/flows');
  await expect(page.getByTestId('flows-page')).toBeVisible({ timeout: 60_000 });
  await page.getByTestId('item-trace-input').fill('ZZ0SYN001');
  await page.getByTestId('item-trace-go').click();
  await expect(page.getByTestId('item-trace-delivery')).toContainText('proof of delivery received (billed; received qty unverified)');
  await expect(page.getByTestId('item-trace-delivery')).toContainText('Full journey: incomplete');
  const firstLine = page.getByTestId('item-trace-line').first();
  await expect(firstLine).toContainText('POD received (billed; qty unverified)');
  await expect(firstLine).toContainText('Partial: 36 of 168 shipped');
  await expect(firstLine).toContainText('order-level; not proven for this line');
  await expect(page.getByTestId('item-trace-line').nth(1)).toContainText('Not confirmed');
  const stages = page.getByTestId('item-trace-stages');
  await stages.locator('summary').press('Enter');
  await expect(stages.getByText('Synthetic stage 12')).toBeVisible();
  await expect(stages).toContainText('Synthetic evidence is missing.');
  await page.screenshot({ path: resolve(SHOTS, '33-restricted-flows-desktop.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.locator('html').evaluate((node) => (node as HTMLElement).scrollWidth)).toBeLessThanOrEqual(392);
  await page.screenshot({ path: resolve(SHOTS, '34-restricted-flows-mobile.png'), fullPage: true });

  await page.goto('/map/eval');
  await expect(page.getByTestId('eval-runs')).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId('eval-form')).toHaveCount(0);
  await page.screenshot({ path: resolve(SHOTS, '35-restricted-eval.png'), fullPage: true });

  await page.goto(`/map/source/${ids.restricted_source_id}`);
  await expect(page.getByText('Executive restricted memo')).toHaveCount(0);
  await expect(page.getByText('Restricted executive memo')).toHaveCount(0);
  await expect(page.getByText(/Could not load:/)).toBeVisible();
  await context.clearCookies();
  await signIn(context);
  await page.goto(`/map/source/${ids.restricted_source_id}`);
  await expect(page.getByText('Executive restricted memo')).toBeVisible();
});

// #768 Step 5.2: the admin-only "Retrieval trace" drawer under an answer.
// The answer call is stubbed (no model call); the trace row is a real
// cmap.answer_trace row read back through the admin trace API.
const TRACE_ID = '00000000-0000-4000-8000-0000000052d1';

async function seedAnswerTrace(present: boolean): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const brainDir = resolve(WEB_DIR, '..', 'brain');
  const item = (id: string, title: string, arms: string) =>
    `{"id": "${id}", "kind": "chunk", "title": "${title}", "arms": [${arms}]}`;
  const kept = `[${item('c1', 'Synthetic licensing procedure', '"vector", "lexical"')}, ${item('c2', 'Synthetic PO-4471 email', '"lexical"')}]`;
  const dropped = `[${item('c3', 'Synthetic older memo', '"vector"')}]`;
  const sql = present
    ? `INSERT INTO cmap.answer_trace (id, surface, question_hash, mode_used, strategies_fired, ` +
      `candidates_retrieved, items_kept_in_budget, items_dropped_by_budget, context_tokens, latency_ms) ` +
      `VALUES ('${TRACE_ID}', 'web', 'synthetic', 'local', ARRAY['vector','lexical_en','lexical_simple'], ` +
      `%s::jsonb, %s::jsonb, %s::jsonb, 1234, 2100) ON CONFLICT (id) DO NOTHING`
    : `DELETE FROM cmap.answer_trace WHERE id = '${TRACE_ID}'`;
  const params = present
    ? `, (${JSON.stringify(kept.slice(0, -1) + ', ' + dropped.slice(1))}, ${JSON.stringify(kept)}, ${JSON.stringify(dropped)})`
    : '';
  const script =
    "import os, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
    `conn.execute(${JSON.stringify(sql)}${params}); conn.commit(); conn.close()`;
  execFileSync('uv', ['run', 'python', '-c', script], {
    cwd: brainDir,
    env: { ...process.env, DATABASE_URL: e2eEnv.databaseUrl, FALKORDB_URL: e2eEnv.falkordbUrl },
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('admin sees the collapsed retrieval trace drawer under an answer', async ({
  page,
  context,
}) => {
  await seedAnswerTrace(true);
  try {
    await signIn(context);
    await page.route('**/api/brain/answer', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          answer_md: 'Licensing signs off after the label proof.',
          citations: [],
          mode_used: 'local',
          entities: [],
          communities: [],
          unknowns: [],
          functions_consulted: [{ name: 'Licensing' }],
          context_tokens: 1234,
          trace_id: TRACE_ID,
          strategies_fired: ['vector', 'lexical_en', 'lexical_simple'],
        }),
      }),
    );
    await page.goto('/map/ask');
    await page.getByLabel('Question').fill('Who signs off PO-4471?');
    await page.getByRole('button', { name: 'Ask' }).click();
    const drawer = page.getByTestId('retrieval-trace');
    await expect(drawer).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId('trace-kept')).toHaveCount(0); // collapsed by default
    const toggle = drawer.getByRole('button', { name: /Retrieval trace/ });
    await page.route(
      `**/api/brain/answer/traces/${TRACE_ID}`,
      (route) => route.fulfill({ status: 404, body: 'Trace pending' }),
      { times: 1 },
    );
    await toggle.click();
    await expect(drawer.getByText(/Could not load the trace/)).toBeVisible();
    await toggle.click();
    await toggle.click();
    await expect(page.getByTestId('trace-strategies')).toContainText('lexical_simple');
    await expect(page.getByTestId('trace-retrieved')).toContainText('Retrieved: 3');
    await expect(page.getByTestId('trace-kept')).toContainText('Kept in budget: 2');
    await expect(page.getByTestId('trace-dropped')).toContainText('Synthetic older memo');
    await page.screenshot({ path: resolve(SHOTS, '30-retrieval-trace.png'), fullPage: true });
    await setE2eEmployeeAdmin(false);
    await page.reload();
    await page.getByLabel('Question').fill('Who signs off PO-4471?');
    await page.getByRole('button', { name: 'Ask' }).click();
    await expect(page.getByTestId('answer')).toBeVisible({ timeout: 60_000 });
    await expect(page.getByTestId('retrieval-trace')).toHaveCount(0);
  } finally {
    await setE2eEmployeeAdmin(true);
    await seedAnswerTrace(false);
  }
});

// #768 Step 9.2: the observed-reality view. The diagram and the accessible
// list draw the same steps; an adversarial label stays plain text.
test('map.spec.ts: journey diagram agrees with accessible evidence list', async ({
  page,
  context,
}) => {
  await signIn(context);
  await page.goto('/map');
  await expect(page.getByTestId('flows-link')).toBeVisible({ timeout: 60_000 });
  await page.goto('/map/flows');
  await expect(page.getByTestId('flows-page')).toBeVisible({ timeout: 60_000 });
  const slice = page.getByTestId('reality-slice').first();
  await expect(slice.getByTestId('reality-counts')).toContainText('30 complete cases');
  await expect(slice.getByTestId('reality-counts')).toContainText('4');
  // 80% zoom: only the main road.
  await expect(slice.getByTestId('journey-step')).toHaveCount(2);
  await expect(slice.getByTestId('journey-diagram')).toBeVisible();
  await expect(
    slice.locator('[data-testid="journey-diagram"] [data-element-id^="Task_"]'),
  ).toHaveCount(3);
  // 100%: every side road, including the adversarial label as text.
  await page.getByTestId('coverage-slider').fill('2');
  await expect(page.getByTestId('coverage-label')).toContainText('100%');
  await expect(slice.getByTestId('journey-step')).toHaveCount(4);
  await expect(slice.getByText('<script>x</script> & Co').first()).toBeVisible();
  await expect(
    slice.locator('[data-testid="journey-diagram"] [data-element-id^="Task_"]'),
  ).toHaveCount(4);
  expect(await slice.locator('[data-testid="journey-diagram"] script').count()).toBe(0);
  await expect(slice.getByTestId('rules-table')).toContainText('PO before invoice');
  await expect(slice.getByTestId('violation-quote').first()).toContainText('Invoice SYN-9');
  // Toggle hides the reality view.
  await page.getByTestId('reality-toggle').uncheck();
  await expect(page.getByTestId('reality-slice')).toHaveCount(0);
  await page.getByTestId('reality-toggle').check();
  await page.screenshot({ path: resolve(SHOTS, '30-flows-reality.png'), fullPage: true });
});

// #520 E5: a process page draws its steps in order, one lane per performer,
// and the company page says which stages and hand-offs are unknown.
test('process flow renders in order with lanes, branch and unknown links', async ({
  page,
  context,
}) => {
  const ids = seed();
  await signIn(context);
  await page.goto('/map/flow');
  await expect(page.getByTestId('company-stage')).toHaveCount(12, { timeout: 60_000 });
  await expect(page.getByTestId('stage-unknown').first()).toBeVisible();
  // Idea → design and design → licensor are described; the other hand-offs are not.
  await expect(page.getByTestId('link-unknown')).toHaveCount(9);
  await page.getByTestId('flow-link').first().click();
  await expect(page).toHaveURL(new RegExp(`/map/flow/${ids.flow_id}`));
  const steps = page.getByTestId('flow-step');
  await expect(steps).toHaveCount(4, { timeout: 60_000 });
  await expect(steps.nth(0)).toContainText('1. Draw the artwork');
  await expect(steps.nth(3)).toContainText('4. Send to licensing');
  await expect(page.getByTestId('flow-lane')).toHaveText([
    'Designer',
    'Art Director',
    'Not known who',
  ]);
  await expect(page.getByTestId('flow-branch')).toContainText(
    'If “No”, after the decision in step 2',
  );
  await steps.nth(0).getByTestId('found-in').click();
  await expect(steps.nth(0).getByTestId('source-chip')).toBeVisible();
  await page.screenshot({ path: resolve(SHOTS, '31-process-flow.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 800 });
  await expect(steps.nth(1)).toContainText('Art Director');
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
});

test('admin loads monthly numbers; a bad file is refused with every row named', async ({
  page,
  context,
}) => {
  seed();
  await signIn(context);
  await page.goto('/map/metrics');
  await page.getByText('Load numbers from a file').click({ timeout: 60_000 });
  const form = page.getByTestId('metric-form');
  await form.getByLabel('What the number is called').fill('Licensor approval time');
  await form.getByLabel('Unit').fill('days');
  await form.getByLabel('What it counts').fill('Median days from submission to approval.');
  await form.getByLabel('Where the file came from').fill('PLM export');
  await form.getByLabel('Column with the month').fill('Month');
  await form.getByLabel('Column with the number').fill('Days');
  const load = async (csv: string) => {
    await form
      .getByLabel('CSV file')
      .setInputFiles({ name: 'n.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) });
    await form.getByRole('button', { name: 'Load' }).click();
  };
  await load('Month,Days\n2026-10,soon\n2026-10-,4\n');
  await expect(page.getByTestId('metric-problems').getByRole('listitem')).toHaveCount(2);
  await load('Month,Days\n2026-10,12.5\n2026-11,14\n');
  await expect(page.getByTestId('metric')).toContainText('Licensor approval time (days)');
  await expect(page.getByTestId('metric')).toContainText('12.5');
  await page.screenshot({ path: resolve(SHOTS, '32-metrics.png'), fullPage: true });
});

test('weak points name the processes and steps they were counted from', async ({
  page,
  context,
}) => {
  const ids = seed();
  await signIn(context);
  await page.goto('/map/insights');
  const card = page.getByTestId('insight').filter({ hasText: 'Art Director' });
  await expect(card).toContainText('2 processes wait for a decision by Art Director', {
    timeout: 60_000,
  });
  await expect(card.getByRole('link', { name: 'Artwork design' })).toHaveAttribute(
    'href',
    `/map/flow/${ids.flow_id}`,
  );
  await page.screenshot({ path: resolve(SHOTS, '33-insights.png'), fullPage: true });
});

test('coverage page shows each score with its reasons and lets an admin drop a gap', async ({
  page,
  context,
}) => {
  seed();
  await signIn(context);
  await page.goto('/map/coverage');
  const licensing = page.getByTestId('coverage').filter({ hasText: '3 of 4 steps say who does them' });
  await expect(licensing).toContainText('of 100 known', { timeout: 60_000 });
  const question = 'In “Artwork design”, who does this: 4. Send to licensing?';
  const gap = licensing.getByTestId('gap').filter({ hasText: question });
  await expect(gap).toHaveCount(1);
  await licensing.getByText('How well each process is known').click();
  await expect(licensing.getByTestId('process-score').first()).toContainText('of 100');
  await page.screenshot({ path: resolve(SHOTS, '34-coverage.png'), fullPage: true });
  await gap.getByRole('button', { name: `Does not matter: ${question}` }).click();
  await expect(gap).toHaveCount(0);
});

test('Ask keeps an unanswered question and later offers it, in the same conversation', async ({
  page,
  context,
}) => {
  await signIn(context);
  const sent: { question: string; conversation_id?: string }[] = [];
  await page.route('**/api/brain/conversations/answerable', (route) =>
    route.fulfill({
      json: { questions: [{ turn_id: 't1', question: 'Who approves toys?', conversation_id: 'c0' }] },
    }),
  );
  await page.route('**/api/brain/conversations/turns/t1/seen', (route) =>
    route.fulfill({ json: { seen: true } }),
  );
  await page.route('**/api/brain/answer', (route) => {
    const body = route.request().postDataJSON();
    sent.push(body);
    return route.fulfill({
      json: {
        answer_md: "I couldn't verify an answer.",
        citations: [],
        mode_used: 'local',
        entities: [],
        communities: [],
        conversation_id: body.conversation_id ?? 'c1',
        noted: 'Oracle has kept your question.',
      },
    });
  });
  const seen = page.waitForRequest('**/api/brain/conversations/turns/t1/seen');
  await page.goto('/map/ask');
  await page.getByTestId('now-answerable').getByRole('button').click({ timeout: 60_000 });
  await seen;
  await expect(page.getByTestId('now-answerable')).toHaveCount(0);
  await expect(page.getByTestId('noted')).toHaveText('Oracle has kept your question.');
  await page.getByLabel('Question').fill('And shirts?');
  await page.getByRole('button', { name: 'Ask', exact: true }).click();
  await expect(page.getByTestId('noted')).toHaveCount(2);
  expect(sent.map((body) => [body.question, body.conversation_id])).toEqual([
    ['Who approves toys?', 'c0'],
    ['And shirts?', 'c0'],
  ]);
  await page.screenshot({ path: resolve(SHOTS, '35-ask-kept.png'), fullPage: true });
});

test('an employee says what is wrong with an answer', async ({ page, context }) => {
  await signIn(context);
  await page.route('**/api/brain/answer', (route) =>
    route.fulfill({
      json: {
        answer_md: 'The clerk owns the log.',
        citations: ['The clerk owns the log.', 'The log is kept for a year.'].map((quote) => ({
          source_id: 's1',
          title: 'Approval guide',
          chunk_id: 'k1',
          quote,
          locator: null,
        })),
        mode_used: 'local',
        entities: [],
        communities: [],
        conversation_id: 'c1',
        turn_id: 't9',
      },
    }),
  );
  let sent: unknown;
  await page.route('**/api/brain/answer/turns/t9/feedback', (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ json: { note_id: 'n1' } });
  });
  await page.goto('/map/ask');
  await page.getByLabel('Question').fill('Who owns the log?');
  await page.getByRole('button', { name: 'Ask', exact: true }).click();
  const feedback = page.getByTestId('answer-feedback');
  await feedback.getByRole('button', { name: 'Out of date' }).click({ timeout: 60_000 });
  await feedback.getByLabel('Which statement?').selectOption({ index: 1 });
  await feedback.getByLabel('What is right?').fill('Ann owns it since May.');
  await page.screenshot({ path: resolve(SHOTS, '36-answer-feedback.png'), fullPage: true });
  await feedback.getByRole('button', { name: 'Send' }).click();
  await expect(feedback).toHaveText('Thank you. An admin reviews it, then Oracle learns it.');
  expect(sent).toEqual({
    kind: 'out_of_date',
    note: 'Ann owns it since May.',
    citation: 1,
  });
});

test('a job page shows its steps with sources and can be printed', async ({ page, context }) => {
  seed();
  await signIn(context);
  await page.goto('/map/playbook');
  await page.getByTestId('job-link').filter({ hasText: 'Designer' }).click({ timeout: 60_000 });
  const job = page.getByTestId('playbook');
  await expect(job).toContainText('How the job works: Designer', { timeout: 60_000 });
  await expect(job.getByRole('link', { name: 'Artwork design' })).toBeVisible();
  expect(await job.getByTestId('found-in').count()).toBeGreaterThan(0);
  await page.evaluate(() => {
    window.print = () => document.body.setAttribute('data-printed', '1');
  });
  await job.getByRole('button', { name: 'Print or save as PDF' }).click();
  await expect(page.locator('body')).toHaveAttribute('data-printed', '1');
  await page.emulateMedia({ media: 'print' });
  await expect(job.getByRole('button', { name: 'Print or save as PDF' })).toBeHidden();
  await page.screenshot({ path: resolve(SHOTS, '37-playbook.png'), fullPage: true });
});

test('the meetings page lists late to-dos and says which call was left out', async ({
  page,
  context,
}) => {
  seed();
  await signIn(context);
  await page.goto('/map/meetings');
  const todos = page.getByTestId('commitments');
  await expect(todos).toContainText('Past the promised day (1)', { timeout: 60_000 });
  await expect(todos.getByTestId('commitment').first()).toHaveText(
    'Send the spring line sheet · Ann · said Dec 1, 2026 · due Dec 4, 2026',
  );
  await expect(todos).toContainText('Check the case pack · nobody named');
  const call = page.getByTestId('meeting-row');
  await expect(call).toContainText('Left out: too much private talk');
  await expect(call).not.toContainText('A private summary.');
  await page.screenshot({ path: resolve(SHOTS, '38-meetings.png'), fullPage: true });
});

test('entity page shows a notice when a relation list is cut (#2289)', async ({
  page,
  context,
}) => {
  await signIn(context);
  const entityId = '00000000-0000-4000-8000-000000002289';
  const makeNeighbour = (index: number) => ({
    entity_id: `00000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`,
    name: `Neighbour ${index + 1}`,
    type: 'System',
    direction: 'out' as const,
    quotes: [
      {
        quote: `Quote ${index + 1}`,
        chunk_id: `c-${index + 1}`,
        source_id: `s-${index + 1}`,
        source_title: `Source ${index + 1}`,
        stance: 'policy',
        description: '',
      },
    ],
  });
  await page.route(`**/api/brain/entities/${entityId}`, (route) =>
    route.fulfill({
      json: {
        id: entityId,
        type: 'Role',
        canonical_name: 'Busy Role',
        description: 'Synthetic busy entity.',
        mention_count: 500,
        source_count: 50,
        aliases: [],
        sources: [],
        mentions: [],
        neighbours: {
          USES: Array.from({ length: 50 }, (_, index) => makeNeighbour(index)),
          OWNS: [makeNeighbour(100)],
        },
        neighbour_totals: { USES: 312, OWNS: 1 },
        functions: [],
        contradictions: [],
      },
    }),
  );
  await page.goto(`/map/entity/${entityId}`);
  const panel = page.getByTestId('entity-panel');
  await expect(panel).toBeVisible({ timeout: 60_000 });
  const notices = panel.getByTestId('neighbour-notice');
  await expect(notices).toHaveCount(1);
  await expect(notices.first()).toHaveText('showing 50 of 312');
});

// Q202: the day reached the spending limit. The administrator reads why and lets it go on.
async function spendingReport(body: string | null): Promise<void> {
  const { execFileSync } = await import('node:child_process');
  const script =
    "import os, sys, psycopg; conn = psycopg.connect(os.environ['DATABASE_URL']); " +
    'conn.execute("DELETE FROM cmap.spending_report"); ' +
    'sys.argv[1:] and conn.execute("INSERT INTO cmap.spending_report (day, limit_usd, body) ' +
    "VALUES ((now() AT TIME ZONE 'America/New_York')::date, 75, %s)\", (sys.argv[1],)); " +
    'conn.commit(); conn.close()';
  execFileSync('uv', ['run', 'python', '-c', script, ...(body === null ? [] : [body])], {
    cwd: resolve(WEB_DIR, '..', 'brain'),
    env: { ...process.env, DATABASE_URL: e2eEnv.databaseUrl, FALKORDB_URL: e2eEnv.falkordbUrl },
    stdio: ['ignore', 'pipe', 'inherit'],
  });
}

test('health panel says why the spending limit was reached and lets today go on', async ({
  page,
  context,
}) => {
  await spendingReport(
    [
      'Oracle has spent $108 on AI today by 6:00 AM EST; a usual whole day costs $45. ' +
        'The main reason is reading files and messages. Your daily limit is $75.',
      'What it went to\n- Reading files and messages: $100\n- Matching names: $8.00',
      'Why\n- Reading files and messages: $100, usually $15; 8 times as many questions to the AI.\n' +
        '- 5,210 reading jobs finished, usually 530 on a whole day; 4,900 of them were left over ' +
        'from the days before.\n- Failures are not the cause: 12 of 9,000 jobs failed and 40 were ' +
        'tried more than once.',
      'What still waits\n- Reading files and messages: 2,100 files or conversations, about $40.\n' +
        '- One more hour at the present pace costs about $18; all the waiting work with a known ' +
        'cost about $40.',
      'Recommendation: let it go on today. The waiting work costs about $40 more.',
    ].join('\n\n'),
  );
  try {
    await signIn(context);
    await page.goto('/map/sources');
    const report = page.getByTestId('health-spending-report');
    await expect(report).toContainText('The main reason is reading files', { timeout: 60_000 });
    await expect(report).toContainText('spending limit of $75 was reached');
    await expect(report.getByRole('button', { name: 'Set for today' })).toBeDisabled();
    await report.screenshot({ path: resolve(SHOTS, '15-spending-report.png') });

    await report.getByLabel('or only up to (dollars)').fill('120');
    await report.getByRole('button', { name: 'Set for today' }).click();
    const allowed = page.getByTestId('health-spending-allowed');
    await expect(allowed).toContainText('goes on today up to $120');
    await report.getByRole('button', { name: 'Go on today' }).click();
    await expect(allowed).toContainText('without a limit');
    await report.screenshot({ path: resolve(SHOTS, '16-spending-allowed.png') });
  } finally {
    await spendingReport(null);
  }
});
