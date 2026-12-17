<#
  Tests for Deploy-Timesheet.ps1 without a tenant: the PnP cmdlets are replaced by fakes that keep an in-memory
  site and record every call. Each fake declares only parameters that the real cmdlet has (checked against the
  PnP.PowerShell documentation), so a misspelled or non-existent parameter fails these tests. Run: pwsh -NoProfile -File microsoft-365/timesheet/tests/Deploy.Tests.ps1
  Exit code 0 = all passed.
#>
Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'Deploy-Timesheet.ps1')

$script:Failures = 0
$script:Passed = 0
function Assert([bool]$Condition, [string]$Message) {
  if ($Condition) { $script:Passed++ } else { $script:Failures++; Write-Host "FAIL: $Message" -ForegroundColor Red }
}
function Assert-Throws([scriptblock]$Block, [string]$Pattern, [string]$Message) {
  try { & $Block; Assert $false "$Message (no error)" } catch { Assert ($_.Exception.Message -match $Pattern) "$Message (got: $($_.Exception.Message))" }
}

# ---- fake PnP site ---------------------------------------------------------------------------------------------
function Reset-Site {
  $script:Site = @{ Lists = @{}; Groups = @{ 'Timesheet Site Members' = $true }; Calls = [System.Collections.Generic.List[string]]::new() }
}
function Log($text) { $script:Site.Calls.Add($text) }

function Get-PnPGroup { [CmdletBinding()] param([string]$Identity, [switch]$AssociatedMemberGroup)
  if ($AssociatedMemberGroup) { return [pscustomobject]@{ Title = 'Timesheet Site Members' } }
  if ($script:Site.Groups.ContainsKey($Identity)) { return [pscustomobject]@{ Title = $Identity } }
  throw "Group cannot be found."  # real PnP throws for a missing group
}
function New-PnPGroup { [CmdletBinding()] param([string]$Title, [string]$Description) Log "New-PnPGroup $Title"; $script:Site.Groups[$Title] = $true; [pscustomobject]@{ Title = $Title } }
function Get-PnPList { [CmdletBinding()] param([string]$Identity)
  if ($script:Site.Lists.ContainsKey($Identity)) { return $script:Site.Lists[$Identity] }
  throw "List '$Identity' does not exist."
}
function New-PnPList { [CmdletBinding()] param([string]$Title, [string]$Url, [string]$Template, [switch]$OnQuickLaunch)
  Log "New-PnPList $Url"
  $script:Site.Lists[$Url] = [pscustomobject]@{ Title = $Title; Url = $Url; Fields = @{}; Views = @{}; Items = [System.Collections.Generic.List[object]]::new();
    Versioning = $false; ReadSecurity = 1; WriteSecurity = 1; Unique = $false; Roles = @{} }
  return $script:Site.Lists[$Url]
}
function Set-PnPList { [CmdletBinding()] param([string]$Identity, [string]$Description, $EnableVersioning, [int]$MajorVersions, [int]$ReadSecurity, [int]$WriteSecurity,
                             [switch]$BreakRoleInheritance, [switch]$CopyRoleAssignments)
  $l = $script:Site.Lists[$Identity]
  if ($PSBoundParameters.ContainsKey('EnableVersioning')) { $l.Versioning = [bool]$EnableVersioning }
  if ($PSBoundParameters.ContainsKey('ReadSecurity')) { $l.ReadSecurity = $ReadSecurity; $l.WriteSecurity = $WriteSecurity }
  if ($BreakRoleInheritance) {
    Log "Break $Identity copy=$([bool]$CopyRoleAssignments)"
    if (-not $l.Unique) { $l.Roles = @{} }   # first break without copying starts from no access
    $l.Unique = $true
  }
}
function Get-PnPField { [CmdletBinding()] param([string]$List, [string]$Identity)
  if ($script:Site.Lists[$List].Fields.ContainsKey($Identity)) { return $script:Site.Lists[$List].Fields[$Identity] }
  throw "Field '$Identity' does not exist."
}
function Add-PnPFieldFromXml { [CmdletBinding()] param([string]$List, [string]$FieldXml)
  $x = [xml]$FieldXml
  $name = $x.Field.Name
  Log "Add-Field $List $name"
  $script:Site.Lists[$List].Fields[$name] = $x.Field
}
function Get-PnPView { [CmdletBinding()] param([string]$List, [string]$Identity)
  if ($script:Site.Lists[$List].Views.ContainsKey($Identity)) { return $script:Site.Lists[$List].Views[$Identity] }
  throw "View '$Identity' does not exist."
}
function Add-PnPView { [CmdletBinding()] param([string]$List, [string]$Title, [string[]]$Fields, [string]$Query, [int]$RowLimit, [string]$Aggregations, [switch]$SetAsDefault)
  Log "Add-View $List $Title"
  $script:Site.Lists[$List].Views[$Title] = [pscustomobject]@{ Fields = $Fields; Query = $Query; Aggregations = $Aggregations; Default = [bool]$SetAsDefault }
}
function Set-PnPListPermission { [CmdletBinding()] param([string]$Identity, [string]$Group, [string]$User, [string]$AddRole)
  $who = if ($Group) { "group:$Group" } else { "user:$User" }
  $script:Site.Lists[$Identity].Roles[$who] = $AddRole
}
function Add-PnPListItem { [CmdletBinding()] param([string]$List, [hashtable]$Values)
  Log "Add-Item $List"
  $script:Site.Lists[$List].Items.Add($Values)
}

# ---- tests -----------------------------------------------------------------------------------------------------
$schemaPath = Join-Path $root 'schema.json'
$schema = Read-TimesheetSchema -Path $schemaPath

# Field XML generation
$hours = ConvertTo-FieldXml ([pscustomobject]@{ name = 'Hours'; display = 'Hours'; type = 'Number'; required = $true; min = 0.25; max = 24; decimals = 2 })
$hx = ([xml]$hours).Field
Assert ($hx.Type -eq 'Number' -and $hx.Min -eq '0.25' -and $hx.Max -eq '24' -and $hx.Decimals -eq '2' -and $hx.Required -eq 'TRUE') 'Number field XML'
$date = ([xml](ConvertTo-FieldXml ([pscustomobject]@{ name = 'WorkDate'; display = 'Date'; type = 'DateOnly'; indexed = $true }))).Field
Assert ($date.Type -eq 'DateTime' -and $date.Format -eq 'DateOnly' -and $date.Indexed -eq 'TRUE') 'DateOnly field XML'
$choice = ([xml](ConvertTo-FieldXml ([pscustomobject]@{ name = 'S'; display = 'Status <&>'; type = 'Choice'; choices = @('A', 'B & C'); default = 'A' }))).Field
Assert ($choice.DisplayName -eq 'Status <&>' -and @($choice.CHOICES.CHOICE).Count -eq 2 -and $choice.CHOICES.CHOICE[1] -eq 'B & C' -and $choice.Default -eq 'A') 'Choice XML escapes text'
$calc = ([xml](ConvertTo-FieldXml ([pscustomobject]@{ name = 'WeekStart'; display = 'W'; type = 'Calculated'; resultType = 'DateTime'; formula = '=[WorkDate]-WEEKDAY([WorkDate],3)'; fieldRefs = @('WorkDate') }))).Field
Assert ($calc.Formula -eq '=[WorkDate]-WEEKDAY([WorkDate],3)' -and $calc.FieldRefs.FieldRef.Name -eq 'WorkDate' -and $calc.Format -eq 'DateOnly') 'Calculated field XML'
$uniq = ([xml](ConvertTo-FieldXml ([pscustomobject]@{ name = 'Code'; display = 'Code'; type = 'Text'; unique = $true }))).Field
Assert ($uniq.EnforceUniqueValues -eq 'TRUE' -and $uniq.Indexed -eq 'TRUE') 'Unique values require an index'
Assert-Throws { ConvertTo-FieldXml ([pscustomobject]@{ name = 'Bad Name'; display = 'x'; type = 'Text' }) } 'Invalid internal field name' 'Rejects internal names with spaces'
Assert-Throws { ConvertTo-FieldXml ([pscustomobject]@{ name = 'X'; display = 'x'; type = 'Lookup' }) } 'Unsupported field type' 'Rejects unsupported types'
Assert-Throws { ConvertTo-FieldXml ([pscustomobject]@{ name = 'X'; display = 'x'; type = 'Choice'; choices = @() }) } 'needs choices' 'Choice without choices'

# Schema validation
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) "esb-schema-$([guid]::NewGuid()).json"
$bad = Get-Content -Raw $schemaPath | ConvertFrom-Json
$bad.lists[0].permissions | Add-Member -NotePropertyName 'everyone' -NotePropertyValue 'Read'
$bad | ConvertTo-Json -Depth 20 | Set-Content $tmp
Assert-Throws { Read-TimesheetSchema -Path $tmp } 'unknown principal' 'Schema rejects unknown principals'
$bad = Get-Content -Raw $schemaPath | ConvertFrom-Json
$bad.lists[0].permissions.admins = 'Owner'
$bad | ConvertTo-Json -Depth 20 | Set-Content $tmp
Assert-Throws { Read-TimesheetSchema -Path $tmp } 'unknown role' 'Schema rejects unknown roles'
Remove-Item $tmp
Assert-Throws { Resolve-Principals -Schema $schema -FlowAccount 'not-an-email' } 'must be an email' 'FlowAccount must be an email'

# First deployment on an empty site
Reset-Site
$result = Invoke-TimesheetDeployment -Schema $schema -FlowAccount 'flow@contoso.com'
Assert (@($result).Count -eq 6 -and @($result | Where-Object Created).Count -eq 6) 'Six lists created'
Assert ($script:Site.Groups.ContainsKey('Timesheet Admins') -and $script:Site.Groups.ContainsKey('Timesheet Payroll')) 'Groups created'
$entries = $script:Site.Lists['Lists/TimeEntries']
Assert ($entries.ReadSecurity -eq 2 -and $entries.WriteSecurity -eq 2) 'Time Entries: users see and edit only their own rows'
Assert ($entries.Fields.Keys.Count -eq 7 -and $entries.Fields['Hours'].Max -eq '24') 'Time Entries columns'
Assert ($entries.Roles['group:Timesheet Site Members'] -eq 'Contribute' -and $entries.Roles['user:flow@contoso.com'] -eq 'Edit') 'Time Entries: members contribute, flow can update everyone'
Assert (-not $entries.Roles.ContainsKey('group:Timesheet Payroll')) 'Payroll has no access to raw entries'
$approved = $script:Site.Lists['Lists/ApprovedHours']
Assert (-not $approved.Roles.ContainsKey('group:Timesheet Site Members')) 'Employees cannot see or change Approved Hours'
Assert ($approved.Roles['group:Timesheet Payroll'] -eq 'Read' -and $approved.Roles['user:flow@contoso.com'] -eq 'Contribute') 'Approved Hours: payroll reads, only the flow writes'
Assert ($approved.Views['Payroll by employee'].Aggregations -match "Type='SUM'" -and $approved.Views['Payroll by employee'].Default) 'Payroll view totals hours'
$audit = $script:Site.Lists['Lists/TimesheetAudit']
Assert ($audit.Roles['group:Timesheet Admins'] -eq 'Read' -and $audit.Roles['user:flow@contoso.com'] -eq 'Contribute') 'Audit: admins can only read, the flow writes'
Assert (@($script:Site.Lists.Values | Where-Object { -not $_.Versioning -or -not $_.Unique }).Count -eq 0) 'Every list has version history and unique permissions'
Assert (@($script:Site.Calls | Where-Object { $_ -like 'Break * copy=True' }).Count -eq 0) 'Inherited site permissions are never copied'
Assert ($script:Site.Lists['Lists/TimesheetProjects'].Items.Count -eq 2 -and $script:Site.Lists['Lists/TimesheetSettings'].Items.Count -eq 3) 'Seed rows added'
$employees = $script:Site.Lists['Lists/TimesheetEmployees']
Assert ($employees.Fields['EmployeeEmail'].EnforceUniqueValues -eq 'TRUE') 'Employee email is unique'

# Second run: nothing new is created and no seed rows are duplicated
$before = $script:Site.Calls.Count
$again = Invoke-TimesheetDeployment -Schema $schema -FlowAccount 'flow@contoso.com'
$newCalls = $script:Site.Calls.GetRange($before, $script:Site.Calls.Count - $before) | Where-Object { $_ -notlike 'Break *' }
Assert (@($again | Where-Object Created).Count -eq 0 -and @($newCalls).Count -eq 0) "Re-running only re-applies permissions (new calls: $($newCalls -join '; '))"
Assert ($script:Site.Lists['Lists/TimesheetProjects'].Items.Count -eq 2) 'Seed rows not duplicated'

# Repair: a column deleted by hand comes back
$entries.Fields.Remove('ReturnReason')
[void](Invoke-TimesheetDeployment -Schema $schema -FlowAccount 'flow@contoso.com')
Assert ($entries.Fields.ContainsKey('ReturnReason')) 'Missing column is re-created'

Write-Host "$($script:Passed) passed, $($script:Failures) failed"
if ($script:Failures) { exit 1 }
