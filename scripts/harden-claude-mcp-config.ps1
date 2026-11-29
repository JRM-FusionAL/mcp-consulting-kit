[CmdletBinding(DefaultParameterSetName = 'Apply')]
param(
    [switch]$UseTunnelPorts,
    [switch]$AllowClaudeRunning,
    [switch]$BackupOnly,
    [switch]$RemoveCredentialedEntries,
    [switch]$ReplaceExistingMcpEntries,
    [string]$ConfigPath,
    [switch]$TestMode,
    [string]$RestoreBackup,
    [switch]$ListBackups
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$onWindows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
if ($onWindows -and $PSVersionTable.PSEdition -eq 'Desktop') {
    Add-Type -AssemblyName System.Security
}
if (-not $ConfigPath) {
    if (-not $onWindows) { throw 'This script targets Windows. Use -ConfigPath with -TestMode only for synthetic tests.' }
    $ConfigPath = Join-Path $env:APPDATA 'Claude\claude_desktop_config.json'
}
if (-not $onWindows -and -not $TestMode) { throw 'Non-Windows use is limited to -TestMode with synthetic files.' }
if ($TestMode -and $onWindows) { throw '-TestMode is reserved for synthetic non-Windows test profiles.' }

function Protect-Bytes([byte[]]$Bytes) {
    if ($TestMode) {
        $keyText = $env:T08_TEST_BACKUP_KEY
        if ([string]::IsNullOrWhiteSpace($keyText)) { throw 'Set T08_TEST_BACKUP_KEY for the synthetic test only.' }
        $key = [Convert]::FromBase64String($keyText)
        if ($key.Length -ne 32) { throw 'T08_TEST_BACKUP_KEY must encode 32 bytes.' }
        $aes = [Security.Cryptography.Aes]::Create(); $aes.Key = $key; $aes.GenerateIV()
        try { $enc = $aes.CreateEncryptor(); $cipher = $enc.TransformFinalBlock($Bytes, 0, $Bytes.Length); return [byte[]]($aes.IV + $cipher) }
        finally { $aes.Dispose() }
    }
    return [Security.Cryptography.ProtectedData]::Protect($Bytes, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
}
function Unprotect-Bytes([byte[]]$Bytes) {
    if ($TestMode) {
        $key = [Convert]::FromBase64String($env:T08_TEST_BACKUP_KEY)
        $aes = [Security.Cryptography.Aes]::Create(); $aes.Key = $key; $aes.IV = $Bytes[0..15]
        try { $dec = $aes.CreateDecryptor(); return $dec.TransformFinalBlock($Bytes, 16, $Bytes.Length - 16) }
        finally { $aes.Dispose() }
    }
    return [Security.Cryptography.ProtectedData]::Unprotect($Bytes, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
}
function Set-OwnerOnlyAcl([string]$Path) {
    if ($TestMode) { return }
    $acl = [Security.AccessControl.FileSecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $rule = [Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow')
    [void]$acl.AddAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $acl
}
function New-ProtectedFile([string]$Path) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    $stream.Dispose()
    Set-OwnerOnlyAcl $Path
}
function Write-ProtectedBytes([string]$Path, [byte[]]$Bytes) {
    New-ProtectedFile $Path
    [IO.File]::WriteAllBytes($Path, $Bytes)
}
function Write-Atomic([string]$Path, [byte[]]$Bytes) {
    $tmp = "$Path.tmp-$([guid]::NewGuid().ToString('N'))"
    try {
        Write-ProtectedBytes $tmp $Bytes
        if (Test-Path -LiteralPath $Path) {
            # Windows replacement preserves the destination DACL. Protect it before the swap.
            Set-OwnerOnlyAcl $Path
            [IO.File]::Replace($tmp, $Path, [NullString]::Value)
        }
        else { [IO.File]::Move($tmp, $Path) }
    } finally { if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force } }
}

if ($ListBackups) {
    $backupFiles = @(
        Get-ChildItem -LiteralPath (Split-Path -Parent $ConfigPath) -Filter 'claude_desktop_config.json.protected-*' -File -ErrorAction SilentlyContinue
        Get-ChildItem -LiteralPath (Split-Path -Parent $ConfigPath) -Filter 'claude_desktop_config.json.bak-*' -File -ErrorAction SilentlyContinue
    )
    $backupFiles | Sort-Object LastWriteTime -Descending | ForEach-Object {
        $aclState = 'test-mode-not-applicable'; $access = @()
        if ($onWindows) {
            $acl = Get-Acl -LiteralPath $_.FullName
            $aclState = $acl.AreAccessRulesProtected
            $access = @($acl.Access | ForEach-Object { "$($_.IdentityReference):$($_.FileSystemRights):$($_.AccessControlType)" })
        }
        [pscustomobject]@{
            Path = $_.FullName
            AgeDays = [math]::Round(((Get-Date) - $_.LastWriteTime).TotalDays, 1)
            InheritanceDisabled = $aclState
            AccessRules = $access
            LegacyPossiblyCleartext = $_.Name -like 'claude_desktop_config.json.bak-*'
        }
    }
    return
}
if ($RestoreBackup) {
    if (-not $TestMode -and -not $AllowClaudeRunning) {
        $claude = Get-Process -Name 'claude' -ErrorAction SilentlyContinue
        if ($claude) { throw 'Quit Claude Desktop completely before restoring. Use -AllowClaudeRunning only as an explicit operator override.' }
    }
    if (-not (Test-Path -LiteralPath $RestoreBackup -PathType Leaf)) { throw 'Protected backup not found.' }
    $clear = Unprotect-Bytes ([IO.File]::ReadAllBytes($RestoreBackup))
    $null = [Text.Encoding]::UTF8.GetString($clear) | ConvertFrom-Json
    Write-Atomic $ConfigPath $clear
    Set-OwnerOnlyAcl $ConfigPath
    Write-Host 'Protected backup restored and JSON validated.'
    return
}
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) { throw 'Claude config not found.' }
if (-not $TestMode -and -not $AllowClaudeRunning) {
    $claude = Get-Process -Name 'claude' -ErrorAction SilentlyContinue
    if ($claude) { throw 'Quit Claude Desktop completely, then rerun. Use -AllowClaudeRunning only as an explicit operator override.' }
}
$raw = [IO.File]::ReadAllText($ConfigPath, [Text.Encoding]::UTF8)
try { $config = if ([string]::IsNullOrWhiteSpace($raw)) { [pscustomobject]@{} } else { $raw | ConvertFrom-Json } }
catch { throw 'Existing Claude config is invalid JSON; no files were changed.' }

$dir = Split-Path -Parent $ConfigPath
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$backupPath = Join-Path $dir "claude_desktop_config.json.protected-$stamp"
$backupBytes = Protect-Bytes ([IO.File]::ReadAllBytes($ConfigPath))
Write-ProtectedBytes $backupPath $backupBytes
Set-OwnerOnlyAcl $backupPath
Write-Host "Encrypted, owner-protected recovery backup created: $backupPath"
if ($BackupOnly) { return }

if (-not $config.PSObject.Properties['mcpServers'] -or $null -eq $config.mcpServers) {
    $config | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{}) -Force
}
$mcpServers = $config.mcpServers
# Existing profile entries can contain credentials or managed broker settings.
# Mutation requires explicit operator switches; by default existing entries survive.
$credentialedNames = @('github-safe', 'notion-mcp')
$foundCredentialed = @($credentialedNames | Where-Object { $mcpServers.PSObject.Properties[$_] })
if ($foundCredentialed.Count -gt 0 -and $RemoveCredentialedEntries) {
    foreach ($name in $foundCredentialed) { $mcpServers.PSObject.Properties.Remove($name) }
} elseif ($foundCredentialed.Count -gt 0) {
    Write-Warning "Preserving existing credentialed entries ($($foundCredentialed -join ', ')). Pass -RemoveCredentialedEntries only after reviewing the profile and arranging credential reacquisition."
}
if ($UseTunnelPorts) { $ports = @(18009,18101,18102,18103,18104,18105) }
else { $ports = @(8009,8101,8102,8103,8104,8105) }
$names = @('fusional-mcp','business-intelligence-mcp','api-integration-hub','content-automation-mcp','intelligence-mcp','github-mcp-safe')
for ($i = 0; $i -lt $names.Count; $i++) {
    $url = "http://localhost:$($ports[$i])/mcp/"
    if ($mcpServers.PSObject.Properties[$names[$i]] -and -not $ReplaceExistingMcpEntries) {
        Write-Warning "Preserving existing MCP entry '$($names[$i])'. Pass -ReplaceExistingMcpEntries only after reviewing its settings and credential broker."
        continue
    }
    $mcpServers | Add-Member -NotePropertyName $names[$i] -Force -NotePropertyValue ([pscustomobject]@{
        command = 'npx'; args = @('-y', "mcp-remote@0.17.2", $url, '--allow-http')
    })
}
if (-not $config.PSObject.Properties['isDxtAutoUpdatesEnabled']) { $config | Add-Member -NotePropertyName isDxtAutoUpdatesEnabled -NotePropertyValue $true }
$json = $config | ConvertTo-Json -Depth 50
$bytes = [Text.UTF8Encoding]::new($false).GetBytes($json + [Environment]::NewLine)
# Validate the exact staged bytes before the atomic replacement.
$null = [Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json
Write-Atomic $ConfigPath $bytes
Set-OwnerOnlyAcl $ConfigPath
$check = [IO.File]::ReadAllText($ConfigPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
if (-not $check.mcpServers.PSObject.Properties['fusional-mcp']) { throw "Replacement validation failed; recover from $backupPath" }
Write-Host 'Claude MCP config updated atomically; pre-existing unrelated settings were preserved.'
Write-Host 'mcp-remote pinned to 0.17.2; HTTP transport is limited to explicit localhost URLs.'
if ($foundCredentialed.Count -gt 0 -and $RemoveCredentialedEntries) { Write-Warning 'GitHub and Notion entries were removed by explicit request. Reacquire credentials through an approved user-bound store before re-enabling them.' }
Write-Warning 'Protected backups are listed with -ListBackups. Review age and ACLs, then remove expired files manually only after an operator decision.'
