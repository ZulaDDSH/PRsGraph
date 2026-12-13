$ErrorActionPreference = 'Stop'
$container = $null
$root = [IO.Path]::GetFullPath($env:RUNNER_TEMP).TrimEnd([IO.Path]::DirectorySeparatorChar)
$run = Join-Path $root ('pr-review-csp-' + [guid]::NewGuid().ToString('N'))
$checker = Join-Path $env:GITHUB_WORKSPACE 'tools/ci/check_header_browser.py'
$browser = @(
    (Join-Path $env:ProgramFiles 'Microsoft/Edge/Application/msedge.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Microsoft/Edge/Application/msedge.exe'),
    (Join-Path $env:ProgramFiles 'Google/Chrome/Application/chrome.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Google/Chrome/Application/chrome.exe'),
    (Join-Path $env:LOCALAPPDATA 'Microsoft/Edge/Application/msedge.exe'),
    (Join-Path $env:LOCALAPPDATA 'Google/Chrome/Application/chrome.exe')
) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $browser) { $browser = (Get-Command msedge.exe, chrome.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source }
if (-not $browser) { throw 'Microsoft Edge or Google Chrome is required on the Windows runner for the browser CSP check.' }
function Invoke-Browser([string]$Target, [int]$Wait) {
    $name = Join-Path $run ([guid]::NewGuid().ToString('N'))
    $arguments = @('--headless=new', '--disable-gpu', '--disable-background-networking', '--no-first-run', '--no-default-browser-check',
                   '--virtual-time-budget=5000', '--enable-logging=stderr', "`"--user-data-dir=$name`"", '--dump-dom', $Target)
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $process = Start-Process -FilePath $browser -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput "$name.stdout" -RedirectStandardError "$name.stderr"
    $null = $process.Handle
    $exited = $process.WaitForExit($Wait)
    $seconds = [int]$clock.Elapsed.TotalSeconds
    if (-not $exited) {
        & taskkill.exe /PID $process.Id /T /F | Out-Null
        $null = $process.WaitForExit(10000)
    }
    $process.Refresh()
    $dom = "$(Get-Content -LiteralPath "$name.stdout" -Raw)"
    $marks = @([regex]::Matches("$(Get-Content -LiteralPath "$name.stderr" -Raw)", '(?m)^\[[^\]\r\n]*:CONSOLE[:(]\d+\)?\] "ci-probe: ([^"\r\n]*)", source: ') | ForEach-Object { $_.Groups[1].Value })
    $rendered = $marks -cnotcontains 'icon no' -and ($dom.Contains('data-ci-icon-rendered="yes"') -or $marks -ccontains 'icon yes')
    [pscustomobject]@{
        Exited = $exited; Passed = $rendered -and (-not $exited -or $process.ExitCode -eq 0); Dom = $dom; Log = "$name.stderr"
        Summary = "$(if ($exited) { "exit $($process.ExitCode)" } else { 'timed out' }) after $seconds s; dump characters: $($dom.Length); rendered: $rendered; probe: $($marks -join ', ')"
    }
}
try {
    $null = New-Item -ItemType Directory -Path $run
    $container = (& docker run -d -p '127.0.0.1::8765' -v "${checker}:/tmp/check_header_browser.py:ro" --entrypoint python pr-review:ci /tmp/check_header_browser.py --serve).Trim()
    if ($LASTEXITCODE -ne 0 -or $container -notmatch '^[0-9a-f]{64}$') { throw 'Could not start the dashboard test container.' }
    $ports = @(& docker port $container '8765/tcp')
    $portExit = $LASTEXITCODE
    $address = if ($ports.Count -eq 1) { ([string]$ports[0]).Trim() } else { '' }
    if ($portExit -ne 0 -or $address -notmatch '^127\.0\.0\.1:(\d+)$') {
        $bytes = [BitConverter]::ToString([Text.Encoding]::UTF8.GetBytes($address))
        Write-Output "Test container port (exit ${portExit}, bytes ${bytes}): $($ports -join ', ')"
        & docker logs $container
        throw 'The test container did not publish a loopback port.'
    }
    $url = "http://127.0.0.1:$($Matches[1])/review/?demo=1"
    $response = $null
    for ($attempt = 0; $attempt -lt 30 -and -not $response; $attempt++) {
        try { $response = Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 2 }
        catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $response -or $response.StatusCode -ne 200) {
        & docker logs $container
        throw 'The dashboard test server did not start.'
    }
    $directives = @(([string]$response.Headers['Content-Security-Policy']).Split(';') | ForEach-Object { $_.Trim().ToLowerInvariant() })
    if ("default-src 'none'" -notin $directives -or ($directives | Where-Object { $_ -match '^img-src(?:\s|$)' -and $_ -ne "img-src 'self'" })) {
        throw 'The dashboard response did not carry its restrictive CSP.'
    }
    Write-Output "Browser: $browser $((Get-Item -LiteralPath $browser).VersionInfo.ProductVersion); session $((Get-Process -Id $PID).SessionId); SYSTEM $([Security.Principal.WindowsIdentity]::GetCurrent().IsSystem)"
    $result = Invoke-Browser $url 45000
    Write-Output "Browser $($result.Summary)"
    if (-not $result.Passed) {
        $marker = ([regex]::Matches($result.Dom, 'data-ci-icon-(rendered|debug)="[^"]*"', 'IgnoreCase') | ForEach-Object { $_.Value }) -join '; '
        $errors = (Get-Content -LiteralPath $result.Log | Where-Object { $_ -notmatch 'edge_auth|oneauth' }) -join "`n"
        if ($errors -and $errors.Length -gt 2000) { $errors = $errors.Substring($errors.Length - 2000) }
        Write-Output "Marker: $marker; stderr: $errors"
        try {
            $policies = @(Get-Item 'HKLM:\SOFTWARE\Policies\Microsoft\Edge', 'HKCU:\SOFTWARE\Policies\Microsoft\Edge' -ErrorAction SilentlyContinue | ForEach-Object { $_.Property; $_.GetSubKeyNames() }) -join ', '
            Write-Output "Pending browser update: $(Test-Path -LiteralPath (Join-Path (Split-Path $browser) 'new_msedge.exe')); other msedge processes: $(@(Get-Process msedge -ErrorAction SilentlyContinue).Count); Edge policy names: $policies"
            Write-Output "Variant, small page from the test server: $((Invoke-Browser ($url -replace 'review/.*$', 'nope') 20000).Summary)"
            $saved = Join-Path $run 'page.html'
            [IO.File]::WriteAllText($saved, $response.Content)
            Write-Output "Variant, dashboard from a file ($($response.Content.Length) characters): $((Invoke-Browser "$(([Uri]$saved).AbsoluteUri)?demo=1" 20000).Summary)"
            Write-Output 'Test server requests:'
            & docker logs $container
        }
        catch { Write-Output "Diagnostics stopped: $($_.Exception.Message)" }
        if (-not $result.Exited) { throw 'The browser CSP check timed out.' }
        throw 'The dashboard icon was not rendered under the served CSP.'
    }
    Write-Output 'Dashboard icon rendered under the HTTP response CSP.'
}
finally {
    if ($container -match '^[0-9a-f]{64}$') { & docker rm -f $container | Out-Null }
    $full = [IO.Path]::GetFullPath($run)
    if (-not $full.StartsWith($root + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Test cleanup path is outside the runner temporary directory.' }
    if (Test-Path -LiteralPath $full) { Remove-Item -LiteralPath $full -Recurse -Force -ErrorAction SilentlyContinue }
}
