# eSyncBridge Timesheet for Microsoft 365

A free timesheet for the whole organization, built only from **SharePoint lists** and **Power Automate standard
connectors** (SharePoint, Approvals, Office 365 Outlook). It runs on the Microsoft 365 licences you already have:
there is no premium connector, no extra subscription, no per-user limit and no eSyncBridge server.

> **Status: alpha.**
> - **Tested:** the provisioning script, by 28 tests that run against a fake SharePoint site (`tests/Deploy.Tests.ps1`).
> - **Not tested:** the script against a real tenant, and the approval flow below, which has not been built or run by us.
>
> Pilot it on a test site with a few people before you roll it out.

## How it works

| List | Who can do what |
|---|---|
| **Time Entries** | Employees add and edit **only their own** rows (SharePoint item-level security). The flow account can update everyone's rows. Admins see everything. |
| **Approved Hours** | Written **only by the approval flow**. Payroll reads it and admins manage it. Employees cannot open it. |
| **Timesheet Employees** | Admins maintain it: email, manager email, role, active flag, employee ID and cost center. Payroll and the flow can read it. |
| **Timesheet Projects** | Admins maintain the project codes. Everyone can read them. |
| **Timesheet Settings** | `LockedUntil`, `WeekStartDay` and `MaxHoursPerDay`. Admins edit it. |
| **Timesheet Audit** | Written by the flow. Admins and payroll can only read it. |

**Built-in protections:**
- **Payroll can't be altered by employees.** Payroll reads only **Approved Hours**, and only the flow writes there, so changing a status in Time Entries by hand can never change payroll.
- **Nobody approves their own time.** The flow sends the approval to the employee's manager. If there is no manager, or the employee is listed as their own manager, it goes to the admins, excluding the employee.
- **Closed periods are refused.** The flow returns a week that has any date on or before `LockedUntil`.
- **Version history is on for every list** (500 versions), so every change to every row is kept with who made it and when.
- **Every list has its own permissions.** Nothing is inherited from the site, and the permissions are exactly those in `schema.json`.

## Prerequisites

1. **A SharePoint Online site** for the timesheet, for example `https://contoso.sharepoint.com/sites/timesheet`. Run the script as a **site collection admin**, because it removes inherited permissions from the lists.
2. **PowerShell 7.2+ and PnP.PowerShell:**
   ```powershell
   Install-Module PnP.PowerShell -Scope CurrentUser
   ```
3. **An Entra ID app registration** for PnP interactive sign-in. PnP no longer ships a shared app. This is a one-time step by an Entra admin:
   ```powershell
   Register-PnPEntraIDAppForInteractiveLogin -ApplicationName "PnP Timesheet setup" -Tenant contoso.onmicrosoft.com
   ```
   It prints a Client ID, which you pass to the script below.
4. **A flow account:** a licensed user, ideally a dedicated mailbox such as `timesheet-flow@contoso.com`, that owns the Power Automate connections.

## Set up

1. **Create the lists, columns, views, groups and permissions:**
   ```powershell
   ./Deploy-Timesheet.ps1 -SiteUrl https://contoso.sharepoint.com/sites/timesheet `
                          -ClientId <client-id> -FlowAccount timesheet-flow@contoso.com
   ```
   You can run it again at any time to repair the site. It adds what is missing and never deletes data. It does not remove permissions that someone added by hand, so review list permissions after big changes.
2. **Put people in the right groups:**
   - **Everyone who logs time:** the site's **Members** group. A Microsoft 365 group or "Everyone except external users" both work.
   - **Admins:** **Timesheet Admins**. Add yourself.
   - **Payroll:** **Timesheet Payroll**.
3. **Fill Timesheet Employees** with one row per person: `Title` (display name), `Email`, `Manager email`, `Role` (Employee, Manager, Payroll or Admin) and `Active`. To add many people at once, paste them into the list's grid view from an Excel export of your users.
4. **Add project codes** to Timesheet Projects. `GENERAL` and `LEAVE` are created for you.
5. **Build the approval flow** below.

## The approval flow: "Submit my timesheet week"

Build it in Power Automate **signed in as the flow account**. Every action below uses a standard connector. Each `Get items` step needs **Top count** 500 and **Pagination on**.

1. **Trigger.** Use SharePoint **For a selected item**, with site = the timesheet site and list = **Time Entries**. People select any row of the week, then choose **Automate → Submit my timesheet week**.
2. **Who is submitting.** Initialize a variable `submitter`:
   ```
   toLower(triggerOutputs()?['headers']?['x-ms-user-email'])
   ```
3. **Get the selected row** (SharePoint **Get item**, with Id = the trigger's `ID`). Initialize these variables:
   - `weekStart`:
     ```
     formatDateTime(outputs('Get_item')?['body/WeekStart'], 'yyyy-MM-dd')
     ```
   - `weekEnd`:
     ```
     formatDateTime(addDays(variables('weekStart'), 7), 'yyyy-MM-dd')
     ```
   - **Security check.** If `toLower(outputs('Get_item')?['body/Author/Email'])` is not `submitter`, **Terminate** with *Failed*: "You can only submit your own week".
4. **The week's rows** (SharePoint **Get items** on Time Entries). The calculated `WeekStart` column cannot be filtered, so filter on the date:
   ```
   WorkDate ge '@{variables('weekStart')}' and WorkDate lt '@{variables('weekEnd')}' and Author/EMail eq '@{variables('submitter')}' and (EntryStatus eq 'Draft' or EntryStatus eq 'Returned')
   ```
   If the result is empty, Terminate: "Nothing to submit".
5. **The employee** (Get items on Timesheet Employees). Filter:
   ```
   EmployeeEmail eq '@{variables('submitter')}' and IsActive eq 1
   ```
   If the result is empty, Terminate: "You are not set up in the timesheet".
6. **Checks.** If any check fails, update the rows to `Returned` with the reason, email the submitter, write an Audit row and Terminate.
   - **Lock:** Get items on Timesheet Settings with `Title eq 'LockedUntil'`. If its `SettingValue` is not empty and `weekStart` is less than or equal to it, return the week with "closed pay period".
   - **Projects:** for each row, check that `ProjectCode` exists and is active in Timesheet Projects (Get items with `ProjectCode eq '...' and IsActive eq 1`). This also keeps payroll exports free of arbitrary text.
7. **Approver.**
   - If `ManagerEmail` is not empty and is not `submitter`, the approver is the manager.
   - Otherwise, Get items on Timesheet Employees with `TimesheetRole eq 'Admin' and IsActive eq 1`. **Filter array** to remove `submitter`, then join the remaining emails with `;`.
   - If there is nobody left, Terminate: "No approver available".
8. **Mark the week submitted.** Apply to each row: **Update item** with `EntryStatus` = `Submitted`.
9. **Approvals → Start and wait for an approval.**
   - Type: *Approve/Reject – First to respond*.
   - Assigned to: the approver.
   - Title: "Timesheet: <name>, week of <weekStart>".
   - Details: a Markdown table of date, project and hours. Use **Create HTML table** or Select + join.
10. **Condition on the outcome.**
    - **Approve:**
      1. **Self-approval guard.** If `toLower(first(outputs('Start_and_wait_for_an_approval')?['body/responses'])?['responder/email'])` equals `submitter`, return the week instead. Approvals can be forwarded.
      2. For each row: **Update item** with `EntryStatus` = `Approved`.
      3. Then **Create item** in **Approved Hours**: `EmployeeEmail` = submitter, `WorkDate`, `ProjectCode`, `Hours`, `WeekStart`, `Approver` = the responder's email, `ApprovedAt` = `utcNow()`, `SourceEntryId` = the row ID.
      4. Create an Audit item with Title `approve` and Subject `<submitter> <weekStart>`.
      5. Email the submitter.
    - **Reject:**
      1. For each row: **Update item** with `EntryStatus` = `Returned`, and `ReturnReason` = the responder's comments.
      2. Write an Audit item with Title `return`.
      3. Email the submitter with the reason.
11. **Share the flow.** Save it, then on its page use **Run only users → Edit**:
    - **Who can run it:** the site's Members group.
    - **Connections:** for SharePoint and Approvals, choose **Use this connection (flow account)** rather than "Provided by run-only user". This is what lets the flow update rows and write Approved Hours that employees cannot write themselves.

## Payroll

1. Open **Approved Hours**, view **Payroll by employee** (grouped by employee, with total hours).
2. Filter **Date** to the pay period.
3. Use **Export → Export to CSV**.

Rows are added only by the flow, after approval, so the export contains approved time only. Weeks still waiting are visible in **Time Entries → Submitted**, which admins can see.

## Cost and limits

Everything here uses standard connectors, which most Microsoft 365 business and enterprise plans include. Check
your own tenant's Power Automate licensing to be sure. Microsoft's service limits still apply:
- Power Automate request limits per licence;
- SharePoint list views showing up to 5,000 items. The date and email columns are indexed so filtered views stay fast. Archive old years if a list grows very large.

## Developing

These tests need PowerShell 7 only; no PnP module or tenant is involved:

```bash
pwsh -NoProfile -File tests/Deploy.Tests.ps1
```

They replace the PnP cmdlets with fakes of an in-memory site, then check:
- the column XML (dates, number limits, choices, uniqueness);
- item-level security and the exact permissions per list;
- that site permissions are never copied;
- seed rows, idempotency (a second run creates nothing), and repair of a deleted column.

CI runs these tests on every push.
