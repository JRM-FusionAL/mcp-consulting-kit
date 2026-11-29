$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot '..\scripts\harden-claude-mcp-config.ps1'
$root = Join-Path ([IO.Path]::GetTempPath()) ("t08-synthetic-" + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $root
$key = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Fill($key)
$env:T08_TEST_BACKUP_KEY = [Convert]::ToBase64String($key)
$path = Join-Path $root 'claude_desktop_config.json'
$original = '{"theme":"dark","custom":{"keep":true},"mcpServers":{"github-safe":{"env":{"GITHUB_TOKEN":"DUMMY_GH_SECRET_123"}},"notion-mcp":{"env":{"OPENAPI_MCP_HEADERS":"DUMMY_NOTION_SECRET_456"}}}}'
[IO.File]::WriteAllText($path, $original, [Text.UTF8Encoding]::new($false))
try {
    & $script -ConfigPath $path -TestMode
    & $script -ConfigPath $path -TestMode
    $result = [IO.File]::ReadAllText($path) | ConvertFrom-Json
    if ($result.theme -ne 'dark' -or -not $result.custom.keep) { throw 'Unrelated settings were not preserved.' }
    if ($result.mcpServers.PSObject.Properties['github-safe'] -or $result.mcpServers.PSObject.Properties['notion-mcp']) { throw 'Credentialed server entries remained.' }
    if ($result.mcpServers.'fusional-mcp'.args[1] -ne 'mcp-remote@0.17.2') { throw 'Bridge version is not pinned.' }
    if ($result.mcpServers.'fusional-mcp'.args[2] -notmatch '^http://localhost:') { throw 'HTTP destination is not loopback.' }
    $backups = @(Get-ChildItem $root -Filter 'claude_desktop_config.json.protected-*' -File)
    if ($backups.Count -ne 2) { throw "Expected 2 recovery backups; got $($backups.Count)." }
    foreach ($backup in $backups) {
        $blob = [IO.File]::ReadAllBytes($backup.FullName)
        $text = [Text.Encoding]::UTF8.GetString($blob)
        if ($text.Contains('DUMMY_GH_SECRET_123') -or $text.Contains('DUMMY_NOTION_SECRET_456')) { throw 'Backup contains a cleartext dummy secret.' }
    }
    # Interrupted/invalid input must leave the config untouched.
    [IO.File]::WriteAllText($path, '{invalid json')
    try { & $script -ConfigPath $path -TestMode; throw 'Invalid JSON unexpectedly accepted.' } catch { if ($_.Exception.Message -eq 'Invalid JSON unexpectedly accepted.') { throw } }
    if ([IO.File]::ReadAllText($path) -ne '{invalid json') { throw 'Failed run changed config.' }
    # Restore the first backup, which contains the original synthetic config.
    & $script -ConfigPath $path -TestMode -RestoreBackup $backups[0].FullName
    $restored = [IO.File]::ReadAllText($path)
    if (-not $restored.Contains('DUMMY_GH_SECRET_123')) { throw 'Protected backup restore failed.' }
    'PASS: two idempotent runs, unrelated settings preserved, secrets omitted from active config, pin/loopback enforced, backups encrypted, invalid input left untouched, protected restore succeeded.'
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force
    Remove-Item Env:T08_TEST_BACKUP_KEY -ErrorAction SilentlyContinue
}
