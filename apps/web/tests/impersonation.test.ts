// Permission parity for "View as" (admin impersonation).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  brainCallAllowedWhileImpersonating,
  resolveEffective,
  signClaim,
  verifyClaim,
} from '../lib/impersonation-core.ts';
import { bindViewAsRequest, VIEW_AS_HEADER, viewAsMarker } from '../lib/view-as-session.ts';

const SECRET = 'test-secret';
const ADMIN_AUTH = '11111111-1111-1111-1111-111111111111';
const now = 1_000_000;
const admin = { id: 'a', isAdmin: true, disabledAt: null, name: 'Admin' };
const staff = { id: 's', isAdmin: false, disabledAt: null, name: 'Staff' };
const otherAdmin = { id: 'o', isAdmin: true, disabledAt: null, name: 'Other admin' };

test('effective identity is the target exactly, never elevated', () => {
  const r = resolveEffective(admin, staff);
  assert.equal(r.impersonating, true);
  assert.equal(r.effective, staff);
  assert.equal(r.effective.isAdmin, false);
  // Viewing as another admin gives that admin's own rights, nothing extra.
  assert.equal(resolveEffective(admin, otherAdmin).effective, otherAdmin);
});

test('only an active admin can view as someone', () => {
  assert.equal(resolveEffective(staff, admin).impersonating, false);
  assert.equal(resolveEffective(staff, admin).effective, staff);
  const disabledAdmin = { ...admin, disabledAt: new Date() };
  assert.equal(resolveEffective(disabledAdmin, staff).impersonating, false);
});

test('disabled, missing or self targets are ignored', () => {
  assert.equal(resolveEffective(admin, { ...staff, disabledAt: new Date() }).impersonating, false);
  assert.equal(resolveEffective(admin, null).impersonating, false);
  assert.equal(resolveEffective(admin, admin).impersonating, false);
});

test('cookie claim verifies only for the same admin, unexpired, untampered', () => {
  const tok = signClaim({ adminAuthUserId: ADMIN_AUTH, targetEmployeeId: 's', exp: now + 60 }, SECRET);
  assert.equal(verifyClaim(tok, SECRET, ADMIN_AUTH, now)?.targetEmployeeId, 's');
  assert.equal(verifyClaim(tok, SECRET, '22222222-2222-2222-2222-222222222222', now), null);
  assert.equal(verifyClaim(tok, 'other-secret', ADMIN_AUTH, now), null);
  assert.equal(verifyClaim(tok, SECRET, ADMIN_AUTH, now + 61), null);
  const [body, mac] = tok.split('.');
  const forged = Buffer.from(JSON.stringify({ adminAuthUserId: ADMIN_AUTH, targetEmployeeId: 'x', exp: now + 60 })).toString('base64url');
  assert.equal(verifyClaim(`${forged}.${mac}`, SECRET, ADMIN_AUTH, now), null);
  assert.equal(verifyClaim(`${body}`, SECRET, ADMIN_AUTH, now), null);
  assert.equal(verifyClaim(undefined, SECRET, ADMIN_AUTH, now), null);
  assert.equal(verifyClaim(tok, '', ADMIN_AUTH, now), null);
});

test('only reads reach the brain while viewing as someone', () => {
  assert.equal(brainCallAllowedWhileImpersonating('GET', ['sources']), true);
  assert.equal(brainCallAllowedWhileImpersonating('HEAD', ['sources']), true);
  // Asking Brain is allowed (owner decision 2026-12-14).
  assert.equal(brainCallAllowedWhileImpersonating('POST', ['answer']), true);
  for (const [m, p] of [
    ['POST', ['answer', 'traces']],
    ['POST', ['sources']],
    ['POST', ['map', 'rebuild']],
    ['POST', ['corrections', 'notes']],
    ['POST', ['eval', 'questions']],
    ['DELETE', ['sources', 'x']],
    ['PUT', ['answer']],
    ['PATCH', ['answer']],
  ] as const) {
    assert.equal(brainCallAllowedWhileImpersonating(m, [...p]), false, `${m} ${p.join('/')}`);
  }
});

test('preview requests carry the rendered identity only to Oracle', () => {
  const page = 'https://oracle.example/map';
  const marker = viewAsMarker(staff.id, now + 60);
  const init = { method: 'POST', headers: { 'content-type': 'application/json' } };
  const bound = bindViewAsRequest(page, marker, '/api/brain/answer', init);
  assert.equal(new Headers(bound?.headers).get(VIEW_AS_HEADER), marker);
  assert.equal(new Headers(bound?.headers).get('content-type'), 'application/json');
  assert.equal(bound?.method, 'POST');

  const request = new Request(page, { headers: { 'next-action': 'save' } });
  const action = bindViewAsRequest(page, marker, request);
  assert.equal(new Headers(action?.headers).get(VIEW_AS_HEADER), marker);
  assert.equal(new Headers(action?.headers).get('next-action'), 'save');
  assert.equal(bindViewAsRequest(page, marker, 'https://other.example/map', init), init);
});
