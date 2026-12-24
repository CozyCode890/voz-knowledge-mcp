# Run the remote connector in the background, now and at every sign-in to Windows.
# Usage: scripts\install-connector.ps1 -PublicUrl https://voz.example.com
# Remove: Stop-ScheduledTask VozMCP-Connector; Unregister-ScheduledTask VozMCP-Connector
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^https://[^/\s"]+/?$')][string]$PublicUrl,
    [ValidateRange(1024, 65535)][int]$Port = 8788,
    [string]$TaskName = 'VozMCP-Connector'
)
$ErrorActionPreference = 'Stop'

$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.venv\Scripts\pythonw.exe' # No console window.
if (-not (Test-Path $python)) { throw "Create the virtual environment first: $python not found." }
$dataDir = if ($env:VOZ_DATA_DIR) { $env:VOZ_DATA_DIR } else { Join-Path $env:USERPROFILE '.voz-mcp' }
$saved = 'User', 'Machine' | ForEach-Object { [Environment]::GetEnvironmentVariable('VOZ_DATA_DIR', $_) }
if ($env:VOZ_DATA_DIR -and $env:VOZ_DATA_DIR -notin $saved) {
    throw 'VOZ_DATA_DIR is set only in this window, and the background task would not see it. Save it with setx, then open a new window.'
}
if (-not (Test-Path (Join-Path $dataDir 'password.json'))) {
    throw 'Choose a password first: .venv\Scripts\python -m voz_knowledge_mcp.remote --set-password'
}

# The archive and reports are read from the task's folder, so moving the connector to another copy of the project leaves them behind.
$current = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$oldProject = if ($current) { @($current.Actions)[0].WorkingDirectory }
if ($oldProject -and -not $env:VOZ_ARCHIVE_DIR -and -not $env:VOZ_ARCHIVE_DB -and
    (Test-Path (Join-Path $oldProject 'archive\voz_archive.sqlite')) -and -not (Test-Path (Join-Path $project 'archive\voz_archive.sqlite'))) {
    throw "The connector now runs from $oldProject and keeps its archive there. Copy the archive and reports folders to $project first."
}

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$task = @{
    TaskName  = $TaskName
    Action    = New-ScheduledTaskAction -Execute $python -Argument "-m voz_knowledge_mcp.remote --public-url $PublicUrl --port $Port" -WorkingDirectory $project
    Trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
    Principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    Settings  = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
}
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $TaskName }
foreach ($attempt in 1..20) {
    $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if (-not $listener) { break }
    Start-Sleep -Milliseconds 500
}
if ($listener) { throw "Port $Port is used by another program (process $($listener[0].OwningProcess)). Stop it or pass another -Port." }
$null = Register-ScheduledTask @task -Force
Start-ScheduledTask -TaskName $TaskName

foreach ($attempt in 1..20) {
    Start-Sleep -Milliseconds 500
    # Without a token the right answer is 401.
    $status = try { (Invoke-WebRequest "http://127.0.0.1:$Port/mcp" -UseBasicParsing).StatusCode } catch { [int]$_.Exception.Response.StatusCode }
    if ($status -eq 401) { Write-Output "$TaskName is running on http://127.0.0.1:$Port. Point the tunnel for $PublicUrl there."; exit 0 }
}
throw "The server did not start. See $dataDir\server.log"
