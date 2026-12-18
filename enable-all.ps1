Write-Host "==============================="
Write-Host "Enable All Monitors"
Write-Host "==============================="
Write-Host ""

# Check for admin rights
$identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Requesting administrator privileges..."
    Start-Process -FilePath powershell -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}

Write-Host "Checking if VALORANT is running..."
if (Get-Process -Name "VALORANT-Win64-Shipping" -ErrorAction SilentlyContinue) {
    Write-Host ""
    Write-Host "VALORANT is currently running!"
    Write-Host "Monitors will only be enabled when VALORANT is NOT running."
} else {
    Write-Host "VALORANT is NOT running."
    Write-Host ""

    Write-Host "Checking for disabled monitors..."
    $disabled = Get-PnpDevice -Class Monitor | Where-Object { $_.Status -eq 'Error' }
    if ($disabled) {
        Write-Host "Found disabled monitors. Enabling..."
        $disabled | Enable-PnpDevice -Confirm:$false
        Write-Host ""
        Write-Host "Success! Monitors have been enabled."
    } else {
        Write-Host "All monitors are already enabled."
    }
}

Write-Host ""
Read-Host "Press Enter to close"
