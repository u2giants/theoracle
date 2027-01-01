import { expect, test } from '@playwright/test';
import { e2eEnv } from './map/env';

test.use({ baseURL: `http://localhost:${e2eEnv.webPort}` });

test('all four operations views, supported evidence and a one-step belief correction', async ({ page, context }) => {
  const session = {
    access_token: e2eEnv.accessToken, token_type: 'bearer',
    expires_at: Math.floor(Date.now() / 1000) + 3600, refresh_token: 'ops-e2e-refresh',
    user: { id: e2eEnv.authUserId, aud: 'authenticated', email: 'map-e2e@test.invalid' },
  };
  await context.addCookies([{
    name: 'sb-localhost-auth-token', domain: 'localhost', path: '/',
    value: `base64-${Buffer.from(JSON.stringify(session)).toString('base64url')}`,
  }]);
  const at = '2026-12-30T18:00:00Z';
  const privateRef = { evidence_id: 1, raw_withheld: true, origin: 'clickup_private_task', said_at: at };
  const rule = { finding: 'PPS approval applies.', badge: 'Certified Business Rule',
    citations: [{ kind: 'said', evidence_span_id: '2', origin: 'business_rule', said_at: at, quote: 'Workspace rule excerpt.' }] };
  const event = { finding: 'Sample started.', badge: 'Observed Practice', citations: [{
    kind: 'recorded', ops_evidence_id: '3', system: 'DesignFlow', record_key: 'TEST-101', occurred_at: at,
  }] };
  const finding = { finding: 'Sample is two days past budget.', badge: 'Observed Practice', citations: [{
    kind: 'worked out', ops_evidence_id: '4', calc_run_id: '5', cohort_n: 1,
    coverage: { start: at, end: at, complete: true },
  }] };
  await page.route('**/api/brain/ops/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/answer')) {
      return route.fulfill({ json: { shape: 'rule_vs_practice', message: null, abstention: null,
        sentences: [rule, { ...event, citations: [privateRef] }, event, finding] } });
    }
    if (path.endsWith('/needs-attention')) {
      return route.fulfill({ json: { overdue_obligations: [event], stage_overdue: [finding], projected_breaches: [] } });
    }
    if (path.endsWith('/work/TEST-101')) {
      return route.fulfill({ json: { timeline: [event], dependencies: [finding] } });
    }
    if (path.endsWith('/patterns')) {
      return route.fulfill({ json: { stage_variances: [finding], misrouted_asks: [],
        beliefs: [{ claim_version_id: '11', evidence: event }] } });
    }
    expect(path).toMatch(/\/beliefs\/11\/correct$/);
    expect(route.request().postDataJSON()).toEqual({ statement: 'Sample completed.', reason: 'DesignFlow recorded completion.' });
    return route.fulfill({ json: { claim_version_id: '12' } });
  });

  await page.goto('/map/ops');
  await expect(page.getByRole('heading', { name: 'Operations' })).toBeVisible();
  await page.goto('/map');
  await expect(page.getByRole('heading', { name: 'Operations' })).toBeVisible();
  await page.getByLabel('What do you need to decide?').fill('Which rule covers PPS approval?');
  await page.getByRole('region', { name: 'Ask Oracle' }).getByRole('button', { name: 'Ask Oracle' }).click();
  await expect(page.getByText('Certified Business Rule')).toBeVisible();
  await expect(page.getByText('ClickUp ·')).toBeVisible();
  await expect(page.getByRole('region', { name: 'Ask Oracle' }).getByRole('link')).toHaveCount(0);
  await expect(page.getByText('Calculation 5')).toBeVisible();

  await page.getByRole('button', { name: 'Needs Attention' }).click();
  await expect(page.getByText('Sample is two days past budget.')).toBeVisible();
  await page.getByRole('button', { name: 'Follow the Work' }).click();
  await page.getByLabel('Work code').fill('TEST-101');
  await page.getByRole('button', { name: 'Find work' }).click();
  await expect(page.getByText('Sample started.')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Dependencies and schedule slack' })).toBeVisible();
  await page.getByRole('button', { name: 'Patterns & Recommendations' }).click();
  await page.getByRole('button', { name: 'Correct this belief + why' }).click();
  await page.getByLabel('Corrected belief').fill('Sample completed.');
  await page.getByLabel('Why is this correct?').fill('DesignFlow recorded completion.');
  await page.getByRole('button', { name: 'Save correction' }).click();
  await expect(page.getByText('Correction saved.')).toBeVisible();
});

