'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const TS = require('../src/Logic.js');

const sha = (t) => crypto.createHash('sha256').update(t, 'utf8').digest('hex');

test('dates: strict parsing, week start for any start day, week dates', () => {
  assert.equal(TS.parseDate('2026-02-30'), null);
  assert.equal(TS.parseDate('2026-2-3'), null);
  assert.equal(TS.isoDate(TS.parseDate('2026-12-16')), '2026-12-16');
  assert.equal(TS.weekStart('2026-12-16'), '2026-12-14');        // Wednesday -> Monday
  assert.equal(TS.weekStart('2026-12-14', 1), '2026-12-14');
  assert.equal(TS.weekStart('2026-12-16', 0), '2026-12-13');     // Sunday weeks
  assert.equal(TS.weekStart('2026-12-12', 6), '2026-12-12');     // Saturday weeks
  assert.deepEqual(TS.weekDates('2026-12-28').slice(-2), ['2027-01-02', '2027-01-03']);  // year boundary
  assert.throws(() => TS.weekStart('nope'), /Invalid date/);
});

test('hours parsing', () => {
  for (const [v, h] of [[7.5, 7.5], ['7.5', 7.5], ['7,5', 7.5], ['7:30', 7.5], ['0:15', 0.25], ['8', 8]]) {
    assert.equal(TS.parseHours(v), h, String(v));
  }
  for (const v of ['', 'abc', '-1', '7:60', '1e3', null, undefined, -2, Infinity, '7.555']) {
    assert.ok(Number.isNaN(TS.parseHours(v)), String(v));
  }
});

const ctx = (over = {}) => ({
  weekStart: '2026-12-14', projects: { GENERAL: { active: true }, OLD: { active: false } },
  maxHoursPerDay: 16, today: '2026-12-16', lockedUntil: '', allowFuture: false, ...over,
});

test('validateWeek accepts a normal week and normalizes rows', () => {
  const r = TS.validateWeek([
    { date: '2026-12-14', project: 'general', hours: '7:30', note: '  standup  ' },
    { date: '', project: '', hours: '', note: '' },   // blank row ignored
  ], ctx());
  assert.deepEqual(r.errors, []);
  assert.deepEqual(r.rows, [{ date: '2026-12-14', project: 'GENERAL', hours: 7.5, note: 'standup' }]);
});

test('validateWeek reports every problem', () => {
  const r = TS.validateWeek([
    { date: '2026-12-21', project: 'GENERAL', hours: 1 },     // outside week
    { date: '2026-12-17', project: 'GENERAL', hours: 1 },     // future
    { date: '2026-12-14', project: 'OLD', hours: 1 },         // closed project
    { date: '2026-12-14', project: 'NOPE', hours: 1 },        // unknown project
    { date: '2026-12-14', project: '', hours: 1 },            // no project
    { date: '2026-12-15', project: 'GENERAL', hours: 'x' },   // bad hours
    { date: '2026-12-15', project: 'GENERAL', hours: 30 },    // > 24 in a row
    { date: '2026-12-16', project: 'GENERAL', hours: 10, note: 'x'.repeat(501) },
    { date: '2026-12-16', project: 'GENERAL', hours: 10 },    // day total 20 > 16
  ], ctx());
  const all = r.errors.join('\n');
  for (const want of ['week starting 2026-12-14', 'in the future', 'is closed', 'unknown project NOPE',
    'choose a project', 'number above 0', 'more than 24 hours', 'longer than 500', 'above the daily limit']) {
    assert.match(all, new RegExp(want), want);
  }
});

test('validateWeek: locked periods, future allowed, empty and oversized weeks', () => {
  assert.match(TS.validateWeek([{ date: '2026-12-14', project: 'GENERAL', hours: 1 }],
    ctx({ lockedUntil: '2026-12-14' })).errors[0], /closed pay period/);
  assert.deepEqual(TS.validateWeek([{ date: '2026-12-18', project: 'GENERAL', hours: 8 }],
    ctx({ allowFuture: true })).errors, []);
  assert.match(TS.validateWeek([], ctx()).errors[0], /at least one row/);
  assert.match(TS.validateWeek('x', ctx()).errors[0], /No rows/);
  const many = Array.from({ length: 101 }, () => ({ date: '2026-12-14', project: 'GENERAL', hours: 0.1 }));
  assert.match(TS.validateWeek(many, ctx()).errors.join(), /at most 100 rows/);
});

test('status transitions', () => {
  assert.equal(TS.nextStatus('none', 'save'), 'draft');
  assert.equal(TS.nextStatus('rejected', 'save'), 'draft');
  assert.equal(TS.nextStatus('draft', 'submit'), 'submitted');
  assert.equal(TS.nextStatus('rejected', 'submit'), 'submitted');
  assert.equal(TS.nextStatus('submitted', 'approve'), 'approved');
  assert.equal(TS.nextStatus('submitted', 'reject'), 'rejected');
  assert.equal(TS.nextStatus('approved', 'reopen'), 'draft');
  assert.throws(() => TS.nextStatus('submitted', 'save'), /can no longer be edited/);
  assert.throws(() => TS.nextStatus('approved', 'save'), /Ask an admin/);
  assert.throws(() => TS.nextStatus('none', 'submit'), /Save the week/);
  assert.throws(() => TS.nextStatus('approved', 'approve'), /Only submitted/);
  assert.throws(() => TS.nextStatus('draft', 'reopen'), /can be reopened/);
  assert.throws(() => TS.nextStatus('mixed', 'approve'), /Only submitted/);
  assert.equal(TS.nextStatus('mixed', 'reopen'), 'draft');      // admins can repair an inconsistent week
  assert.equal(TS.nextStatus('rejected', 'reopen'), 'draft');
});

test('permissions: self-service, managers, no self-approval, admin and payroll powers', () => {
  const admin = { email: 'a@x', role: 'admin', active: true };
  const mgr = { email: 'm@x', role: 'manager', active: true };
  const emp = { email: 'e@x', role: 'employee', active: true, manager: 'M@X' };
  const other = { email: 'o@x', role: 'employee', active: true, manager: 'z@x' };
  const pay = { email: 'p@x', role: 'payroll', active: true };
  assert.ok(TS.canAct(emp, emp, 'save') && TS.canAct(emp, emp, 'submit'));
  assert.ok(!TS.canAct(mgr, emp, 'save'));                       // managers cannot edit someone's time
  assert.ok(TS.canAct(mgr, emp, 'approve') && TS.canAct(mgr, emp, 'reject'));
  assert.ok(!TS.canAct(mgr, other, 'approve'));                  // not their report
  assert.ok(!TS.canAct(mgr, { ...mgr, manager: 'm@x' }, 'approve'));  // own manager field cannot self-approve
  assert.ok(TS.canAct(admin, other, 'approve') && !TS.canAct(admin, admin, 'approve'));
  assert.ok(TS.canAct(admin, emp, 'reopen') && !TS.canAct(mgr, emp, 'reopen'));
  assert.ok(TS.canAct(pay, pay, 'export') && TS.canAct(admin, admin, 'export') && !TS.canAct(mgr, mgr, 'export'));
  assert.ok(TS.canAct(pay, emp, 'view') && !TS.canAct(other, emp, 'view'));
  assert.ok(!TS.canAct({ ...emp, active: false }, emp, 'save'));
  assert.ok(!TS.canAct(emp, emp, 'fly'));
});

test('payroll summary counts approved time only and lists unapproved weeks', () => {
  const entries = [
    { employee: 'e@x', week_start: '2026-12-07', date: '2026-12-07', project: 'A', hours: 8, status: 'approved' },
    { employee: 'e@x', week_start: '2026-12-07', date: '2026-12-08', project: 'B', hours: 4.5, status: 'approved' },
    { employee: 'E@X', week_start: '2026-12-07', date: '2026-12-09', project: 'A', hours: 1, status: 'approved' },
    { employee: 'o@x', week_start: '2026-12-07', date: '2026-12-07', project: 'A', hours: 8, status: 'submitted' },
    { employee: 'o@x', week_start: '2026-12-07', date: '2026-12-08', project: 'A', hours: 8, status: 'rejected' },
    { employee: 'e@x', week_start: '2026-11-30', date: '2026-11-30', project: 'A', hours: 8, status: 'approved' },
  ];
  const s = TS.payrollSummary(entries, [{ email: 'e@x', name: 'Eve', employee_id: 'E1', cost_center: 'ENG' }],
    '2026-12-01', '2026-12-13');
  assert.deepEqual(s.rows, [{ employee_id: 'E1', email: 'e@x', name: 'Eve', cost_center: 'ENG', hours: 13.5,
    projects: 'A 9; B 4.5' }]);
  // Every week that is not approved is flagged, returned (rejected) ones included.
  assert.deepEqual(s.pending.map((p) => p.employee + ' ' + p.week_start), ['o@x 2026-12-07']);
});

test('CSV cells are quoted and formula-safe', () => {
  assert.equal(TS.csvCell('=1+1'), "'=1+1");
  assert.equal(TS.csvCell('@SUM(A1)'), "'@SUM(A1)");
  assert.equal(TS.csvCell(-3), '-3');                  // numbers stay numbers
  assert.equal(TS.csvCell('a,"b"'), '"a,""b"""');
  assert.equal(TS.csvCell('-x\ny'), '"\'-x\ny"');
  assert.equal(TS.toCsv(['a', 'b'], [{ a: 1, b: null }]), 'a,b\n1,\n');
});

test('audit hash chain detects edits, deletions and reordering', () => {
  const rows = [];
  let prev = '';
  for (let i = 0; i < 4; i++) {
    const r = { timestamp: 't' + i, actor: 'a@x', action: 'save', subject: 's' + i, details: '{}' };
    r.hash = TS.auditHash(prev, [r.timestamp, r.actor, r.action, r.subject, r.details], sha);
    prev = r.hash;
    rows.push(r);
  }
  assert.equal(TS.verifyAuditChain(rows, sha), -1);
  assert.equal(TS.verifyAuditChain([rows[0], rows[2], rows[3]], sha), 1);           // deleted row
  assert.equal(TS.verifyAuditChain([rows[1], rows[0], rows[2]], sha), 0);           // reordered
  assert.equal(TS.verifyAuditChain(rows.map((r, i) => (i === 2 ? { ...r, actor: 'x' } : r)), sha), 2);  // edited
  const head = { count: 4, hash: rows[3].hash };
  assert.equal(TS.verifyAuditChain(rows, sha, head), -1);
  assert.equal(TS.verifyAuditChain(rows.slice(0, 2), sha, head), 2);  // rows deleted from the end
});
