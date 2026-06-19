# Quebec Deployment Checklist

This checklist is for deploying LoadingPlanner AI for operations in Quebec. It is not legal advice and does not certify compliance.

## Technical Readiness

- Run behind HTTPS.
- Set `LP_BOOTSTRAP_ADMIN_PASSWORD` before first startup.
- Keep `LP_ALLOW_INSECURE_DEFAULT_ADMIN=0`.
- Mount `LP_DB_PATH` on encrypted persistent storage.
- Back up the SQLite database on a schedule that matches business recovery needs.
- Restrict access to administrators, dispatchers, and warehouse operators.
- Review server logs to ensure passwords, PINs, and uploaded inventory contents are not logged.
- Keep dependencies patched and rerun tests before deployment.

## Privacy Readiness

Quebec private-sector deployments should be reviewed against Quebec privacy obligations, including Law 25 updates to the private-sector privacy regime. At minimum, the deployment owner should document:

- The person responsible for personal information.
- What personal information is collected, including usernames, operator names, operator IDs, load history, and operational timestamps.
- Why each field is necessary.
- Who can access the data.
- Retention periods for users, operators, loading history, and imported inventory files.
- A confidentiality incident process.
- A process for access and correction requests.
- Whether data or backups leave Quebec, and the assessment/contractual controls for that transfer.

Official starting points:

- Commission d'acces a l'information du Quebec: https://www.cai.gouv.qc.ca/
- Quebec legislation portal: https://www.legisquebec.gouv.qc.ca/
- Private-sector personal information law reference: https://www.legisquebec.gouv.qc.ca/en/document/cs/P-39.1
- Law 25 reference: https://www.legisquebec.gouv.qc.ca/en/document/annualstatutes/2021/25

## Safety Readiness

The optimizer only validates the constraints implemented in code and entered through equipment/inventory data. Before operational use:

- Approve equipment profiles with actual internal dimensions, payload limits, and door openings.
- Provide written company rules for stacking, blocking, bracing, straps, airbags, chocks, axle/floor limits, and prohibited placements.
- Have a qualified logistics/safety person review generated sheets before removing manual review.
- Keep the "pending review" workflow enabled for dispatcher approval.
- Do not describe plans as legally compliant unless the exact legal/company rule set is encoded and independently reviewed.

## Go-Live Steps

1. Create a production database backup location.
2. Set environment variables from `.env.example` with production values.
3. Start the app behind HTTPS.
4. Log in with the bootstrap admin.
5. Create named admin/dispatcher accounts.
6. Rotate or remove the bootstrap password from the runtime environment.
7. Create operator accounts and PINs.
8. Import a small known inventory sample.
9. Generate one plan and verify pending review, reservation, operator load, and history.
10. Confirm backup restore works before using live inventory.

## Production Limits

SQLite is acceptable for a small single-site deployment. For multi-site, high-concurrency, or audited enterprise deployments, migrate to Postgres and add centralized logs, monitoring, and database-level backups.
