/**
 * eSyncBridge Timesheet for Google Workspace: free, runs on your existing Workspace licences.
 *
 * A container-bound Apps Script web app on a Google Sheet that only admins can open. Deploy it as
 * "Execute as: Me" + "Who has access: Anyone within <your domain>": employees use the web app and never get access
 * to the spreadsheet, so they cannot change anyone's rows. The caller is identified with
 * Session.getActiveUser() (works for users in the deployer's own domain).
 *
 * Security notes:
 * - Every function without a trailing underscore can be called from the browser with google.script.run, so each
 *   one checks who is calling. Internal helpers end with "_" (Apps Script hides those from clients).
 * - Mutations take a script lock so two people saving at once cannot interleave.
 * - Every change is appended to the Audit sheet with a hash chained to the previous row (tamper-evident).
 */

var SHEETS = {
  settings: { name: 'Settings', header: ['key', 'value', 'help'] },
  employees: {
    name: 'Employees',
    header: ['email', 'name', 'manager_email', 'role', 'active', 'employee_id', 'cost_center']
  },
  projects: { name: 'Projects', header: ['code', 'name', 'active', 'billable'] },
  entries: {
    name: 'Entries',
    header: ['entry_id', 'employee', 'week_start', 'date', 'project', 'hours', 'note', 'status', 'updated_at',
             'approver', 'decided_at', 'reason']
  },
  audit: { name: 'Audit', header: ['timestamp', 'actor', 'action', 'subject', 'details', 'hash'] }
};

var DEFAULT_SETTINGS = [
  ['organization', 'My organization', 'Shown in the app header'],
  ['week_start_day', '1', '0 = Sunday, 1 = Monday ... 6 = Saturday'],
  ['max_hours_per_day', '16', 'A day above this total cannot be saved'],
  ['locked_until', '', 'Dates on or before this (YYYY-MM-DD) cannot be changed: set it when a pay period closes'],
  ['notify_by_email', 'TRUE', 'Email managers on submit and employees on reject (uses your Workspace mail quota)'],
  ['allow_future_dates', 'FALSE', 'Allow logging time on future dates (e.g. planned leave)']
];

// ---- web app ---------------------------------------------------------------------------------------------------

function doGet() {
  return HtmlService.createHtmlOutputFromFile('Index')
    .setTitle('Timesheet')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

/** Everything the page needs on load: who you are, projects, this week, and what you may do. */
function getBootstrap() {
  var me = caller_();
  var settings = settings_();
  var today = today_();
  return {
    organization: settings.organization,
    me: { email: me.email, name: me.name, role: me.role },
    canApprove: me.role === 'admin' || employees_().some(function (e) {
      return TS.normEmail(e.manager_email) === me.email && e.active;
    }),
    canExport: TS.canAct(me, me, 'export'),
    today: today,
    currentWeek: TS.weekStart(today, settings.week_start_day),
    projects: projects_().filter(function (p) { return p.active; }).map(function (p) {
      return { code: p.code, name: p.name };
    }),
    lockedUntil: settings.locked_until
  };
}

/** One week of the caller's own time (or, for approvers, of someone they approve). */
function getWeek(weekStart, employeeEmail) {
  var me = caller_();
  var ws = checkDate_(weekStart);
  var owner = employeeEmail ? findEmployee_(employeeEmail) : me;
  // Same answer for "no such person" and "not yours", so the employee list cannot be probed.
  if (!owner || !TS.canAct(me, owner, 'view')) throw new Error('Not allowed.');
  if (!weekRows_(owner.email, ws).length) checkWeekStart_(ws);
  var rows = weekRows_(owner.email, ws).map(function (x) { return x.record; });
  return {
    employee: owner.email, weekStart: ws, dates: TS.weekDates(ws), status: TS.weekStatus(rows),
    reason: rows.length ? rows[0].reason : '',
    rows: rows.map(function (r) { return { date: r.date, project: r.project, hours: r.hours, note: r.note }; })
  };
}

/** Save the caller's week as a draft (replaces the draft rows of that week). */
function saveWeek(weekStart, rows) {
  return withLock_(function () {
    var me = caller_();
    var ws = checkDate_(weekStart);
    var existing = weekRows_(me.email, ws);
    if (!existing.length) checkWeekStart_(ws);  // new weeks follow the current week_start_day setting
    TS.nextStatus(TS.weekStatus(existing.map(function (x) { return x.record; })), 'save');
    checkNotLocked_(existing);  // saving replaces the week's rows: never delete rows on closed dates
    var settings = settings_();
    var result = TS.validateWeek(rows, {
      weekStart: ws, projects: projectIndex_(), maxHoursPerDay: Number(settings.max_hours_per_day) || 24,
      today: today_(), lockedUntil: settings.locked_until, allowFuture: settings.allow_future_dates === 'TRUE'
    });
    if (result.errors.length) return { ok: false, errors: result.errors };
    deleteRows_(SHEETS.entries.name, existing.map(function (x) { return x.row; }));
    var now = new Date().toISOString();
    var sheet = sheet_(SHEETS.entries.name);
    result.rows.forEach(function (r) {
      appendText_(sheet, [Utilities.getUuid(), me.email, ws, r.date, r.project, r.hours, safeText_(r.note), 'draft',
                          now, '', '', ''], ['hours']);
    });
    var total = result.rows.reduce(function (a, r) { return a + r.hours; }, 0);
    audit_(me.email, 'save', me.email + ' ' + ws, { rows: result.rows.length, hours: TS.round2(total) });
    return { ok: true, status: 'draft', hours: TS.round2(total) };
  });
}

/** Submit the caller's saved week for approval. */
function submitWeek(weekStart) {
  return withLock_(function () {
    var me = caller_();
    var ws = checkDate_(weekStart);
    var existing = weekRows_(me.email, ws);
    var next = TS.nextStatus(TS.weekStatus(existing.map(function (x) { return x.record; })), 'submit');
    checkNotLocked_(existing);
    setStatus_(existing, next, {});
    audit_(me.email, 'submit', me.email + ' ' + ws, { rows: existing.length });
    if (me.manager_email && settings_().notify_by_email === 'TRUE') {
      notify_(me.manager_email, 'Timesheet submitted: ' + (me.name || me.email) + ', week of ' + ws,
              (me.name || me.email) + ' submitted the timesheet for the week of ' + ws + '.\n\nOpen the timesheet app to ' +
              'approve or reject it: ' + appUrl_());
    }
    return { ok: true, status: next };
  });
}

/** Submitted weeks the caller can approve. */
function listPending() {
  var me = caller_();
  var people = {};
  employees_().forEach(function (e) { people[TS.normEmail(e.email)] = e; });
  var weeks = {};
  readTable_(SHEETS.entries.name).forEach(function (x) {
    var r = x.record;
    if (r.status !== 'submitted') return;
    var owner = people[TS.normEmail(r.employee)];
    if (!owner || !TS.canAct(me, toActor_(owner), 'approve')) return;
    var key = TS.normEmail(r.employee) + '|' + r.week_start;
    var w = weeks[key] || (weeks[key] = { employee: TS.normEmail(r.employee), name: owner.name,
                                         weekStart: r.week_start, hours: 0, rows: 0 });
    w.hours = TS.round2(w.hours + Number(r.hours));
    w.rows += 1;
  });
  return Object.keys(weeks).sort().map(function (k) { return weeks[k]; });
}

/** Approve or reject a submitted week of someone the caller approves. decision: "approve" | "reject". */
function decide(employeeEmail, weekStart, decision, reason) {
  return withLock_(function () {
    var me = caller_();
    if (decision !== 'approve' && decision !== 'reject') throw new Error('Unknown decision.');
    var owner = findEmployee_(employeeEmail);
    var ws = checkDate_(weekStart);
    if (!owner || !TS.canAct(me, owner, decision)) throw new Error('You cannot ' + decision + ' this timesheet.');
    var why = String(reason || '').trim().slice(0, 500);
    if (decision === 'reject' && !why) throw new Error('Give a reason when rejecting.');
    var existing = weekRows_(owner.email, ws);
    var next = TS.nextStatus(TS.weekStatus(existing.map(function (x) { return x.record; })), decision);
    checkNotLocked_(existing);
    setStatus_(existing, next, { approver: me.email, decided_at: new Date().toISOString(), reason: why });
    audit_(me.email, decision, owner.email + ' ' + ws, { rows: existing.length, reason: why });
    if (decision === 'reject' && settings_().notify_by_email === 'TRUE') {
      notify_(owner.email, 'Timesheet returned: week of ' + ws,
              'Your timesheet for the week of ' + ws + ' was returned by ' + me.email + '.\n\nReason: ' + why +
              '\n\nFix it and submit again: ' + appUrl_());
    }
    return { ok: true, status: next };
  });
}

/** Admin: reopen a submitted or approved week so the employee can change it. */
function reopenWeek(employeeEmail, weekStart, reason) {
  return withLock_(function () {
    var me = caller_();
    var owner = findEmployee_(employeeEmail);
    var ws = checkDate_(weekStart);
    if (!owner || !TS.canAct(me, owner, 'reopen')) throw new Error('Only admins can reopen a week.');
    var existing = weekRows_(owner.email, ws);
    var next = TS.nextStatus(TS.weekStatus(existing.map(function (x) { return x.record; })), 'reopen');
    checkNotLocked_(existing);
    setStatus_(existing, next, { approver: '', decided_at: '', reason: String(reason || '').slice(0, 500) });
    audit_(me.email, 'reopen', owner.email + ' ' + ws, { reason: String(reason || '').slice(0, 500) });
    return { ok: true, status: next };
  });
}

/**
 * Payroll / admin: approved hours per employee for [from, to]. Returns the totals, the CSV (downloaded by the
 * browser) and every week in the period that is not approved yet; also writes a "Payroll <from> <to>" tab in the
 * sheet for admins.
 */
function exportPayroll(from, to) {
  return withLock_(function () {
    var me = caller_();
    if (!TS.canAct(me, me, 'export')) throw new Error('Only payroll or admin users can export.');
    if (!TS.parseDate(from) || !TS.parseDate(to) || from > to) throw new Error('Choose a valid date range.');
    var entries = readTable_(SHEETS.entries.name).map(function (x) { return x.record; });
    var summary = TS.payrollSummary(entries, employees_(), from, to);
    var header = ['employee_id', 'email', 'name', 'cost_center', 'hours', 'projects'];
    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var tabName = 'Payroll ' + from + ' ' + to;
    var tab = ss.getSheetByName(tabName) || ss.insertSheet(tabName);
    tab.clear();
    var values = [header].concat(summary.rows.map(function (r) {
      return header.map(function (h) { return h === 'hours' ? r[h] : safeText_(r[h]); });
    }));
    tab.getRange(1, 1, values.length, header.length).setValues(values);
    audit_(me.email, 'export', from + ' ' + to, { employees: summary.rows.length, pending: summary.pending.length });
    // The CSV goes straight to the requesting browser as a download: a Drive file created here would belong to
    // the deployer and be unreadable for payroll users.
    return { ok: true, rows: summary.rows, pending: summary.pending, csv: TS.toCsv(header, summary.rows),
             filename: 'payroll-' + from + '-' + to + '.csv', tab: tabName };
  });
}

// ---- spreadsheet menu (admins working directly in the sheet) -------------------------------------------------------

function onOpen() {
  SpreadsheetApp.getUi().createMenu('Timesheet')
    .addItem('Set up / repair sheets', 'setup')
    .addItem('Verify audit log', 'verifyAudit')
    .addToUi();
}

/**
 * Create the sheets, defaults and protections. Run it from the menu as the spreadsheet owner. The first run makes
 * the person running it the first admin.
 */
function setup() {
  return withLock_(setupLocked_);
}

function setupLocked_() {
  var me = directAdmin_(true);
  Object.keys(SHEETS).forEach(function (k) {
    var def = SHEETS[k];
    var s = sheet_(def.name);
    if (s.getLastRow() === 0) {
      s.appendRow(def.header);
      s.setFrozenRows(1);
    }
  });
  plainText_();
  var settingsSheet = sheet_(SHEETS.settings.name);
  var have = readTable_(SHEETS.settings.name).map(function (x) { return x.record.key; });
  DEFAULT_SETTINGS.forEach(function (row) {
    if (have.indexOf(row[0]) < 0) settingsSheet.appendRow(row);
  });
  if (!employees_().length) {
    sheet_(SHEETS.employees.name).appendRow([me, me, '', 'admin', true, '', '']);
  }
  if (!projects_().length) {
    sheet_(SHEETS.projects.name).appendRow(['GENERAL', 'General work', true, false]);
    sheet_(SHEETS.projects.name).appendRow(['LEAVE', 'Leave / holiday', true, false]);
  }
  var protection = sheet_(SHEETS.audit.name).protect().setDescription('Audit log: append-only (script)');
  // Keep the admin running setup (who must also deploy the web app) as an editor, so the script can append;
  // Google requires this before removing others when edit access comes from a group.
  protection.addEditor(me);
  protection.removeEditors(protection.getEditors().filter(function (u) {
    return TS.normEmail(u.getEmail()) !== me;
  }));
  if (protection.canDomainEdit()) protection.setDomainEdit(false);
  audit_(me, 'setup', 'sheets', {});
  return 'Ready. Add people to Employees and projects to Projects, then deploy the web app.';
}

/** Check that no audit row was edited, removed or reordered. */
function verifyAudit() {
  directAdmin_(false);
  var rows = readTable_(SHEETS.audit.name).map(function (x) { return x.record; });
  var props = PropertiesService.getScriptProperties();
  var head = props.getProperty('audit_head') ? { count: props.getProperty('audit_count'),
                                                 hash: props.getProperty('audit_head') } : null;
  var bad = TS.verifyAuditChain(rows, sha256Hex_, head);
  var msg;
  if (bad < 0) msg = 'Audit log intact: ' + rows.length + ' entries.';
  else if (bad === rows.length) msg = 'Audit log was modified: entries are missing from the end (expected ' +
    head.count + ', found ' + rows.length + ').';
  else msg = 'Audit log was modified at data row ' + (bad + 1) + ' (sheet row ' + (bad + 2) + ').';
  try { SpreadsheetApp.getUi().alert(msg); } catch (e) { /* not running in the sheet UI */ }
  return msg;
}

// ---- internals (trailing underscore: not callable from the browser) ------------------------------------------------

function caller_() {
  var email = TS.normEmail(Session.getActiveUser().getEmail());
  if (!email) throw new Error('Sign in with your organization account to use the timesheet.');
  var e = employees_().filter(function (x) { return TS.normEmail(x.email) === email; })[0];
  if (!e || !e.active) throw new Error('You are not set up in the timesheet yet. Ask your administrator.');
  return toActor_(e);
}

/** Menu-only admin check: refuses calls made through the web app on someone else's behalf. */
function directAdmin_(allowBootstrap) {
  var active = TS.normEmail(Session.getActiveUser().getEmail());
  var effective = TS.normEmail(Session.getEffectiveUser().getEmail());
  if (!active || active !== effective) throw new Error('Run this from the spreadsheet menu.');
  var hasEmployees = !!SpreadsheetApp.getActiveSpreadsheet().getSheetByName(SHEETS.employees.name);
  var admins = hasEmployees ? employees_().filter(function (e) { return e.role === 'admin' && e.active; }) : [];
  if (allowBootstrap && !admins.length) return active;
  if (admins.some(function (e) { return TS.normEmail(e.email) === active; })) return active;
  throw new Error('Only timesheet admins can do this.');
}

function toActor_(e) {
  return { email: TS.normEmail(e.email), name: e.name, role: e.role, active: e.active,
           manager: TS.normEmail(e.manager_email), manager_email: TS.normEmail(e.manager_email) };
}

function findEmployee_(email) {
  var key = TS.normEmail(email);
  var e = employees_().filter(function (x) { return TS.normEmail(x.email) === key; })[0];
  return e ? toActor_(e) : null;
}

function employees_() {
  return readTable_(SHEETS.employees.name).map(function (x) {
    var r = x.record;
    var role = String(r.role || 'employee').trim().toLowerCase();
    return { email: TS.normEmail(r.email), name: String(r.name || ''), manager_email: TS.normEmail(r.manager_email),
             role: TS.ROLES.indexOf(role) >= 0 ? role : 'employee', active: truthy_(r.active),
             employee_id: String(r.employee_id || ''), cost_center: String(r.cost_center || '') };
  }).filter(function (e) { return e.email; });
}

function projects_() {
  return readTable_(SHEETS.projects.name).map(function (x) {
    return { code: String(x.record.code || '').trim().toUpperCase(), name: String(x.record.name || ''),
             active: truthy_(x.record.active) };
  }).filter(function (p) { return p.code; });
}

function projectIndex_() {
  var out = {};
  projects_().forEach(function (p) { out[p.code] = { active: p.active }; });
  return out;
}

function settings_() {
  var out = {};
  DEFAULT_SETTINGS.forEach(function (r) { out[r[0]] = r[1]; });
  readTable_(SHEETS.settings.name).forEach(function (x) {
    if (x.record.key) out[String(x.record.key)] = cellText_(x.record.value);
  });
  out.week_start_day = Math.min(6, Math.max(0, parseInt(out.week_start_day, 10) || 0));
  out.notify_by_email = String(out.notify_by_email).toUpperCase();
  out.allow_future_dates = String(out.allow_future_dates).toUpperCase();
  if (out.locked_until && !TS.parseDate(out.locked_until)) out.locked_until = '';
  return out;
}

function truthy_(v) {
  return v === true || /^(true|yes|1)$/i.test(String(v).trim());
}

/** Sheets turns typed dates into Date objects; store and compare calendar dates as YYYY-MM-DD text. */
function cellText_(v) {
  if (v instanceof Date) return Utilities.formatDate(v, sheetTimeZone_(), 'yyyy-MM-dd');
  return v === undefined || v === null ? '' : String(v);
}

/** Text written into cells must not be read as a formula (e.g. a note starting with "="). */
function safeText_(v) {
  var s = v === undefined || v === null ? '' : String(v);
  return /^[=+\-@]/.test(s) ? "'" + s : s;
}

function today_() {
  return Utilities.formatDate(new Date(), sheetTimeZone_(), 'yyyy-MM-dd');
}

/** The spreadsheet's time zone (File > Settings): typed dates in the sheet are interpreted in it. */
function sheetTimeZone_() {
  return SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone() || Session.getScriptTimeZone();
}

function checkDate_(d) {
  if (!TS.parseDate(d)) throw new Error('Invalid week.');
  return d;
}

function checkWeekStart_(ws) {
  var start = settings_().week_start_day;
  if (!TS.parseDate(ws) || TS.weekStart(ws, start) !== ws) throw new Error('Invalid week.');
  return ws;
}

function checkNotLocked_(existing) {
  var locked = settings_().locked_until;
  if (!locked) return;
  existing.forEach(function (x) {
    if (x.record.date <= locked) throw new Error('This week is in a closed pay period (locked until ' + locked + ').');
  });
}

function sheet_(name) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  return ss.getSheetByName(name) || ss.insertSheet(name);
}

/** [{row: sheetRowNumber, record: {header: value}}] for every data row. */
function readTable_(name) {
  var s = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(name);
  if (!s || s.getLastRow() < 2) return [];
  var values = s.getDataRange().getValues();
  var header = values[0].map(String);
  var out = [];
  for (var i = 1; i < values.length; i++) {
    var rec = {};
    for (var c = 0; c < header.length; c++) {
      var v = values[i][c];
      // Never hand a Date object to the browser (google.script.run cannot return them) or compare one as text.
      rec[header[c]] = v instanceof Date ? cellText_(v) : v;
    }
    if (rec.employee !== undefined) rec.employee = TS.normEmail(rec.employee);
    out.push({ row: i + 1, record: rec });
  }
  return out;
}

function weekRows_(email, ws) {
  var key = TS.normEmail(email);
  return readTable_(SHEETS.entries.name).filter(function (x) {
    return x.record.employee === key && x.record.week_start === ws;
  });
}

function setStatus_(rows, status, extra) {
  if (!rows.length) return;
  var s = sheet_(SHEETS.entries.name);
  var header = SHEETS.entries.header;
  var now = new Date().toISOString();
  rows.forEach(function (x) {
    var rec = x.record;
    rec.status = status;
    rec.updated_at = now;
    Object.keys(extra).forEach(function (k) { rec[k] = extra[k]; });
    textFormat_(s, x.row, header, ['hours']);
    s.getRange(x.row, 1, 1, header.length).setValues([header.map(function (h) {
      return h === 'note' || h === 'reason' ? safeText_(rec[h]) : (rec[h] === undefined ? '' : rec[h]);
    })]);
  });
}

function deleteRows_(name, rowNumbers) {
  var s = sheet_(name);
  rowNumbers.slice().sort(function (a, b) { return b - a; }).forEach(function (r) { s.deleteRow(r); });
}

/**
 * Keep dates and audit values as plain text: Sheets would otherwise turn "2026-12-08" and ISO timestamps into
 * Date cells (shifting days when the spreadsheet and script time zones differ, and breaking the audit hashes).
 */
function plainText_() {
  var entries = sheet_(SHEETS.entries.name);
  var h = SHEETS.entries.header;
  [h.indexOf('week_start'), h.indexOf('date'), h.indexOf('updated_at'), h.indexOf('decided_at')].forEach(function (i) {
    entries.getRange(1, i + 1, entries.getMaxRows(), 1).setNumberFormat('@');
  });
  var audit = sheet_(SHEETS.audit.name);
  audit.getRange(1, 1, audit.getMaxRows(), SHEETS.audit.header.length).setNumberFormat('@');
  var settings = sheet_(SHEETS.settings.name);
  settings.getRange(1, 2, settings.getMaxRows(), 1).setNumberFormat('@');
}

function audit_(actor, action, subject, details) {
  var s = sheet_(SHEETS.audit.name);
  if (s.getLastRow() === 0) {
    s.appendRow(SHEETS.audit.header);
    s.getRange(1, 1, s.getMaxRows(), SHEETS.audit.header.length).setNumberFormat('@');
  }
  var last = s.getLastRow();
  var prev = last >= 2 ? String(s.getRange(last, SHEETS.audit.header.length).getValue()) : '';
  // Every field is controlled here (ISO time, an email, a fixed action word, "email week", a JSON object), so none
  // starts with a formula character and the hash covers exactly what is stored.
  var fields = [new Date().toISOString(), actor, action, subject, JSON.stringify(details || {})];
  var hash = TS.auditHash(prev, fields, sha256Hex_);
  appendText_(s, fields.concat([hash]), []);
  // Head of the chain kept outside the sheet, so rows deleted from the end are detected too.
  PropertiesService.getScriptProperties().setProperties({ audit_count: String(s.getLastRow() - 1), audit_head: hash });
}

/** Append a row whose columns (except `numeric`) are plain text, so Sheets never turns "12/8" or "7:30" into dates. */
function appendText_(sheet, values, numeric) {
  var row = sheet.getLastRow() + 1;
  if (row > sheet.getMaxRows()) sheet.insertRowsAfter(sheet.getMaxRows(), 100);
  var header = sheet.getLastRow() >= 1 ? sheet.getRange(1, 1, 1, values.length).getValues()[0].map(String) : [];
  textFormat_(sheet, row, header, numeric);
  sheet.getRange(row, 1, 1, values.length).setValues([values]);
}

function textFormat_(sheet, row, header, numeric) {
  for (var c = 0; c < header.length; c++) {
    if (numeric.indexOf(header[c]) < 0) sheet.getRange(row, c + 1).setNumberFormat('@');
  }
}

function sha256Hex_(text) {
  var bytes = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text, Utilities.Charset.UTF_8);
  return bytes.map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join('');
}

function notify_(to, subject, body) {
  try {
    MailApp.sendEmail({ to: to, subject: subject, body: body, noReply: true });
  } catch (e) {
    console.warn('Timesheet email not sent: ' + e);  // never fail a save because mail quota ran out
  }
}

function appUrl_() {
  try { return ScriptApp.getService().getUrl() || ''; } catch (e) { return ''; }
}

function withLock_(fn) {
  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    var result = fn();
    SpreadsheetApp.flush();  // commit buffered writes before the next caller reads them
    return result;
  } finally {
    lock.releaseLock();
  }
}
