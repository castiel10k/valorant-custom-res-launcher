<#
.SYNOPSIS
    Starts the VALORANT launcher app (settings + Launch buttons) with no terminal window.

.EXAMPLE
    .\run.ps1                    # open the app
    .\run.ps1 -Run fullscreen    # launch straight away (also: windowed, default, enable-all, unlock)

    For no console flash at all, use the app's "Create desktop shortcut" button
    and start it from that shortcut.
#>
param(
    [string]$Run
)

Set-Location -LiteralPath $PSScriptRoot

# hide the console this script was started in (only when it belongs to us)
try {
    Add-Type -Namespace VL -Name Win -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern IntPtr GetConsoleWindow();
[DllImport("kernel32.dll")] public static extern uint GetConsoleProcessList(uint[] ids, uint count);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
'@
    $cmdLine = [Environment]::CommandLine
    $hwnd = [VL.Win]::GetConsoleWindow()
    if ($hwnd -ne [IntPtr]::Zero -and $cmdLine -match 'run\.ps1' -and $cmdLine -notmatch '-NoExit' -and
        [VL.Win]::GetConsoleProcessList((New-Object 'uint32[]' 4), 4) -eq 1) {
        [void][VL.Win]::ShowWindow($hwnd, 0)
    }
} catch { }

function Test-Cmd([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

$pre = @()
if     (Test-Cmd 'pyw')     { $exe = 'pyw'; $pre = @('-3') }
elseif (Test-Cmd 'pythonw') { $exe = 'pythonw' }
elseif (Test-Cmd 'py')      { $exe = 'py'; $pre = @('-3') }
elseif (Test-Cmd 'python')  { $exe = 'python' }
else {
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show("Python was not found. Install Python 3 and tick 'Add to PATH'.", 'VALORANT launcher', 'OK', 'Error')
    exit 1
}

switch ($Run) {
    ''           { $file = 'config_maker.py';      $pyArgs = @() }
    'fullscreen' { $file = 'valorant_launcher.py'; $pyArgs = @('--mode', 'fullscreen') }
    'windowed'   { $file = 'valorant_launcher.py'; $pyArgs = @('--mode', 'windowed') }
    'default'    { $file = 'valorant_launcher.py'; $pyArgs = @('--mode', 'default') }
    'enable-all' { $file = 'valorant_launcher.py'; $pyArgs = @('--enable-all') }
    'unlock'     { $file = 'valorant_launcher.py'; $pyArgs = @('--unlock') }
    default {
        Add-Type -AssemblyName System.Windows.Forms
        [void][System.Windows.Forms.MessageBox]::Show("Unknown entry '$Run'. Use: fullscreen, windowed, default, enable-all, unlock (or nothing to open the app).", 'VALORANT launcher', 'OK', 'Error')
        exit 1
    }
}

$path = Join-Path $PSScriptRoot $file
$list = @($pre) + @("`"$path`"") + @($pyArgs)
Start-Process -FilePath $exe -ArgumentList $list -WorkingDirectory $PSScriptRoot
