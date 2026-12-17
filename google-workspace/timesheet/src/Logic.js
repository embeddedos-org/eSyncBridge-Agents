/**
 * eSyncBridge Timesheet: pure rules (no Google services), shared by Code.js and the Node tests.
 *
 * Statuses: draft -> submitted -> approved | rejected; rejected -> draft/submitted again; an admin can reopen a
 * submitted or approved week back to draft. Dates are calendar dates as "YYYY-MM-DD" strings.
 */
var TS = (function () {
  'use strict';

  var ROLES = ['employee', 'manager', 'payroll', 'admin'];
  var MAX_ROWS_PER_WEEK = 100;
  var MAX_NOTE = 500;

  function pad(n) {
    return (n < 10 ? '0' : '') + n;
  }

  function isoDate(d) {
    return d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate());
  }

  /** Date for a valid "YYYY-MM-DD" (rejects 2026-02-30 and anything else), or null. */
  function parseDate(s) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(s))) return null;
    var d = new Date(String(s) + 'T00:00:00Z');
    return isNaN(d.getTime()) || isoDate(d) !== String(s) ? null : d;
  }

  function addDays(dateStr, n) {
    var d = parseDate(dateStr);
    if (!d) throw new Error('Invalid date: ' + dateStr);
    d.setUTCDate(d.getUTCDate() + n);
    return isoDate(d);
  }

  /** First day of the week containing dateStr; startDay 0 = Sunday ... 6 = Saturday (default Monday). */
  function weekStart(dateStr, startDay) {
    var d = parseDate(dateStr);
    if (!d) throw new Error('Invalid date: ' + dateStr);
    var start = startDay === undefined ? 1 : Number(startDay);
    var diff = (d.getUTCDay() - start + 7) % 7;
    return addDays(dateStr, -diff);
  }

  function weekDates(ws) {
    var out = [];
    for (var i = 0; i < 7; i++) out.push(addDays(ws, i));
    return out;
  }

  /** Hours from 7.5, "7.5", "7:30" or "7,5"; NaN when not a non-negative number. */
  function parseHours(v) {
    if (typeof v === 'number') return isFinite(v) && v >= 0 ? v : NaN;
    var s = String(v === undefined || v === null ? '' : v).trim().replace(',', '.');
    var m = /^(\d{1,2}):(\d{2})$/.exec(s);
    if (m) return Number(m[2]) > 59 ? NaN : Number(m[1]) + Number(m[2]) / 60;
    return /^\d{1,3}(\.\d{1,2})?$/.test(s) ? parseFloat(s) : NaN;
  }

  function round2(x) {
    return Math.round(x * 100) / 100;
  }

  function normEmail(e) {
    return String(e || '').trim().toLowerCase();
  }

  /**
   * Validate one employee's week. ctx: {weekStart, projects: {CODE: {active: bool}}, maxHoursPerDay, today,
   * lockedUntil (date or ''), allowFuture (bool)}. Returns {errors: [...], rows: [...normalized]}.
   */
  function validateWeek(rows, ctx) {
    var errors = [];
    var out = [];
    var perDay = {};
    var days = weekDates(ctx.weekStart);
    if (!Array.isArray(rows)) return { errors: ['No rows were sent.'], rows: [] };
    if (rows.length > MAX_ROWS_PER_WEEK) errors.push('A week can have at most ' + MAX_ROWS_PER_WEEK + ' rows.');
    rows.slice(0, MAX_ROWS_PER_WEEK).forEach(function (r, i) {
      var n = 'Row ' + (i + 1) + ': ';
      var date = String((r && r.date) || '');
      var project = String((r && r.project) || '').trim().toUpperCase();
      var hours = parseHours(r && r.hours);
      var note = String((r && r.note) || '').trim();
      if (!date && !project && (r && (r.hours === '' || r.hours === undefined || r.hours === null)) && !note) return;
      if (days.indexOf(date) < 0) errors.push(n + 'date must be in the week starting ' + ctx.weekStart + '.');
      else if (!ctx.allowFuture && date > ctx.today) errors.push(n + date + ' is in the future.');
      else if (ctx.lockedUntil && date <= ctx.lockedUntil) {
        errors.push(n + date + ' is in a closed pay period (locked until ' + ctx.lockedUntil + ').');
      }
      var p = ctx.projects[project];
      if (!project) errors.push(n + 'choose a project.');
      else if (!p) errors.push(n + 'unknown project ' + project + '.');
      else if (!p.active) errors.push(n + 'project ' + project + ' is closed.');
      if (isNaN(hours) || hours <= 0) errors.push(n + 'hours must be a number above 0 (for example 7.5 or 7:30).');
      else if (hours > 24) errors.push(n + 'more than 24 hours in one row.');
      if (note.length > MAX_NOTE) errors.push(n + 'note is longer than ' + MAX_NOTE + ' characters.');
      if (!isNaN(hours) && hours > 0) perDay[date] = (perDay[date] || 0) + hours;
      out.push({ date: date, project: project, hours: isNaN(hours) ? 0 : round2(hours), note: note });
    });
    Object.keys(perDay).sort().forEach(function (d) {
      if (perDay[d] > ctx.maxHoursPerDay) {
        errors.push(d + ': ' + round2(perDay[d]) + ' hours is above the daily limit of ' + ctx.maxHoursPerDay + '.');
      }
    });
    if (!out.length && !errors.length) errors.push('Add at least one row with hours.');
    return { errors: errors, rows: out };
  }

  /** Status after an action, or throws with a user-facing reason. */
  function nextStatus(current, action) {
    var c = current || 'none';
    var table = {
      save: { none: 'draft', draft: 'draft', rejected: 'draft' },
      submit: { draft: 'submitted', rejected: 'submitted' },
      approve: { submitted: 'approved' },
      reject: { submitted: 'rejected' },
      reopen: { submitted: 'draft', approved: 'draft', rejected: 'draft', mixed: 'draft' }
    };
    var next = table[action] && table[action][c];
    if (!next) {
      var why = {
        save: 'This week is ' + c + ' and can no longer be edited. Ask an admin to reopen it.',
        submit: c === 'none' ? 'Save the week before submitting it.' : 'This week is already ' + c + '.',
        approve: 'Only submitted weeks can be approved (this one is ' + c + ').',
        reject: 'Only submitted weeks can be rejected (this one is ' + c + ').',
        reopen: 'Only submitted, approved, returned or inconsistent weeks can be reopened (this one is ' + c + ').'
      };
      throw new Error(why[action] || 'Unknown action ' + action);
    }
    return next;
  }

  /** Whether `actor` (an Employees record) may perform `action` on `owner`'s timesheet. */
  function canAct(actor, owner, action) {
    if (!actor || !actor.active) return false;
    var self = normEmail(actor.email) === normEmail(owner && owner.email);
    switch (action) {
      case 'save':
      case 'submit':
        return self;
      case 'view':
        return self || isApproverOf(actor, owner) || actor.role === 'admin' || actor.role === 'payroll';
      case 'approve':
      case 'reject':
        return !self && isApproverOf(actor, owner); // nobody approves their own time, admins included
      case 'reopen':
        return actor.role === 'admin';
      case 'export':
        return actor.role === 'admin' || actor.role === 'payroll';
      default:
        return false;
    }
  }

  function isApproverOf(actor, owner) {
    if (!owner) return false;
    return normEmail(owner.manager) === normEmail(actor.email) || actor.role === 'admin';
  }

  /** Overall status of a set of rows of one week (they share a status; mixed means data was edited by hand). */
  function weekStatus(rows) {
    if (!rows.length) return 'none';
    var s = rows[0].status;
    for (var i = 1; i < rows.length; i++) if (rows[i].status !== s) return 'mixed';
    return s;
  }

  /**
   * Approved hours per employee and project between from and to (inclusive). Also lists weeks still waiting for
   * approval in the period so payroll is not run on incomplete data unknowingly.
   */
  function payrollSummary(entries, employees, from, to) {
    var byEmail = {};
    employees.forEach(function (e) { byEmail[normEmail(e.email)] = e; });
    var totals = {};
    var pending = {};
    entries.forEach(function (x) {
      if (x.date < from || x.date > to) return;
      var key = normEmail(x.employee);
      if (x.status !== 'approved') {  // draft, submitted, returned (rejected) or anything unexpected
        pending[key + '|' + x.week_start] = { employee: key, week_start: x.week_start, status: x.status };
        return;
      }
      var t = totals[key] || (totals[key] = { hours: 0, projects: {} });
      t.hours += Number(x.hours) || 0;
      t.projects[x.project] = (t.projects[x.project] || 0) + (Number(x.hours) || 0);
    });
    var rows = Object.keys(totals).sort().map(function (key) {
      var e = byEmail[key] || {};
      var projects = Object.keys(totals[key].projects).sort().map(function (p) {
        return p + ' ' + round2(totals[key].projects[p]);
      });
      return {
        employee_id: e.employee_id || '', email: key, name: e.name || '', cost_center: e.cost_center || '',
        hours: round2(totals[key].hours), projects: projects.join('; ')
      };
    });
    var waiting = Object.keys(pending).sort().map(function (k) { return pending[k]; });
    return { from: from, to: to, rows: rows, pending: waiting };
  }

  /** CSV cell that is safe to open in a spreadsheet (no formula execution) and correctly quoted. */
  function csvCell(v) {
    var s = v === undefined || v === null ? '' : String(v);
    if (typeof v !== 'number' && /^[=+\-@\t\r]/.test(s)) s = "'" + s;
    return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }

  function toCsv(header, rows) {
    var lines = [header.map(csvCell).join(',')];
    rows.forEach(function (r) {
      lines.push(header.map(function (h) { return csvCell(r[h]); }).join(','));
    });
    return lines.join('\n') + '\n';
  }

  /** Hash for an audit row chained to the previous row's hash. digestHex(string) -> hex SHA-256. */
  function auditHash(prevHash, fields, digestHex) {
    return digestHex(String(prevHash || '') + '␞' + fields.map(String).join('␟'));
  }

  /**
   * Index of the first audit row whose hash does not match, or -1 when the chain is intact. With `head`
   * ({count, hash} recorded outside the sheet when each row was written), rows deleted from the end are detected
   * too: they return rows.length.
   */
  function verifyAuditChain(rows, digestHex, head) {
    var prev = '';
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      var expect = auditHash(prev, [r.timestamp, r.actor, r.action, r.subject, r.details], digestHex);
      if (expect !== r.hash) return i;
      prev = r.hash;
    }
    if (head && (Number(head.count) !== rows.length || String(head.hash || '') !== prev)) return rows.length;
    return -1;
  }

  return {
    ROLES: ROLES, parseDate: parseDate, isoDate: isoDate, addDays: addDays, weekStart: weekStart,
    weekDates: weekDates, parseHours: parseHours, round2: round2, normEmail: normEmail, validateWeek: validateWeek,
    nextStatus: nextStatus, canAct: canAct, weekStatus: weekStatus, payrollSummary: payrollSummary,
    csvCell: csvCell, toCsv: toCsv, auditHash: auditHash, verifyAuditChain: verifyAuditChain
  };
})();

if (typeof module !== 'undefined') module.exports = TS;
