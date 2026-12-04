# Start V-ENT on a venue PC with a copy of one tournament (build list B15).
# See deploy/venue/README.md. Run from the V-ENT-BACKEND folder.
#
#   .\deploy\venue\start-venue.ps1 -Copy C:\path\to\slug-venue-copy.json   first run, or with -Replace for a newer copy
#   .\deploy\venue\start-venue.ps1                                         start what is already loaded
#
# Every setting a fresh clone lacks is set here. Found by running these steps on
# fresh clones (4 December 2026): with no .env the API answered 500 to every
# request (no SECRET_KEY), refused the venue site's own address (CORS), and
# sign-in needs NextAuth's secret and address.
param(
    [string]$Copy = '',
    [switch]$Replace,
    [string]$Frontend = '..\V-ENT-FRONTEND',
    # The venue network address, when the PC has several and the guess is wrong.
    [string]$Ip = ''
)
$ErrorActionPreference = 'Stop'

# This PC's address on the venue network, for phones and the OBS PC: the adapter
# that has a default gateway. The first address of any adapter was a WSL virtual
# switch on the first real run (172.19.224.1, 4 December 2026), which no phone can
# reach and which the API then refused to answer on the real address.
$ip = $Ip
if (-not $ip) {
    $ip = (Get-NetIPConfiguration |
           Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } |
           Select-Object -First 1).IPv4Address.IPAddress
}
if (-not $ip) {
    $ip = (Get-NetIPAddress -AddressFamily IPv4 |
           Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
           Select-Object -First 1).IPAddress
}
if (-not $ip) { $ip = 'localhost' }
$site = "http://${ip}:3005"
$api = "http://${ip}:8000"

$python = '.\venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'No venv here. Follow deploy/venue/README.md, Before the day.' }

# Two secrets made once on this PC and kept beside its database: the API's own
# key, and the one the site signs its sign-in cookie with. Never the live ones.
$secretsFile = 'venue-secrets.txt'
if (-not (Test-Path $secretsFile)) {
    & $python -c "import secrets; print(secrets.token_urlsafe(50)); print(secrets.token_urlsafe(32))" |
        Set-Content -Path $secretsFile
}
$secrets = Get-Content $secretsFile

$env:VENT_VENUE = '1'
$env:DB_ENGINE = 'sqlite'
$env:SQLITE_NAME = 'venue.sqlite3'
$env:DEBUG = 'True'
$env:SECRET_KEY = $secrets[0]
$env:FRONTEND_URL = $site
$env:ALLOWED_HOSTS = "localhost,127.0.0.1,$ip"
$env:CORS_ALLOWED_ORIGINS = $site
$env:CSRF_TRUSTED_ORIGINS = $site

& $python manage.py migrate -v 0
if ($Copy) {
    if ($Replace) { & $python manage.py venue_load $Copy --replace } else { & $python manage.py venue_load $Copy }
    if ($LASTEXITCODE -ne 0) { throw 'The copy did not load.' }
}

Write-Host ''
Write-Host "API:  $api"
Write-Host "Site: $site   (phones and the OBS PC use this address)"
Write-Host 'Give the organiser and each helper a password here, then they sign in as themselves:'
Write-Host "  $python manage.py changepassword <username>"
Write-Host 'The first time, Windows asks whether to let Python and Node through the firewall: allow them on private networks.'
Write-Host ''

Start-Process -FilePath $python -ArgumentList 'manage.py', 'runserver', '0.0.0.0:8000', '--noreload' -NoNewWindow
Push-Location $Frontend
try {
    # Baked into the site when it is built, so it is built here, and again
    # whenever the address changes (a PC that moves to another network).
    $env:NEXT_PUBLIC_API_URL = $api
    $env:NEXT_PUBLIC_MEDIA_HOST = $ip
    # Read when the site runs: sign-in's own address and secret.
    $env:NEXTAUTH_URL = $site
    $env:NEXTAUTH_SECRET = $secrets[1]
    $marker = '.next\venue-api.txt'
    $built = if (Test-Path $marker) { Get-Content $marker -Raw } else { '' }
    if ($built.Trim() -ne $api) {
        Write-Host 'Building the site for this address (a few minutes, once)...'
        pnpm build
        if ($LASTEXITCODE -ne 0) { throw 'The site did not build.' }
        Set-Content -Path $marker -Value $api
    }
    pnpm start -p 3005 -H 0.0.0.0
} finally {
    Pop-Location
}
