param(
    [string]$DbPath = $env:LP_DB_PATH,
    [string]$BackupDir = "backups",
    [string]$LogDir = "logs",
    [int]$RetentionDays = 30
)

$ErrorActionPreference = "Stop"

function Write-Log {
    param([string]$Message)
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$stamp] $Message"
    Write-Output $line
    Add-Content -LiteralPath $script:LogPath -Value $line
}

if ([string]::IsNullOrWhiteSpace($DbPath)) {
    $DbPath = "data\loading_planner.db"
}

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$ResolvedDbPath = if ([System.IO.Path]::IsPathRooted($DbPath)) { $DbPath } else { Join-Path $RepoRoot $DbPath }
$ResolvedBackupDir = if ([System.IO.Path]::IsPathRooted($BackupDir)) { $BackupDir } else { Join-Path $RepoRoot $BackupDir }
$ResolvedLogDir = if ([System.IO.Path]::IsPathRooted($LogDir)) { $LogDir } else { Join-Path $RepoRoot $LogDir }

New-Item -ItemType Directory -Force -Path $ResolvedBackupDir | Out-Null
New-Item -ItemType Directory -Force -Path $ResolvedLogDir | Out-Null

$script:LogPath = Join-Path $ResolvedLogDir "backup_db.log"

if (-not (Test-Path -LiteralPath $ResolvedDbPath)) {
    Write-Log "ERROR database not found: $ResolvedDbPath"
    exit 1
}

$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$BackupPath = Join-Path $ResolvedBackupDir "loading_planner_$timestamp.db"

Write-Log "Starting backup from $ResolvedDbPath"
Copy-Item -LiteralPath $ResolvedDbPath -Destination $BackupPath -Force

$backupItem = Get-Item -LiteralPath $BackupPath
if ($backupItem.Length -le 0) {
    Write-Log "ERROR backup file is empty: $BackupPath"
    exit 1
}

Write-Log "Backup created: $BackupPath ($($backupItem.Length) bytes)"

if ($RetentionDays -gt 0) {
    $cutoff = (Get-Date).AddDays(-$RetentionDays)
    Get-ChildItem -LiteralPath $ResolvedBackupDir -Filter "loading_planner_*.db" |
        Where-Object { $_.LastWriteTime -lt $cutoff } |
        ForEach-Object {
            Write-Log "Removing old backup: $($_.FullName)"
            Remove-Item -LiteralPath $_.FullName -Force
        }
}

Write-Log "Backup completed successfully"
