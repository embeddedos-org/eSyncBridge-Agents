# eSyncBridge Timesheet for Google Workspace

A free timesheet for the whole organization: weekly time entry, manager approvals, roles, a tamper-evident audit
log and payroll export. It runs inside your own Google Workspace, as an Apps Script web app on a Google Sheet.
There is no extra subscription, no per-user limit, no trial, and no eSyncBridge server. Your data stays in your
Sheet.

> **Status: alpha.** The rules and flows are covered by 26 automated tests that run against a faithful fake of
> the Google services. The app has not been deployed and tested in a real Workspace domain yet. Pilot it with a
> small group before you roll it out.

## What employees, managers and payroll get

| Role | Can |
|---|---|
| `employee` | Enter time per day and project, save drafts, submit the week, fix and resubmit a returned week |
| `manager` | Everything an employee can, plus approve or return (with a reason) the weeks of their direct reports |
| `payroll` | Export approved hours for a date range: an on-screen table plus a CSV downloaded in the browser |
| `admin` | Approve anyone except themselves, reopen submitted or approved weeks, run setup and verify the audit log |

**How it protects your data:**
- **Nobody can approve their own time,** admins included.
- **Employees never get access to the spreadsheet itself.** The web app runs as the admin who deployed it and identifies each person by their Workspace sign-in, so nobody can edit anyone else's rows.
- **Closed pay periods can be locked.** Set `locked_until` in Settings. Weeks with any day on or before that date can no longer be saved, submitted, approved, returned or reopened.
- **The audit log is tamper-evident.** Each row carries a hash of the previous one, and the newest hash and the row count are kept in the script's properties. **Timesheet → Verify audit log** detects rows that were edited, reordered or deleted, including deletions from the end. The sheet is also protected so only the admin who ran setup can edit it.
  - **Limit:** that admin (the script owner) could still rewrite rows and update the stored head, so the log protects against everyone else, not against the owner. For stronger guarantees, periodically export the Audit sheet to a place the owner cannot change.
- **Payroll exports flag unapproved weeks.** Every week in the period that is not approved (draft, submitted or returned) is listed, so payroll is never run on incomplete data without knowing it.
- **CSV and sheet cells are formula-safe.** A note starting with `=` stays text.

## Set up (about 15 minutes, done once by an admin)

1. **Create a Google Sheet** in your Workspace account, for example "Timesheet". Keep it private; employees do not need access to it.
2. **Add the code.** Choose one way:
   - **By hand:** in the sheet, open **Extensions → Apps Script**. Create the files `Logic.gs`, `Code.gs` and `Index.html`, and paste in the contents of `src/Logic.js`, `src/Code.js` and `src/Index.html`. Then, under **Project settings**, tick **Show "appsscript.json"**, and replace that file with `src/appsscript.json`.
   - **With clasp:** copy `.clasp.json.example` to `.clasp.json` and set your script ID, then run `npx @google/clasp push`.
3. **Set your time zone.** In the sheet, open **File → Settings** and set your organization's time zone. It decides what "today" is for future-date checks, and how dates typed into the sheet are read. Set the same zone in `appsscript.json` (`"timeZone"`) to keep logs consistent.
4. **Run setup.** Reload the sheet, then click **Timesheet → Set up / repair sheets** and approve the permissions. You become the first admin.
5. **Fill in the sheets:**
   - **Employees:** one row per person, with these columns:
     - `email`: their Workspace address;
     - `name`;
     - `manager_email`;
     - `role`: `employee`, `manager`, `payroll` or `admin`;
     - `active`: `TRUE` or `FALSE`;
     - optional `employee_id` and `cost_center`, which appear in the payroll export.

     To add many people at once, paste them in from a Workspace user export.
   - **Projects:** `code`, `name`, `active`, `billable`. Two projects are created for you: `GENERAL` and `LEAVE`.
   - **Settings:** organization name, week start day, daily hour limit, `locked_until`, email notifications and future dates.
6. **Deploy the web app.** The admin who ran setup must do this. Click **Deploy → New deployment → Web app**, and choose **Execute as: Me** and **Who has access: Anyone within *your domain***. Share the web app URL with everyone, for example as a link on your intranet or a Google Sites page.

To update the app, paste the new code and use **Deploy → Manage deployments → Edit → New version**. The URL stays the same.

## Permissions it asks for

The script asks for these permissions:
- **Spreadsheets (current spreadsheet only):** reads and writes this timesheet sheet.
- **Your email address:** identifies who is using the web app.
- **Send email as you:** sends submit and return notifications. To turn them off, set `notify_by_email` to `FALSE`.
- **Spreadsheet UI:** adds the Timesheet menu.

## Cost and limits

It is free on any Google Workspace plan that includes Apps Script, Sheets and Gmail. Google's own quotas still
apply and vary by edition; check Google's current Apps Script quotas page for your plan. The ones that matter:
- **Emails sent per day.** Notifications stop when the quota is used up, but saving and submitting still work.
- **Script runtime per execution.** Each action reads the Entries sheet, so the time grows with its size. This has not been measured on a real deployment yet; archive old years if actions become slow.
- **The Sheets cell limit per spreadsheet.** 100 people, each with about 10 rows a week, add about 52,000 rows (roughly 620,000 cells) a year. That is well within the limit. Start a new sheet each year, or archive old rows, if you grow much larger.

## Developing

`npm test` (Node 20 or later, no dependencies) runs the pure rules (`test/logic.test.js`) and the end-to-end flows (`test/flows.test.js`).

The flow tests load the real `Code.js` and `Logic.js` into a sandbox with fakes of SpreadsheetApp, Session, LockService, Utilities, MailApp, PropertiesService, ScriptApp and HtmlService (`test/harness.js`). The fakes reproduce the Sheets behaviours that cause real bugs:
- a leading apostrophe is not stored;
- text such as `12/8`, `7:30` or `Dec 8` turns into a date unless the cell is plain text, and plain-text formatting is tracked per cell, so rows added later don't inherit it;
- a write starting with `=` would become a formula, and the fake fails the test if that happens.

CI runs these tests on every push.
