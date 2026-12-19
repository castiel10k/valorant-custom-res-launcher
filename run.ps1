<#
.SYNOPSIS
    GUI menu for the VALORANT launcher tools. No terminal window is shown:
    everything is started through pythonw and shows its own small window.

.EXAMPLE
    .\run.ps1                    # open the menu
    .\run.ps1 -Run fullscreen    # run an entry by key, no menu
    .\run.ps1 -Run windowed
    .\run.ps1 -Run enable-all
    .\run.ps1 -Run some_script.py -ExtraArgs "--flag"   # any .py / .ps1 in this folder

    For no terminal flash at all, start the menu from the desktop shortcut that
    the menu itself can create ("Create desktop shortcut").
#>
param(
    [string]$Run,
    [string[]]$ExtraArgs = @()
)

Set-Location -LiteralPath $PSScriptRoot
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

function Show-Message([string]$Message, [string]$Icon = 'Information') {
    [void][System.Windows.Forms.MessageBox]::Show($Message, 'VALORANT launcher', 'OK', $Icon)
}

# ---- hide the console this script runs in -----------------------------------
# Only when PowerShell was started to run this file (double-click, shortcut, -File)
# and the console belongs to us, never a terminal you typed the command into.
try {
    Add-Type -Namespace VL -Name Win -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern IntPtr GetConsoleWindow();
[DllImport("kernel32.dll")] public static extern uint GetConsoleProcessList(uint[] ids, uint count);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
'@
    $cmdLine = [Environment]::CommandLine
    $hwnd = [VL.Win]::GetConsoleWindow()
    if ($hwnd -ne [IntPtr]::Zero -and
        $cmdLine -match 'run\.ps1' -and $cmdLine -notmatch '-NoExit' -and
        [VL.Win]::GetConsoleProcessList((New-Object 'uint32[]' 4), 4) -eq 1) {
        [void][VL.Win]::ShowWindow($hwnd, 0)
    }
} catch { }

# ---- find Python -----------------------------------------------------------
function Test-Cmd([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

$PyGui = $null      # no console window (pythonw)
$PyCon = $null      # with console (only for the terminal wizard / unknown scripts)
if     (Test-Cmd 'pyw')     { $PyGui = @{ Exe = 'pyw';     Pre = @('-3') } }
elseif (Test-Cmd 'pythonw') { $PyGui = @{ Exe = 'pythonw'; Pre = @() } }
if (Test-Cmd 'py') {
    $PyCon = @{ Exe = 'py'; Pre = @('-3') }
} else {
    foreach ($c in 'python', 'python3') {
        if (Test-Cmd $c) { $PyCon = @{ Exe = $c; Pre = @() }; break }
    }
}
if (-not $PyGui) { $PyGui = $PyCon }    # last resort: the scripts hide their own console
if (-not $PyCon) { $PyCon = $PyGui }
if (-not $PyGui) {
    Show-Message "Python was not found. Install Python 3 and tick 'Add to PATH'." 'Error'
    exit 1
}

# ---- what the menu offers (edit freely) ------------------------------------
# Close = $true closes the menu after starting the entry. Console = $true opens a terminal.
$Items = @(
    @{ Key = 'fullscreen'; Label = 'Launch VALORANT - fullscreen';                   File = 'valorant_launcher.py'; Args = @('--mode', 'fullscreen'); Close = $true },
    @{ Key = 'windowed';   Label = 'Launch VALORANT - windowed';                     File = 'valorant_launcher.py'; Args = @('--mode', 'windowed');   Close = $true },
    @{ Key = 'enable-all'; Label = 'Enable all monitors + restore resolution';       File = 'valorant_launcher.py'; Args = @('--enable-all') },
    @{ Key = 'config';     Label = 'Config maker';                                   File = 'config_maker.py';      Args = @() },
    @{ Key = 'unlock';     Label = 'Unlock GameUserSettings.ini files';              File = 'valorant_launcher.py'; Args = @('--unlock') },
    @{ Key = 'shortcut';   Label = 'Create desktop shortcut (no terminal flash)';    Action = 'shortcut' }
)

# Any other .py / .ps1 in this folder shows up automatically at the end (in a terminal).
$known = @($Items | Where-Object { $_.File } | ForEach-Object { $_.File.ToLower() })
$known += @('run.ps1', 'valorant-launcher.ps1', 'enable-all.ps1')
Get-ChildItem -LiteralPath $PSScriptRoot -File |
    Where-Object { $_.Extension -in '.py', '.ps1' -and $known -notcontains $_.Name.ToLower() } |
    ForEach-Object {
        $Items += @{ Key = $_.Name; Label = "Run $($_.Name) (terminal)"; File = $_.Name; Args = @(); Console = $true }
    }

# ---- running ----------------------------------------------------------------
function Start-Item($Item, [string[]]$More, [bool]$Wait) {
    $path = Join-Path $PSScriptRoot $Item.File
    if (-not (Test-Path -LiteralPath $path)) {
        Show-Message "Not found: $path" 'Error'
        return 1
    }
    $splat = @{ WorkingDirectory = $PSScriptRoot; PassThru = $true }
    if ($Item.File -like '*.ps1') {
        $splat.FilePath = (Get-Process -Id $PID).Path
        $list = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$path`"")
    } else {
        $py = if ($Item.Console) { $PyCon } else { $PyGui }
        $splat.FilePath = $py.Exe
        $list = @($py.Pre) + @("`"$path`"")
    }
    $list += @($Item.Args)
    if ($More) { $list += $More }
    if ($Item.Console) { $splat.WindowStyle = 'Normal' }
    if ($Wait) { $splat.Wait = $true }

    $p = Start-Process @splat -ArgumentList $list
    if ($Wait) { return $p.ExitCode }
    return 0
}

function New-DesktopShortcut {
    $lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'VALORANT Launcher.lnk'
    $sc  = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
    $sc.TargetPath       = (Get-Process -Id $PID).Path
    $sc.Arguments        = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSCommandPath`""
    $sc.WorkingDirectory = $PSScriptRoot
    $sc.WindowStyle      = 7      # minimized
    $sc.Description      = 'VALORANT launcher menu'
    $sc.Save()
    Show-Message "Shortcut created:`n$lnk"
}

# ---- direct mode: .\run.ps1 -Run <key or file name> -------------------------
if ($Run) {
    $item = $Items | Where-Object { $_.Key -eq $Run -or $_.File -eq $Run } | Select-Object -First 1
    if (-not $item -or -not $item.File) {
        Show-Message "Unknown entry '$Run'.`nKeys: $((($Items | ForEach-Object { $_.Key }) -join ', '))" 'Error'
        exit 1
    }
    exit (Start-Item $item $ExtraArgs $true)
}

# ---- menu -------------------------------------------------------------------
$form = New-Object System.Windows.Forms.Form
$form.Text            = 'VALORANT launcher'
$form.StartPosition   = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox     = $false
$form.Font            = New-Object System.Drawing.Font('Segoe UI', 10)
$form.AutoSize        = $true
$form.AutoSizeMode    = 'GrowAndShrink'
$form.KeyPreview      = $true
$form.Add_KeyDown({ if ($_.KeyCode -eq 'Escape') { $this.Close() } })
$form.Add_Shown({ $this.Activate() })

$panel = New-Object System.Windows.Forms.FlowLayoutPanel
$panel.FlowDirection = 'TopDown'
$panel.WrapContents  = $false
$panel.AutoSize      = $true
$panel.Padding       = New-Object System.Windows.Forms.Padding(14)
$form.Controls.Add($panel)

foreach ($it in $Items) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text   = $it.Label
    $b.Width  = 400
    $b.Height = 38
    $b.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 6)
    $b.Tag    = $it
    $b.Add_Click({
        $entry = $this.Tag
        if ($entry.Action -eq 'shortcut') { New-DesktopShortcut; return }
        [void](Start-Item $entry @() $false)
        if ($entry.Close -eq $true) { $this.FindForm().Close() }
    })
    $panel.Controls.Add($b)
}

[void]$form.ShowDialog()
