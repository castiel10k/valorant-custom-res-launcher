<#
.SYNOPSIS
    Menu for running the VALORANT launcher's Python / PowerShell scripts.

.EXAMPLE
    .\run.ps1                    # show the menu
    .\run.ps1 -Run fullscreen    # run an entry by key, no menu
    .\run.ps1 -Run windowed
    .\run.ps1 -Run some_script.py -ExtraArgs "--flag"   # any .py / .ps1 in this folder
#>
param(
    [string]$Run,
    [string[]]$ExtraArgs = @()
)

Set-Location -LiteralPath $PSScriptRoot

# ---- find Python -----------------------------------------------------------
$PythonExe = $null
$PythonPre = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonExe = 'py'; $PythonPre = @('-3')
} else {
    foreach ($c in 'python', 'python3') {
        if (Get-Command $c -ErrorAction SilentlyContinue) { $PythonExe = $c; break }
    }
}
if (-not $PythonExe) {
    Write-Host "Python was not found. Install Python 3 and tick 'Add to PATH'." -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}

# ---- what the menu offers (edit freely) ------------------------------------
$Items = @(
    @{ Key = 'launch';     Label = 'Launch VALORANT (ask fullscreen / windowed)'; File = 'valorant_launcher.py'; Args = @() },
    @{ Key = 'fullscreen'; Label = 'Launch VALORANT - fullscreen';                File = 'valorant_launcher.py'; Args = @('--mode', 'fullscreen') },
    @{ Key = 'windowed';   Label = 'Launch VALORANT - windowed';                  File = 'valorant_launcher.py'; Args = @('--mode', 'windowed') },
    @{ Key = 'config';     Label = 'Config maker (GUI)';                          File = 'config_maker.py';      Args = @() },
    @{ Key = 'config-tui'; Label = 'Config maker (terminal)';                     File = 'config_maker.py';      Args = @('--tui') },
    @{ Key = 'unlock';     Label = 'Unlock GameUserSettings.ini files';           File = 'valorant_launcher.py'; Args = @('--unlock') },
    @{ Key = 'enable-all'; Label = 'Enable all monitors';                         File = 'enable-all.ps1';       Args = @() }
)

# Any other .py / .ps1 in this folder shows up automatically at the end.
$known = $Items | ForEach-Object { $_.File.ToLower() }
$known += @('run.ps1', 'valorant-launcher.ps1')
Get-ChildItem -LiteralPath $PSScriptRoot -File |
    Where-Object { $_.Extension -in '.py', '.ps1' -and $known -notcontains $_.Name.ToLower() } |
    ForEach-Object {
        $Items += @{ Key = $_.Name; Label = "Run $($_.Name)"; File = $_.Name; Args = @() }
    }

# ---- running ----------------------------------------------------------------
function Invoke-Item2([hashtable]$Item, [string[]]$More) {
    $path = Join-Path $PSScriptRoot $Item.File
    if (-not (Test-Path -LiteralPath $path)) {
        Write-Host "Not found: $path" -ForegroundColor Red
        return 1
    }
    $more = @($Item.Args) + @($More)
    Write-Host ""
    Write-Host ">> $($Item.Label)" -ForegroundColor Cyan
    Write-Host ""
    # Start-Process -NoNewWindow keeps the console attached, so input() prompts work.
    if ($Item.File -like '*.ps1') {
        $exe  = 'powershell'
        $list = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$path`"") + $more
    } else {
        $exe  = $PythonExe
        $list = @($PythonPre) + @("`"$path`"") + $more
    }
    $p = Start-Process -FilePath $exe -ArgumentList $list -NoNewWindow -Wait -PassThru
    return $p.ExitCode
}

# ---- direct mode: .\run.ps1 -Run <key or file name> -------------------------
if ($Run) {
    $item = $Items | Where-Object { $_.Key -eq $Run -or $_.File -eq $Run } | Select-Object -First 1
    if (-not $item) {
        Write-Host "Unknown entry '$Run'. Keys: $((($Items | ForEach-Object { $_.Key }) -join ', '))" -ForegroundColor Red
        exit 1
    }
    exit (Invoke-Item2 $item $ExtraArgs)
}

# ---- menu -------------------------------------------------------------------
while ($true) {
    Clear-Host
    Write-Host "==============================="
    Write-Host " VALORANT launcher tools"
    Write-Host "==============================="
    Write-Host ""
    for ($i = 0; $i -lt $Items.Count; $i++) {
        Write-Host ("  {0,2}) {1}" -f ($i + 1), $Items[$i].Label)
    }
    Write-Host "   q) Quit"
    Write-Host ""
    $choice = (Read-Host "Choose").Trim()
    if ($choice -in 'q', 'quit', 'exit', '') { break }
    if ($choice -match '^\d+$' -and [int]$choice -ge 1 -and [int]$choice -le $Items.Count) {
        $null = Invoke-Item2 $Items[[int]$choice - 1] @()
        Write-Host ""
        Read-Host "Press Enter to return to the menu"
    } else {
        Write-Host "Invalid choice." -ForegroundColor Yellow
        Start-Sleep -Seconds 1
    }
}
