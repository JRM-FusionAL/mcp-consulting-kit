$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot '..\scripts\harden-claude-mcp-config.ps1'
$onWindows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
$root = Join-Path ([IO.Path]::GetTempPath()) ("t08-synthetic-" + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $root
$path = Join-Path $root 'claude_desktop_config.json'
$testArgs = @{ ConfigPath = $path }
if (-not $onWindows) {
    $key = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Fill($key)
    $env:T08_TEST_BACKUP_KEY = [Convert]::ToBase64String($key)
    $testArgs.TestMode = $true
}
$original = '{"theme":"dark","custom":{"keep":true},"mcpServers":{"github-safe":{"env":{"GITHUB_TOKEN":"DUMMY_GH_SECRET_123"}},"notion-mcp":{"env":{"OPENAPI_MCP_HEADERS":"DUMMY_NOTION_SECRET_456"}},"github-mcp-safe":{"command":"credential-broker","env":{"TOKEN":"DUMMY_BROKER_SECRET_789"}},"fusional-mcp":{"command":"custom-broker","env":{"TOKEN":"DUMMY_FUSIONAL_SECRET_987"}}}}'
[IO.File]::WriteAllText($path, $original, [Text.UTF8Encoding]::new($false))
try {
    # Without explicit switches the existing credentialed entries and broker definitions survive.
    & $script @testArgs
    $preserved = [IO.File]::ReadAllText($path) | ConvertFrom-Json
    if (-not $preserved.mcpServers.'github-safe' -or -not $preserved.mcpServers.'notion-mcp') { throw 'Credentialed entries were changed without opt-in.' }
    if ($preserved.mcpServers.'github-mcp-safe'.command -ne 'credential-broker' -or $preserved.mcpServers.'fusional-mcp'.command -ne 'custom-broker') { throw 'Existing broker entries were overwritten without opt-in.' }

    # Explicit flags authorize removal/replacement after the operator has reviewed the synthetic profile.
    & $script @testArgs -RemoveCredentialedEntries -ReplaceExistingMcpEntries
    $result = [IO.File]::ReadAllText($path) | ConvertFrom-Json
    if ($result.theme -ne 'dark' -or -not $result.custom.keep) { throw 'Unrelated settings were not preserved.' }
    if ($result.mcpServers.PSObject.Properties['github-safe'] -or $result.mcpServers.PSObject.Properties['notion-mcp']) { throw 'Credentialed entries were not removed after opt-in.' }
    if ($result.mcpServers.'fusional-mcp'.args[1] -ne 'mcp-remote@0.17.2') { throw 'Bridge version is not pinned.' }
    if ($result.mcpServers.'fusional-mcp'.args[2] -notmatch '^http://localhost:') { throw 'HTTP destination is not loopback.' }
    $backups = @(Get-ChildItem $root -Filter 'claude_desktop_config.json.protected-*' -File | Sort-Object LastWriteTime)
    if ($backups.Count -ne 2) { throw "Expected 2 recovery backups; got $($backups.Count)." }
    foreach ($backup in $backups) {
        $blob = [IO.File]::ReadAllBytes($backup.FullName)
        $text = [Text.Encoding]::UTF8.GetString($blob)
        if ($text.Contains('DUMMY_GH_SECRET_123') -or $text.Contains('DUMMY_NOTION_SECRET_456') -or $text.Contains('DUMMY_BROKER_SECRET_789')) { throw 'Backup contains a cleartext dummy secret.' }
        if ($onWindows) {
            $acl = Get-Acl -LiteralPath $backup.FullName
            if (-not $acl.AreAccessRulesProtected) { throw 'Backup ACL inherits permissions.' }
            $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
            $unexpected = @($acl.Access | Where-Object { $_.AccessControlType -ne 'Allow' -or $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -ne $sid })
            if ($unexpected.Count) { throw 'Backup ACL grants access beyond the current user.' }
        }
    }

    # Invalid input must leave the original bytes untouched.
    [IO.File]::WriteAllText($path, '{invalid json')
    try { & $script @testArgs; throw 'Invalid JSON unexpectedly accepted.' } catch { if ($_.Exception.Message -eq 'Invalid JSON unexpectedly accepted.') { throw } }
    if ([IO.File]::ReadAllText($path) -ne '{invalid json') { throw 'Failed run changed config.' }

    # On Windows, emulate a live Claude process to verify restore is also guarded.
    if ($onWindows) {
        function Get-Process { param([string]$Name, [string]$ErrorAction); if ($Name -eq 'claude') { [pscustomobject]@{ Name = 'claude' } } }
        try {
            try { & $script @testArgs -RestoreBackup $backups[0].FullName; throw 'Restore unexpectedly ran while Claude was active.' }
            catch { if ($_.Exception.Message -eq 'Restore unexpectedly ran while Claude was active.') { throw }; if ($_.Exception.Message -notmatch 'Quit Claude Desktop') { throw } }
        } finally { Remove-Item Function:\Get-Process -ErrorAction SilentlyContinue }
    }
    # Restore the first protected backup, which contains the original synthetic profile.
    & $script @testArgs -RestoreBackup $backups[0].FullName
    $restored = [IO.File]::ReadAllText($path)
    if (-not $restored.Contains('DUMMY_GH_SECRET_123')) { throw 'Protected backup restore failed.' }
    if ($onWindows) {
        $acl = Get-Acl -LiteralPath $path
        if (-not $acl.AreAccessRulesProtected) { throw 'Restored config ACL inherits permissions.' }
    }
    'PASS: opt-in preservation/removal/replacement, unrelated settings, pin/loopback, encrypted owner-only backups, invalid JSON no-write, protected restore, and Windows active-Claude guard.'
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force
    Remove-Item Env:T08_TEST_BACKUP_KEY -ErrorAction SilentlyContinue
}
