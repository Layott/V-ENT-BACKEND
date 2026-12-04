# Start V-ENT on a venue PC with a copy of one tournament (build list B15).
# See deploy/venue/README.md. Run from the V-ENT-BACKEND folder.
#
#   .\deploy\venue\start-venue.ps1 -Copy C:\path\to\slug-venue-copy.json   first run, or with -Replace for a newer copy
#   .\deploy\venue\start-venue.ps1                                         start what is already loaded
param(
    [string]$Copy = '',
    [switch]$Replace,
    [string]$Frontend = '..\V-ENT-FRONTEND'
)
$ErrorActionPreference = 'Stop'

# This PC's address on the venue network, for phones and the OBS PC.
$ip = (Get-NetIPAddress -AddressFamily IPv4 |
       Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
       Select-Object -First 1).IPAddress
if (-not $ip) { $ip = 'localhost' }

$env:VENT_VENUE = '1'
$env:DB_ENGINE = 'sqlite'
$env:SQLITE_NAME = 'venue.sqlite3'
$env:DEBUG = 'True'
$env:FRONTEND_URL = "http://${ip}:3005"
$env:ALLOWED_HOSTS = "localhost,127.0.0.1,$ip"

$python = '.\venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'No venv here. Follow deploy/venue/README.md, Before the day.' }

& $python manage.py migrate -v 0
if ($Copy) {
    if ($Replace) { & $python manage.py venue_load $Copy --replace } else { & $python manage.py venue_load $Copy }
    if ($LASTEXITCODE -ne 0) { throw 'The copy did not load.' }
}

Write-Host ''
Write-Host "API:  http://${ip}:8000"
Write-Host "Site: http://${ip}:3005   (phones and the OBS PC use this address)"
Write-Host 'Give the organiser and each helper a password here, then they sign in as themselves:'
Write-Host "  $python manage.py changepassword <username>"
Write-Host ''

Start-Process -FilePath $python -ArgumentList 'manage.py', 'runserver', '0.0.0.0:8000', '--noreload' -NoNewWindow
Push-Location $Frontend
try {
    # The API address is baked into the site when it is built, so it is built
    # here, once per address: a PC that moves to another network rebuilds.
    $env:NEXT_PUBLIC_API_URL = "http://${ip}:8000"
    $marker = '.next\venue-api.txt'
    $built = if (Test-Path $marker) { Get-Content $marker -Raw } else { '' }
    if ($built.Trim() -ne $env:NEXT_PUBLIC_API_URL) {
        Write-Host 'Building the site for this address (a few minutes, once)...'
        pnpm build
        if ($LASTEXITCODE -ne 0) { throw 'The site did not build.' }
        Set-Content -Path $marker -Value $env:NEXT_PUBLIC_API_URL
    }
    pnpm start -p 3005 -H 0.0.0.0
} finally {
    Pop-Location
}
