<#
.SYNOPSIS
  Create (or repair) the eSyncBridge timesheet lists, columns, views, groups and permissions on a SharePoint site.

.DESCRIPTION
  Free on Microsoft 365: SharePoint lists + Power Automate standard connectors, no premium licence, no server.
  Everything is declared in schema.json. Running the script again only adds what is missing (lists, columns, views,
  seed rows, groups) and re-applies the permissions; it never deletes data.

  Requires PowerShell 7.2+ and the PnP.PowerShell module (Install-Module PnP.PowerShell -Scope CurrentUser), plus
  an Entra ID app registration for PnP interactive sign-in (see README.md, "Prerequisites").

.EXAMPLE
  ./Deploy-Timesheet.ps1 -SiteUrl https://contoso.sharepoint.com/sites/timesheet `
                         -ClientId 00000000-0000-0000-0000-000000000000 -FlowAccount timesheet-flow@contoso.com
#>
[CmdletBinding()]
param(
  [string]$SiteUrl,
  [string]$ClientId,
  [string]$FlowAccount,
  [string]$SchemaPath = (Join-Path $PSScriptRoot 'schema.json')
)

Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'

$script:FieldTypes = @('Text', 'Note', 'Number', 'DateOnly', 'DateTime', 'Choice', 'Boolean', 'Calculated')
$script:Roles = @('Read', 'Contribute', 'Edit', 'Full Control')

function Get-OrNull([scriptblock]$Lookup) {
  <# PnP "get" cmdlets throw (a terminating error) when the object does not exist: treat that as $null. #>
  try { return (& $Lookup) } catch { return $null }
}

function ConvertTo-XmlText([string]$Text) {
  return [System.Security.SecurityElement]::Escape($Text)
}

function ConvertTo-FieldXml {
  <# SharePoint field XML for one schema field. #>
  param([Parameter(Mandatory)] $Field)
  $name = [string]$Field.name
  if ($name -notmatch '^[A-Za-z][A-Za-z0-9]{0,31}$') { throw "Invalid internal field name '$name'" }
  if ($script:FieldTypes -notcontains $Field.type) { throw "Unsupported field type '$($Field.type)' for $name" }
  $attrs = [ordered]@{ Name = $name; StaticName = $name; DisplayName = [string]$Field.display }
  $inner = ''
  $has = { param($k) $Field.PSObject.Properties.Name -contains $k }
  switch ($Field.type) {
    'Text' { $attrs.Type = 'Text'; $attrs.MaxLength = '255' }
    'Note' { $attrs.Type = 'Note'; $attrs.NumLines = '6'; $attrs.RichText = 'FALSE' }
    'Number' {
      $attrs.Type = 'Number'
      if (& $has 'min') { $attrs.Min = [string]$Field.min }
      if (& $has 'max') { $attrs.Max = [string]$Field.max }
      if (& $has 'decimals') { $attrs.Decimals = [string]$Field.decimals }
    }
    'DateOnly' { $attrs.Type = 'DateTime'; $attrs.Format = 'DateOnly' }
    'DateTime' { $attrs.Type = 'DateTime'; $attrs.Format = 'DateTime' }
    'Boolean' { $attrs.Type = 'Boolean' }
    'Choice' {
      $attrs.Type = 'Choice'; $attrs.Format = 'Dropdown'; $attrs.FillInChoice = 'FALSE'
      if (-not (& $has 'choices') -or @($Field.choices).Count -eq 0) { throw "Choice field $name needs choices" }
      $inner += '<CHOICES>' + (($Field.choices | ForEach-Object { '<CHOICE>' + (ConvertTo-XmlText $_) + '</CHOICE>' }) -join '') + '</CHOICES>'
    }
    'Calculated' {
      $attrs.Type = 'Calculated'; $attrs.ResultType = [string]$Field.resultType
      if ($Field.resultType -eq 'DateTime') { $attrs.Format = 'DateOnly' }
      $inner += '<Formula>' + (ConvertTo-XmlText ([string]$Field.formula)) + '</Formula>'
      $inner += '<FieldRefs>' + (($Field.fieldRefs | ForEach-Object { "<FieldRef Name=`"$_`" />" }) -join '') + '</FieldRefs>'
    }
  }
  $attrs.Required = if ((& $has 'required') -and $Field.required) { 'TRUE' } else { 'FALSE' }
  if ((& $has 'indexed') -and $Field.indexed) { $attrs.Indexed = 'TRUE' }
  if ((& $has 'unique') -and $Field.unique) { $attrs.Indexed = 'TRUE'; $attrs.EnforceUniqueValues = 'TRUE' }
  if (& $has 'default') { $inner = '<Default>' + (ConvertTo-XmlText ([string]$Field.default)) + '</Default>' + $inner }
  $attrText = ($attrs.GetEnumerator() | ForEach-Object { "$($_.Key)=`"$(ConvertTo-XmlText ([string]$_.Value))`"" }) -join ' '
  $xml = "<Field $attrText>$inner</Field>"
  [void][xml]$xml  # throws if malformed
  return $xml
}

function Read-TimesheetSchema {
  param([Parameter(Mandatory)][string]$Path)
  $schema = Get-Content -Raw -LiteralPath $Path | ConvertFrom-Json
  if ($schema.schema -ne 'esyncbridge-m365-timesheet' -or $schema.version -ne 1) {
    throw "$Path is not a version 1 eSyncBridge Microsoft 365 timesheet schema"
  }
  foreach ($list in $schema.lists) {
    foreach ($f in $list.fields) { [void](ConvertTo-FieldXml $f) }
    foreach ($p in $list.permissions.PSObject.Properties) {
      if ($script:Roles -notcontains $p.Value) { throw "List '$($list.title)': unknown role '$($p.Value)'" }
      if (@('admins', 'payroll', 'members', 'flow') -notcontains $p.Name) { throw "List '$($list.title)': unknown principal '$($p.Name)'" }
    }
  }
  return $schema
}

function Resolve-Principals {
  <# Map schema principals to SharePoint groups / the flow user, creating the timesheet groups if needed. #>
  param([Parameter(Mandatory)] $Schema, [Parameter(Mandatory)][string]$FlowAccount)
  if ($FlowAccount -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') { throw "FlowAccount must be an email address, got '$FlowAccount'" }
  $out = @{}
  foreach ($key in @('admins', 'payroll')) {
    $def = $Schema.groups.$key
    $group = Get-OrNull { Get-PnPGroup -Identity $def.title }
    if (-not $group) {
      Write-Host "Creating group '$($def.title)'"
      $group = New-PnPGroup -Title $def.title -Description $def.description
    }
    $out[$key] = @{ Kind = 'Group'; Name = $def.title }
  }
  $members = Get-PnPGroup -AssociatedMemberGroup
  $out['members'] = @{ Kind = 'Group'; Name = $members.Title }
  $out['flow'] = @{ Kind = 'User'; Name = $FlowAccount }
  return $out
}

function Install-TimesheetList {
  param([Parameter(Mandatory)] $Def, [Parameter(Mandatory)] [hashtable]$Principals)
  $list = Get-OrNull { Get-PnPList -Identity $Def.url }
  $created = $false
  if (-not $list) {
    Write-Host "Creating list '$($Def.title)'"
    $list = New-PnPList -Title $Def.title -Url $Def.url -Template GenericList -OnQuickLaunch
    $created = $true
  }
  Set-PnPList -Identity $Def.url -Description $Def.description -EnableVersioning $true -MajorVersions 500 | Out-Null

  foreach ($field in $Def.fields) {
    if (-not (Get-OrNull { Get-PnPField -List $Def.url -Identity $field.name })) {
      Write-Host "  + column $($field.name)"
      Add-PnPFieldFromXml -List $Def.url -FieldXml (ConvertTo-FieldXml $field) | Out-Null
    }
  }

  if ($Def.PSObject.Properties.Name -contains 'views') {
    foreach ($view in $Def.views) {
      if (-not (Get-OrNull { Get-PnPView -List $Def.url -Identity $view.title })) {
        Write-Host "  + view $($view.title)"
        $params = @{ List = $Def.url; Title = $view.title; Fields = @($view.fields); Query = $view.query; RowLimit = $view.rowLimit }
        if ($view.PSObject.Properties.Name -contains 'aggregations') { $params.Aggregations = $view.aggregations }
        if ($view.PSObject.Properties.Name -contains 'default' -and $view.default) { $params.SetAsDefault = $true }
        Add-PnPView @params | Out-Null
      }
    }
  }

  if ($Def.PSObject.Properties.Name -contains 'itemLevelSecurity' -and $Def.itemLevelSecurity) {
    # 2 = users read / edit only the items they created (people with Edit or Full Control see everything).
    Set-PnPList -Identity $Def.url -ReadSecurity 2 -WriteSecurity 2 | Out-Null
  }

  # Unique permissions: exactly the principals listed in the schema (nothing inherited from the site).
  Set-PnPList -Identity $Def.url -BreakRoleInheritance -CopyRoleAssignments:$false | Out-Null
  foreach ($p in $Def.permissions.PSObject.Properties) {
    $principal = $Principals[$p.Name]
    if ($principal.Kind -eq 'Group') {
      Set-PnPListPermission -Identity $Def.url -Group $principal.Name -AddRole $p.Value | Out-Null
    } else {
      Set-PnPListPermission -Identity $Def.url -User $principal.Name -AddRole $p.Value | Out-Null
    }
  }

  if ($created -and $Def.PSObject.Properties.Name -contains 'seed') {
    foreach ($row in $Def.seed) {
      $values = @{}
      foreach ($prop in $row.PSObject.Properties) { $values[$prop.Name] = $prop.Value }
      Add-PnPListItem -List $Def.url -Values $values | Out-Null
    }
  }
  return $created
}

function Invoke-TimesheetDeployment {
  param([Parameter(Mandatory)] $Schema, [Parameter(Mandatory)][string]$FlowAccount)
  $principals = Resolve-Principals -Schema $Schema -FlowAccount $FlowAccount
  $summary = foreach ($def in $Schema.lists) {
    [pscustomobject]@{ List = $def.title; Created = (Install-TimesheetList -Def $def -Principals $principals) }
  }
  return $summary
}

if ($MyInvocation.InvocationName -ne '.') {
  if (-not $SiteUrl -or -not $ClientId -or -not $FlowAccount) {
    throw 'Usage: ./Deploy-Timesheet.ps1 -SiteUrl <https://tenant.sharepoint.com/sites/x> -ClientId <entra-app-id> -FlowAccount <user@domain>'
  }
  if ($SiteUrl -notmatch '^https://[^/]+\.sharepoint\.com/') { throw "SiteUrl must be a SharePoint Online site URL, got '$SiteUrl'" }
  $schema = Read-TimesheetSchema -Path $SchemaPath
  Import-Module PnP.PowerShell -ErrorAction Stop
  Connect-PnPOnline -Url $SiteUrl -Interactive -ClientId $ClientId
  Invoke-TimesheetDeployment -Schema $schema -FlowAccount $FlowAccount | Format-Table -AutoSize
  Write-Host "Done. Next: add employees to the site's Members group, fill 'Timesheet Employees', then build the approval flow (README.md)."
}
