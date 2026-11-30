param(
    [string]$InstallDir = (Get-Location).Path,
    [string]$Phone,
    [string]$Password
)

$ErrorActionPreference = 'Stop'

$template = Join-Path $InstallDir 'config.example.json'
$target = Join-Path $InstallDir 'config.json'

if (Test-Path -LiteralPath $target) {
    Write-Host 'config.json already exists; nothing to change.'
    exit 0
}

$defaults = @{
    phone            = ''
    password         = ''
    login_url        = 'https://www.mrhiwash.com/GlobalWashCallManager/login/login.do'
    device_url       = 'https://www.mrhiwash.com/GlobalWashCallManager/device/deviceAdministration/index.do?meun=4'
    country_code     = 'in'
    state_filter     = 'Faulted'
    show_browser     = $false
    dry_run          = $true
    delay_ms         = 150
    retry_count      = 2
    retry_delay_ms   = 400
    summary_every    = 50
    max_devices      = 0
    auto_interval_minutes = 1.0
    empty_wait_ms    = 60000
    stop_on_error    = $false
    web_port         = 8765
    web_token        = ''
}

$cfg = @{}
foreach ($key in $defaults.Keys) { $cfg[$key] = $defaults[$key] }

if (Test-Path -LiteralPath $template) {
    try {
        $fromFile = Get-Content -LiteralPath $template -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($prop in $fromFile.PSObject.Properties) {
            $cfg[$prop.Name] = $prop.Value
        }
    } catch {
        Write-Warning "config.example.json could not be read; built-in defaults will be used."
    }
}

if ([string]::IsNullOrWhiteSpace($Phone)) {
    $Phone = Read-Host 'Enter 10-digit Phone / User ID (without +91; press Enter to fill later in the GUI)'
} else {
    Write-Host 'Phone was supplied as an argument; it will not be displayed.'
}

if ($null -eq $Password) {
    $secure = Read-Host 'Enter Password (hidden; press Enter to fill later in the GUI)' -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $Password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
        $secure.Dispose()
    }
} else {
    Write-Host 'Password was supplied as an argument; it will not be displayed.'
}

$cfg['phone'] = ([string]$Phone).Trim()
$cfg['password'] = [string]$Password

if ($cfg['phone'] -and $cfg['phone'] -notmatch '^\d{10}$') {
    Write-Warning 'Phone is not 10 digits. You can correct it in the GUI.'
}

$json = $cfg | ConvertTo-Json -Depth 10
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($target, $json, $utf8NoBom)

$Password = $null
$secure = $null
Write-Host 'config.json created. Keep this file private; it is not included in the portable zip.'
