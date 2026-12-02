import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  questionRouting,
  type ApproverEntry,
  type ApproverLoad,
  type Approvers,
} from '../app/map/_components/eval-routing.ts';

const fallback = { employee_id: 'default', division: null, is_default: true };
const division = { employee_id: 'north', division: 'North', is_default: false, name: 'North lead' };
const employees = [{ id: 'default', name: 'Department lead' }];

function loaded(approvers: ApproverEntry[], directory?: Approvers['employees']): ApproverLoad {
  return {
    status: 'ready',
    data: {
      departments: [{ function_id: 'dept', key: 'dept', name: 'Department', approvers }],
      employees: directory,
    },
  };
}

test('assigned drafts show their non-admin approver where they go', () => {
  assert.equal(questionRouting('dept', 'North', null, true), 'Goes to: you');
  assert.equal(questionRouting('dept', 'North', null, false), null);
});

test('unscoped questions have no routing label', () => {
  assert.equal(questionRouting(null, null, loaded([]), false), null);
});

test('loading, failed lookup, and no assignment have distinct labels', () => {
  assert.equal(questionRouting('dept', null, { status: 'loading' }, false), 'Loading approver…');
  assert.equal(
    questionRouting('dept', null, { status: 'error', message: '502' }, false),
    'Could not load approver',
  );
  assert.equal(
    questionRouting('dept', null, loaded([]), false),
    'Goes to: nobody yet — no approver set',
  );
});

test('exact division wins and an unlisted division identifies the default', () => {
  const routing = loaded([fallback, division], employees);
  assert.equal(questionRouting('dept', 'North', routing, false), 'Goes to: North lead');
  assert.equal(
    questionRouting('dept', 'South', routing, false),
    'Goes to: Department lead (department default)',
  );
  assert.equal(questionRouting('dept', null, routing, false), 'Goes to: Department lead');
});

test('an omitted directory preserves known names and confirms unnamed assignments', () => {
  const routing = loaded([fallback, division]);
  assert.equal(questionRouting('dept', 'North', routing, false), 'Goes to: North lead');
  assert.equal(
    questionRouting('dept', null, routing, false),
    'Goes to: assigned approver (name unavailable)',
  );
});
