# Proposed Improvements (DRAFT for approval)

For you to merge into Improvements.md. Nothing here is approved or started. Written against DESIGN-v3.md.

## Housekeeping you need to do
- **CLAUDE.md and Handoff.md look for `Design-v*.md`, but the files are `DESIGN-v*.md`.** On a case-sensitive filesystem the session-start scan finds nothing. Change the pattern to `DESIGN-v*.md`.
- README and DESIGN-v2 still describe the old "perimeter" model (API open, UI protected). v3 protects every route except `/api/auth/*` and `/api/health`.
- Mark as done or superseded in Improvements.md: any item about the SQLite mirror, `/sync`, host environments, Let's Encrypt, or the static CLI panels.

## Proposed items

### FIX-A: Back up and restore annotations
**Priority:** Medium. **Effort:** 1-2 hours.
Environment tags and adopted flags changed after creation live only in SQLite. `manage.py export-notes` / `import-notes` (JSON) would let you carry them across a database reset without a full database backup.

### FIX-B: Health models create duplicate indexes
**Priority:** Low. **Effort:** 30 minutes.
`health_metric.py` and `container_health.py` declare indexes twice, so importing them in `init_db()` fails on `create_all`. Alembic creates those tables today, so nothing breaks, but the models should be fixed and imported in `init_db()`.

### DEBT-A: Remove the stack "Version" field
**Priority:** Low. **Effort:** 15 minutes.
Stack cards show "Version: N/A" (a compose-file version the new model does not have). Remove it from `stacks.html`.

### DEBT-B: Decide the future of health history
**Priority:** Low.
`health_metrics` and `container_health` are the only time series left. If the charts are not used, drop them and the metrics worker.

### FEAT-A: Backup archives owned by root
**Priority:** Low. **Effort:** 1 hour.
Volume backups written by the helper container are owned by root, so you need `sudo` to move them. Run the helper with `--user` matching the owner of `exports/`.

### FEAT-B: Ship vendored Tailwind
**Priority:** Low.
The browser console warns "cdn.tailwindcss.com should not be used in production" for the vendored `static/vendor/tailwind.js`, which compiles styles in the browser. A built stylesheet (Tailwind CLI) removes the warning and the runtime compile.
