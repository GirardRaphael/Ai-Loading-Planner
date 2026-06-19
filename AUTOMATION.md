# Automation Guide

This guide explains how to automate backups, inventory updates, and validation for LoadingPlanner AI.

## Runtime Folders

- `incoming_inventory/` - place the latest inventory export here.
- `backups/` - generated database backups.
- `logs/` - automation job logs.

The folders are tracked with `.gitkeep` files, but generated business data inside them is ignored by Git.

## Backup Job

Run a database backup manually:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\backup_db.ps1
```

Useful options:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\backup_db.ps1 `
  -DbPath "data\loading_planner.db" `
  -BackupDir "backups" `
  -LogDir "logs" `
  -RetentionDays 30
```

The backup script creates timestamped files such as:

```text
backups/loading_planner_20260619_230000.db
```

## Inventory Import Job

Place the latest `.xls` or `.txt` inventory export in `incoming_inventory/`, then run:

```powershell
.\.venv\Scripts\python.exe scripts\import_inventory_job.py
```

The import job:

- selects the newest supported file in `incoming_inventory/`;
- creates a pre-import SQLite backup;
- parses inventory using the existing application parsers;
- replaces current inventory records;
- preserves loaded-container history;
- logs warnings if incoming inventory contains roll IDs already loaded.

For stricter control, fail the import if already-loaded roll IDs appear:

```powershell
.\.venv\Scripts\python.exe scripts\import_inventory_job.py --fail-on-loaded-conflict
```

Run against an explicit file:

```powershell
.\.venv\Scripts\python.exe scripts\import_inventory_job.py --file "incoming_inventory\inventory_export_latest.xls"
```

## Validation Job

Run validation after each automated import:

```powershell
.\.venv\Scripts\python.exe scripts\validate_inventory_job.py
```

Strict mode fails on suspicious weight or dimension values:

```powershell
.\.venv\Scripts\python.exe scripts\validate_inventory_job.py --strict
```

## Recommended Daily Schedule

Use Windows Task Scheduler or your server scheduler:

```text
02:00 - Backup database
02:10 - Import latest inventory export
02:15 - Validate inventory
02:20 - Review logs or send alert if a job failed
```

## Windows Task Scheduler Examples

Create a nightly backup task:

```powershell
schtasks /Create /TN "LoadingPlanner Nightly Backup" /SC DAILY /ST 02:00 /TR "powershell -ExecutionPolicy Bypass -File C:\Path\To\Loading_Planner_Ai\scripts\backup_db.ps1" /F
```

Create a nightly inventory import task:

```powershell
schtasks /Create /TN "LoadingPlanner Inventory Import" /SC DAILY /ST 02:10 /TR "C:\Path\To\Loading_Planner_Ai\.venv\Scripts\python.exe C:\Path\To\Loading_Planner_Ai\scripts\import_inventory_job.py" /F
```

Create a nightly validation task:

```powershell
schtasks /Create /TN "LoadingPlanner Inventory Validation" /SC DAILY /ST 02:15 /TR "C:\Path\To\Loading_Planner_Ai\.venv\Scripts\python.exe C:\Path\To\Loading_Planner_Ai\scripts\validate_inventory_job.py" /F
```

Replace `C:\Path\To\Loading_Planner_Ai` with the real install path.

## Restore Procedure

1. Stop the app.
2. Copy the latest known-good backup over `data/loading_planner.db`.
3. Start the app.
4. Log in and confirm inventory, ready plans, and loaded history.

PowerShell example:

```powershell
Copy-Item -LiteralPath "backups\loading_planner_YYYYMMDD_HHMMSS.db" -Destination "data\loading_planner.db" -Force
```

## Operating Rules

- Never store inventory exports or backups in Git.
- Keep backups outside the app server if possible.
- Test restore at least monthly.
- Review `logs/import_inventory_job.log` after any failed import.
- If a bad inventory file is imported, restore the pre-import backup created by the import job.
