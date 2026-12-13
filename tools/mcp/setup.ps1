# Registers the PR review MCP server for the current user. Run: powershell -File tools\mcp\setup.ps1
$ErrorActionPreference = 'Stop'
$PSNativeCommandArgumentPassing = 'Legacy'
$url = 'https://review.example.com/review/mcp'
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { throw 'GitHub CLI (gh) not found. Install it from https://cli.github.com and run: gh auth login' }
if (-not ((& gh auth token) 2>$null)) { throw 'gh is not signed in. Run: gh auth login   then: gh auth refresh -s read:org' }
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Python 3 (python) not found. Install it and run this again.' }
$cli = (Get-Command claude -ErrorAction SilentlyContinue).Source
if (-not $cli) {
  foreach ($p in @("$env:USERPROFILE\.local\bin\claude.exe", "$env:APPDATA\npm\claude.cmd", "$env:LOCALAPPDATA\Programs\claude\claude.exe")) { if (Test-Path $p) { $cli = $p; break } }
}
if (-not $cli) {
  $cli = Get-ChildItem "$env:LOCALAPPDATA\Claude-Data" -Recurse -Filter claude.exe -ErrorAction SilentlyContinue | Where-Object { $_.FullName -like '*claude-code*' } | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $cli) { throw 'The claude command was not found. Install it (npm install -g @anthropic-ai/claude-code), or open the client in this repo: .mcp.json already configures the server.' }
$dir = Join-Path $env:USERPROFILE '.claude\pr-review'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Copy-Item -Force (Join-Path $PSScriptRoot 'auth_header.py') $dir
$config = @{ type = 'http'; url = $url; headersHelper = 'python "' + ($dir -replace '\\', '/') + '/auth_header.py"' } | ConvertTo-Json -Compress
try { & $cli mcp remove --scope user pr-review 2>$null | Out-Null } catch { }
& $cli mcp add-json --scope user pr-review ($config -replace '(\\*)"', '$1$1\"')
if ($LASTEXITCODE -ne 0) { throw 'claude mcp add-json failed, so the server is not registered.' }
Write-Host 'Done. Restart the client, then run /mcp to check pr-review.'
