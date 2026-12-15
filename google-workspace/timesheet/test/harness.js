'use strict';
/**
 * A fake of the Google Apps Script services used by Code.js, faithful to the Sheets behaviours that matter here:
 * - text that looks like a date ("2026-12-08", ISO timestamps) becomes a Date cell unless the column is plain text;
 * - a leading apostrophe forces text and is not stored;
 * - an unescaped value starting with "=" would become a formula: the fake throws so tests catch unsafe writes.
 * Code.js and Logic.js run unmodified inside a vm context with these globals.
 */
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');

const SRC = path.join(__dirname, '..', 'src');
// Text Sheets auto-converts to a date or time when the cell is not plain text (a representative subset).
const DATE_LIKE = /^(\d{4}-\d{2}-\d{2}(T[\d:.]+Z)?|\d{1,2}\/\d{1,2}(\/\d{2,4})?|\d{1,2}:\d{2}|(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2})$/i;

class FakeRange {
  constructor(sheet, row, col, rows, cols) { Object.assign(this, { sheet, row, col, rows, cols }); }
  setValues(values) {
    values.forEach((r, i) => r.forEach((v, j) => this.sheet._set(this.row + i, this.col + j, v)));
    return this;
  }
  getValues() {
    const out = [];
    for (let i = 0; i < this.rows; i++) {
      const r = [];
      for (let j = 0; j < this.cols; j++) r.push(this.sheet._get(this.row + i, this.col + j));
      out.push(r);
    }
    return out;
  }
  getValue() { return this.sheet._get(this.row, this.col); }
  setNumberFormat(fmt) {  // per cell: rows appended later do NOT inherit it (pessimistic, like a fixed range)
    for (let i = 0; i < this.rows; i++) {
      for (let j = 0; j < this.cols; j++) this.sheet.formats[`${this.row + i},${this.col + j}`] = fmt;
    }
    return this;
  }
}

class FakeSheet {
  constructor(name, DateCtor = Date) {
    Object.assign(this, { name, DateCtor, rows: [], formats: {}, protection: null, frozen: 0 });
  }
  getName() { return this.name; }
  getLastRow() { return this.rows.length; }
  getMaxRows() { return Math.max(this.maxRows || 1000, this.rows.length); }
  insertRowsAfter(after, n) { this.maxRows = this.getMaxRows() + n; }
  _coerce(r, c, v) {
    if (typeof v !== 'string') return v;
    if (v.startsWith("'")) return v.slice(1);
    if (v.startsWith('=')) throw new Error(`unsafe write: "${v}" in ${this.name} would become a formula`);
    if (this.formats[`${r},${c}`] !== '@' && DATE_LIKE.test(v.trim())) {
      const iso = /^\d{4}-\d{2}-\d{2}/.test(v) ? (v.length === 10 ? v + 'T00:00:00Z' : v) : '2026-01-01T00:00:00Z';
      return new this.DateCtor(iso);
    }
    return v;
  }
  _set(r, c, v) {
    while (this.rows.length < r) this.rows.push([]);
    this.rows[r - 1][c - 1] = this._coerce(r, c, v);
  }
  _get(r, c) {
    const row = this.rows[r - 1] || [];
    return row[c - 1] === undefined ? '' : row[c - 1];
  }
  appendRow(values) { const r = this.rows.length + 1; values.forEach((v, i) => this._set(r, i + 1, v)); return this; }
  deleteRow(r) { this.rows.splice(r - 1, 1); }
  clear() { this.rows = []; return this; }
  setFrozenRows(n) { this.frozen = n; }
  getRange(row, col, rows = 1, cols = 1) { return new FakeRange(this, row, col, rows, cols); }
  getDataRange() {
    const cols = Math.max(0, ...this.rows.map((r) => r.length));
    return new FakeRange(this, 1, 1, this.rows.length, cols);
  }
  protect() {
    const p = this.protection = {
      editors: ['owner@acme.test', 'someone@acme.test'], domainEdit: true, description: '',
      setDescription(d) { this.description = d; return this; },
      getEditors() { return this.editors.map((e) => ({ getEmail: () => e })); },
      addEditor(e) { if (!this.editors.includes(e)) this.editors.push(e); return this; },
      removeEditors(list) {
        const drop = list.map((u) => (typeof u === 'string' ? u : u.getEmail()));
        this.editors = this.editors.filter((e) => !drop.includes(e));
        return this;
      },
      canDomainEdit() { return this.domainEdit; },
      setDomainEdit(v) { this.domainEdit = v; return this; },
    };
    return p;
  }
}

function makeEnv({ user = 'owner@acme.test', effective, today = '2026-12-16', menu = false } = {}) {
  const sheets = new Map();
  const mail = [];
  const files = [];
  const session = { active: user, effective: effective || user };
  const props = {};
  const ss = {
    getSpreadsheetTimeZone: () => 'Etc/UTC',
    getSheetByName: (n) => sheets.get(n) || null,
    insertSheet: (n) => { const s = new FakeSheet(n, ctx.Date); sheets.set(n, s); return s; },
  };
  let uuid = 0;
  const RealDate = Date;
  const fixedNow = new RealDate(today + 'T12:00:00Z').getTime();
  class FixedDate extends RealDate {
    constructor(...a) { super(...(a.length ? a : [fixedNow])); }
    static now() { return fixedNow; }
  }
  const ctx = {
    console: { log() {}, warn() {}, error() {} },
    Date: FixedDate,
    JSON, Math, Object, Array, String, Number, RegExp, Error, isNaN, isFinite, parseInt, parseFloat,
    SpreadsheetApp: {
      getActiveSpreadsheet: () => ss,
      flush: () => {},
      getUi: () => {
        if (!menu) throw new Error('no UI');
        return { createMenu: () => ({ addItem() { return this; }, addToUi() {} }), alert() {} };
      },
    },
    Session: {
      getActiveUser: () => ({ getEmail: () => session.active }),
      getEffectiveUser: () => ({ getEmail: () => session.effective }),
      getScriptTimeZone: () => 'Etc/UTC',
    },
    LockService: { getScriptLock: () => ({ waitLock() {}, releaseLock() {} }) },
    PropertiesService: { getScriptProperties: () => ({
      getProperty: (k) => (k in props ? props[k] : null),
      setProperties: (o) => Object.assign(props, o),
    }) },
    Utilities: {
      getUuid: () => 'uuid-' + (++uuid),
      formatDate: (d) => new RealDate(d.getTime()).toISOString().slice(0, 10),
      DigestAlgorithm: { SHA_256: 'sha256' },
      Charset: { UTF_8: 'utf8' },
      computeDigest: (alg, text) => Array.from(crypto.createHash(alg).update(text, 'utf8').digest())
        .map((b) => (b > 127 ? b - 256 : b)),  // Apps Script returns signed bytes
    },
    MailApp: { sendEmail: (m) => mail.push(m) },
    DriveApp: { createFile: (name, content, mime) => { files.push({ name, content, mime }); return { getUrl: () => 'https://drive.test/' + name }; } },
    ScriptApp: { getService: () => ({ getUrl: () => 'https://script.test/exec' }) },
    HtmlService: {
      createHtmlOutputFromFile: (f) => ({ file: f, setTitle() { return this; }, addMetaTag() { return this; } }),
    },
  };
  vm.createContext(ctx);
  for (const f of ['Logic.js', 'Code.js']) {
    vm.runInContext(fs.readFileSync(path.join(SRC, f), 'utf8'), ctx, { filename: f });
  }
  // google.script.run passes arguments and results as JSON; tests call through the same boundary.
  const json = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));
  const app = new Proxy({}, { get: (_, name) => (...args) => json(ctx[name](...args.map(json))) });
  return {
    ctx, app, sheets, mail, files, props,
    /** Simulate someone running code directly (spreadsheet menu): active and effective user are the same. */
    as(email) { session.active = email; session.effective = email; return this; },
    /** Simulate the deployed web app: code runs as the deployer, the caller is `email`. */
    viaWebApp(email, deployer = 'owner@acme.test') { session.active = email; session.effective = deployer; return this; },
    sheet(name) { return sheets.get(name); },
    table(name) {
      const s = sheets.get(name);
      if (!s) return [];
      const [h, ...rows] = s.rows;
      return rows.map((r) => Object.fromEntries(h.map((k, i) => [k, r[i] === undefined ? '' : r[i]])));
    },
  };
}

/** A configured organization: admin (owner), two managers, employees, payroll, one inactive person. */
function orgEnv(opts = {}) {
  const env = makeEnv({ user: 'owner@acme.test', ...opts });
  env.ctx.setup();
  const emp = env.sheet('Employees');
  [
    ['mia@acme.test', 'Mia Manager', 'owner@acme.test', 'manager', true, 'E2', 'ENG'],
    ['eve@acme.test', 'Eve Employee', 'mia@acme.test', 'employee', true, 'E3', 'ENG'],
    ['sam@acme.test', 'Sam Second', 'mia@acme.test', 'employee', 'TRUE', 'E4', 'OPS'],
    ['pat@acme.test', 'Pat Payroll', 'owner@acme.test', 'payroll', true, 'E5', 'FIN'],
    ['old@acme.test', 'Old Leaver', 'mia@acme.test', 'employee', false, 'E6', 'ENG'],
  ].forEach((r) => emp.appendRow(r));
  env.sheet('Projects').appendRow(['CLOSED', 'Old project', false, false]);
  return env;
}

module.exports = { makeEnv, orgEnv, FakeSheet };
