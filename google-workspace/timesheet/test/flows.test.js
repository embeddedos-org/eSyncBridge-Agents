'use strict';
/** End-to-end flows through the real Code.js against the fake Google services in harness.js. */
const test = require('node:test');
const assert = require('node:assert/strict');
const { makeEnv, orgEnv } = require('./harness');

const WEEK = '2026-12-14';  // the harness's "today" is Wednesday 2026-12-16
const row = (date, hours, project = 'GENERAL', note = '') => ({ date, project, hours, note });

test('setup creates sheets, defaults, first admin and an append-only audit sheet', () => {
  const env = makeEnv({ user: 'owner@acme.test' });
  assert.match(env.app.setup(), /Ready/);
  for (const n of ['Settings', 'Employees', 'Projects', 'Entries', 'Audit']) assert.ok(env.sheet(n), n);
  assert.deepEqual(env.table('Employees')[0].role, 'admin');
  assert.deepEqual(env.table('Projects').map((p) => p.code), ['GENERAL', 'LEAVE']);
  const prot = env.sheet('Audit').protection;
  assert.deepEqual(prot.editors, ['owner@acme.test']);  // only the admin who ran setup (and deploys)
  assert.equal(prot.domainEdit, false);
  assert.equal(env.sheet('Entries').formats['2,4'], '@');  // date column is plain text
  env.app.setup();  // idempotent: no duplicate defaults or admins
  assert.equal(env.table('Employees').length, 1);
  assert.equal(env.table('Settings').filter((s) => s.key === 'locked_until').length, 1);
});

test('setup and verifyAudit cannot be triggered through the web app or by non-admins', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  assert.throws(() => env.app.setup(), /spreadsheet menu/);
  assert.throws(() => env.app.verifyAudit(), /spreadsheet menu/);
  env.as('eve@acme.test');
  assert.throws(() => env.app.setup(), /Only timesheet admins/);
});

test('full week: save, submit (manager emailed), approve; audit chain stays valid', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  const boot = env.app.getBootstrap();
  assert.equal(boot.currentWeek, WEEK);
  assert.equal(boot.canApprove, false);
  assert.deepEqual(boot.projects.map((p) => p.code), ['GENERAL', 'LEAVE']);  // closed projects hidden

  const saved = env.app.saveWeek(WEEK, [row('2026-12-14', '7:30', 'general', 'standup'), row('2026-12-15', 8)]);
  assert.deepEqual(saved, { ok: true, status: 'draft', hours: 15.5 });
  let w = env.app.getWeek(WEEK);
  assert.equal(w.status, 'draft');
  assert.deepEqual(w.rows.map((r) => [r.date, r.hours]), [['2026-12-14', 7.5], ['2026-12-15', 8]]);

  // Saving again replaces the draft rather than duplicating it.
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  assert.equal(env.table('Entries').length, 1);

  assert.deepEqual(env.app.submitWeek(WEEK), { ok: true, status: 'submitted' });
  assert.equal(env.mail.length, 1);
  assert.equal(env.mail[0].to, 'mia@acme.test');
  assert.throws(() => env.app.saveWeek(WEEK, [row('2026-12-14', 9)]), /can no longer be edited/);

  env.viaWebApp('mia@acme.test');
  assert.equal(env.app.getBootstrap().canApprove, true);
  const pending = env.app.listPending();
  assert.deepEqual(pending.map((p) => [p.employee, p.weekStart, p.hours]), [['eve@acme.test', WEEK, 8]]);
  assert.equal(env.app.getWeek(WEEK, 'eve@acme.test').status, 'submitted');  // approver can view
  assert.deepEqual(env.app.decide('eve@acme.test', WEEK, 'approve', ''), { ok: true, status: 'approved' });
  const e = env.table('Entries')[0];
  assert.equal(e.status, 'approved');
  assert.equal(e.approver, 'mia@acme.test');
  assert.deepEqual(env.app.listPending(), []);

  env.as('owner@acme.test');
  assert.match(env.app.verifyAudit(), /intact: \d+ entries/);
  const actions = env.table('Audit').map((a) => a.action);
  assert.deepEqual(actions.slice(-4), ['save', 'save', 'submit', 'approve']);
});

test('rejection needs a reason, emails the employee, and the week can be fixed and resubmitted', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  env.app.submitWeek(WEEK);
  env.viaWebApp('mia@acme.test');
  assert.throws(() => env.app.decide('eve@acme.test', WEEK, 'reject', '  '), /Give a reason/);
  env.app.decide('eve@acme.test', WEEK, 'reject', 'Wrong project');
  assert.equal(env.mail.at(-1).to, 'eve@acme.test');
  env.viaWebApp('eve@acme.test');
  const w = env.app.getWeek(WEEK);
  assert.equal(w.status, 'rejected');
  assert.equal(w.reason, 'Wrong project');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8, 'LEAVE')]);
  assert.equal(env.app.submitWeek(WEEK).status, 'submitted');
});

test('who may do what through the web app', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  env.app.submitWeek(WEEK);

  env.viaWebApp('sam@acme.test');  // a peer
  assert.throws(() => env.app.getWeek(WEEK, 'eve@acme.test'), /Not allowed/);
  assert.throws(() => env.app.decide('eve@acme.test', WEEK, 'approve'), /cannot approve/);
  assert.deepEqual(env.app.listPending(), []);
  assert.throws(() => env.app.exportPayroll('2026-12-01', '2026-12-31'), /Only payroll or admin/);
  assert.throws(() => env.app.reopenWeek('eve@acme.test', WEEK, 'x'), /Only admins/);

  env.viaWebApp('old@acme.test');  // inactive
  assert.throws(() => env.app.getBootstrap(), /not set up/);
  env.viaWebApp('stranger@other.test');
  assert.throws(() => env.app.getBootstrap(), /not set up/);
  env.viaWebApp('');  // outside the domain: Apps Script returns no email
  assert.throws(() => env.app.getBootstrap(), /Sign in/);

  env.viaWebApp('mia@acme.test');  // a manager cannot approve their own week
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  env.app.submitWeek(WEEK);
  assert.throws(() => env.app.decide('mia@acme.test', WEEK, 'approve'), /cannot approve/);
  assert.throws(() => env.app.decide('eve@acme.test', WEEK, 'maybe'), /Unknown decision/);
  assert.throws(() => env.app.getWeek('2026-12-15'), /Invalid week/);  // not a week start
});

test('admin reopen, pay-period lock, and payroll export', () => {
  const env = orgEnv();
  for (const who of ['eve@acme.test', 'sam@acme.test']) {
    env.viaWebApp(who);
    env.app.saveWeek(WEEK, [row('2026-12-14', 8, 'GENERAL', '=HYPERLINK("http://evil")'), row('2026-12-15', 4, 'LEAVE')]);
    env.app.submitWeek(WEEK);
  }
  env.viaWebApp('mia@acme.test');
  env.app.decide('eve@acme.test', WEEK, 'approve', '');

  env.viaWebApp('pat@acme.test');
  const r = env.app.exportPayroll('2026-12-01', '2026-12-31');
  assert.deepEqual(r.rows.map((x) => [x.email, x.hours, x.projects]), [['eve@acme.test', 12, 'GENERAL 8; LEAVE 4']]);
  assert.deepEqual(r.pending.map((p) => p.employee), ['sam@acme.test']);
  assert.equal(env.files.length, 0);  // nothing in the deployer's Drive: the browser downloads the CSV
  assert.equal(r.filename, 'payroll-2026-12-01-2026-12-31.csv');
  assert.match(r.csv, /^employee_id,email,name,cost_center,hours,projects\nE3,eve@acme.test,/);
  assert.ok(env.sheet('Payroll 2026-12-01 2026-12-31'));
  assert.throws(() => env.app.exportPayroll('2026-12-31', '2026-12-01'), /valid date range/);
  // The formula-looking note was stored as text, never as a formula (the fake throws on unsafe writes).
  assert.equal(env.table('Entries')[0].note, '=HYPERLINK("http://evil")');

  env.viaWebApp('owner@acme.test');
  assert.equal(env.app.reopenWeek('eve@acme.test', WEEK, 'typo').status, 'draft');
  env.app.decide('sam@acme.test', WEEK, 'approve', '');
  env.sheet('Settings').appendRow(['locked_until', '2026-12-14', '']);
  env.viaWebApp('eve@acme.test');
  assert.throws(() => env.app.saveWeek(WEEK, [row('2026-12-14', 7)]), /closed pay period/);  // existing rows locked
  env.viaWebApp('sam@acme.test');
  const res = env.app.saveWeek('2026-12-07', [row('2026-12-08', 7)]);  // a new week in the closed period
  assert.equal(res.ok, false);
  assert.match(res.errors[0], /closed pay period/);
  env.viaWebApp('owner@acme.test');
  assert.throws(() => env.app.reopenWeek('sam@acme.test', WEEK, 'late'), /closed pay period/);
});

test('audit verification catches tampering', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  env.app.submitWeek(WEEK);
  env.as('owner@acme.test');
  assert.match(env.app.verifyAudit(), /intact/);
  const audit = env.sheet('Audit');
  audit.rows[2][3] = 'someone-else@acme.test ' + WEEK;  // edit a past entry by hand
  assert.match(env.app.verifyAudit(), /modified at data row 2/);
});

test('mail failures never block a submit', () => {
  const env = orgEnv();
  env.ctx.MailApp.sendEmail = () => { throw new Error('quota exceeded'); };
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  assert.equal(env.app.submitWeek(WEEK).status, 'submitted');
});

test('doGet serves the page and onOpen adds the menu', () => {
  const env = makeEnv({ menu: true });
  assert.equal(env.app.doGet().file, 'Index');
  env.app.onOpen();
});


// ---- regressions from the independent review ---------------------------------------------------------------------

test('a closed pay period cannot be approved, returned, or wiped by a re-save', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8), row('2026-12-15', 8)]);
  env.app.submitWeek(WEEK);
  env.viaWebApp('sam@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 6), row('2026-12-15', 6)]);
  env.app.submitWeek(WEEK);
  env.viaWebApp('mia@acme.test');
  env.app.decide('sam@acme.test', WEEK, 'reject', 'fix it');
  env.sheet('Settings').appendRow(['locked_until', '2026-12-14', '']);
  assert.throws(() => env.app.decide('eve@acme.test', WEEK, 'approve', ''), /closed pay period/);
  assert.throws(() => env.app.decide('eve@acme.test', WEEK, 'reject', 'x'), /closed pay period/);
  env.viaWebApp('sam@acme.test');  // returned week straddling the lock: re-saving only Tuesday must not delete Monday
  assert.throws(() => env.app.saveWeek(WEEK, [row('2026-12-15', 8)]), /closed pay period/);
  assert.deepEqual(env.table('Entries').filter((e) => e.employee === 'sam@acme.test').map((e) => e.date),
    ['2026-12-14', '2026-12-15']);
});

test('date-like notes and reasons stay text through save, submit, approve and getWeek', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 1, 'GENERAL', '12/8'), row('2026-12-14', 1, 'GENERAL', '7:30'),
    row('2026-12-15', 1, 'GENERAL', 'Dec 8')]);
  env.app.submitWeek(WEEK);
  env.viaWebApp('mia@acme.test');
  env.app.decide('eve@acme.test', WEEK, 'reject', '12/9');
  env.viaWebApp('eve@acme.test');
  const w = env.app.getWeek(WEEK);
  assert.deepEqual(w.rows.map((r) => r.note), ['12/8', '7:30', 'Dec 8']);
  assert.equal(w.reason, '12/9');
  for (const e of env.table('Entries')) {
    for (const [k, v] of Object.entries(e)) assert.ok(!(v instanceof Date) || k === 'hours', `${k} became a Date`);
  }
});

test('payroll lists returned weeks as not included', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  env.app.submitWeek(WEEK);
  env.viaWebApp('mia@acme.test');
  env.app.decide('eve@acme.test', WEEK, 'reject', 'redo');
  env.viaWebApp('pat@acme.test');
  const r = env.app.exportPayroll('2026-12-01', '2026-12-31');
  assert.deepEqual(r.pending.map((p) => [p.employee, p.status]), [['eve@acme.test', 'rejected']]);
});

test('audit verification detects rows deleted from the end', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  env.app.submitWeek(WEEK);
  env.as('owner@acme.test');
  assert.match(env.app.verifyAudit(), /intact/);
  env.sheet('Audit').rows.splice(-2, 2);
  assert.match(env.app.verifyAudit(), /missing from the end/);
});

test('changing week_start_day does not strand existing weeks', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8)]);
  env.app.submitWeek(WEEK);
  env.sheet('Settings').appendRow(['week_start_day', '0', '']);  // switch to Sunday weeks
  env.viaWebApp('mia@acme.test');
  assert.equal(env.app.getWeek(WEEK, 'eve@acme.test').status, 'submitted');
  assert.equal(env.app.decide('eve@acme.test', WEEK, 'approve', '').status, 'approved');
  env.viaWebApp('eve@acme.test');
  assert.throws(() => env.app.saveWeek('2026-12-21', [row('2026-12-21', 1)]), /Invalid week/);  // new weeks: Sunday
});

test('getWeek does not reveal who is in the Employees sheet', () => {
  const env = orgEnv();
  env.viaWebApp('sam@acme.test');
  assert.throws(() => env.app.getWeek(WEEK, 'eve@acme.test'), /^Error: Not allowed\.$/);
  assert.throws(() => env.app.getWeek(WEEK, 'ceo@acme.test'), /^Error: Not allowed\.$/);
});

test('an admin can repair an inconsistent (mixed) week', () => {
  const env = orgEnv();
  env.viaWebApp('eve@acme.test');
  env.app.saveWeek(WEEK, [row('2026-12-14', 8), row('2026-12-15', 8)]);
  env.app.submitWeek(WEEK);
  env.sheet('Entries').rows[1][7] = 'approved';  // someone edited one row by hand
  env.viaWebApp('owner@acme.test');
  assert.equal(env.app.reopenWeek('eve@acme.test', WEEK, 'repair').status, 'draft');
});
