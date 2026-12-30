# DockerMate - Issues Tracker

**Version:** v1.0.0-RC3
**Last Updated:** December 30, 2026
**Status:** No blockers for 1.0.0. Open items are minor polish and hardening.

This file lists what is **open**. Backlog ideas live in [Improvements.md](Improvements.md). The full history (Feb 2026 and earlier, including everything resolved or made obsolete by the v3 rewrite) is in [docs/archive/ISSUES-history.md](docs/archive/ISSUES-history.md).

Design authority is [DESIGN-v3.md](DESIGN-v3.md).

---

## Open

### Deployment

#### DEPLOY-002: Health checks too aggressive for Raspberry Pi with USB storage
**Priority:** Medium | **Where:** `Dockerfile` and `docker-compose.yml` healthcheck (`interval 30s`, `timeout 10s`)
After a week on a Pi with the database on USB storage the container was marked unhealthy, although the app worked. Slow I/O pushes `/api/health` past the 10 s timeout.
**Workaround:** In your compose file raise the timeout and interval:
```yaml
healthcheck:
  test: ["CMD", "curl", "-fk", "https://localhost:5000/api/health"]
  interval: 60s
  timeout: 30s
  retries: 5
  start_period: 90s
```
**Fix idea:** Ship these slower defaults, or document them in the Pi guide.

### UI and accessibility

#### UI-017: Phone UI (in progress, phased)
**Priority:** Medium | **Where:** `frontend/templates/*`, spec in `DESIGN.md`
Phase 0 (done): shared shell. Below 1024 px a top bar (page title, health dot) and bottom tab bar (Home, Containers, Stacks, Images, More) replace the 1241 px wide navbar; below 768 px every modal is a bottom sheet; 16 px inputs; command strip and bottom toasts sit above the tab bar. Desktop is unchanged.
Phase 1 (done): Containers (status chips incl. Updates, search + Filters sheet, card with Start/Stop/Restart/Update and a ⋯ actions sheet, full-screen Details/Logs/Create/Reconfigure, bulk select desktop-only), Dashboard (health first, Updates tile, counts with View all), Stacks (primary action full width, 44 px row, sheets full screen), Health (warnings before charts, resource cards). Phase 2 (next): Images, Volumes, Networks, Converter, Settings, Login/Setup.
Known still wide on phones until Phase 2: Networks (566 px) and Images with long names. P2 from the Phase 1 pass: Health shows every healthy domain as a full card (could collapse to one line); sheets do not trap focus (UI-012); small checkboxes in forms rely on their labels for a big tap target.

#### UI-012: Modals have no dialog semantics, Escape or focus handling
**Priority:** Medium | **Where:** all modals in `frontend/templates/*.html` (the CLI confirm dialog in `base.html` is the only one that is correct)
No `role="dialog"` / `aria-modal`, Escape does not close them, focus stays on the opener, and Tab can reach the page behind. Found in the Dec 2026 design review.
**Fix idea:** One shared Alpine helper or component for modals (role, Escape, focus in and out, focus trap). One fix for every page.

#### UI-013: Dashboard shows zeros and a green "Healthy" for about two seconds
**Priority:** Low | **Where:** `frontend/templates/dashboard.html`
Before the first load completes the cards show `0` and "Healthy". It looks like real data, then jumps.
**Fix idea:** Show a skeleton or "Loading..." until the first response.

#### UI-014: Health page charts are blank when there is no history
**Priority:** Low | **Where:** `frontend/templates/health.html`
The CPU, memory and disk charts render as empty boxes on a fresh install.
**Fix idea:** Show "No data yet (collecting every 60 s)".

#### UI-015: Health page flags compose default networks as "oversized"
**Priority:** Low | **Where:** `backend/api/system.py` (networks check)
`<project>_default` networks (a /16 by Docker default) trigger an "oversized network" warning the user cannot act on.
**Fix idea:** Skip networks created by compose (label `com.docker.compose.network`).

#### UI-016: Small polish items
**Priority:** Low
- "1 containers" is not pluralised (stacks page, external projects).
- File inputs and scrollbars use the light browser theme inside dark modals.
- The `/containers` tab title is just "DockerMate".
- The browser console warns "cdn.tailwindcss.com should not be used in production" because `static/vendor/tailwind.js` compiles in the browser. See FEAT-B in Improvements.md.

### Security scan (CodeQL)

#### SEC-010: CodeQL alerts, December 2026 (fixed in code; some to dismiss in GitHub)
**Priority:** Medium | **Where:** `backend/services/stack_manager.py`, `backend/api/*`, self-tests in `backend/auth/password_manager.py`, `backend/models/user.py`
- **Path alerts (#121-#126, #128, #129, #139-#145):** `StackManager._dir()` is now the one place a stack name becomes a path (name pattern plus `realpath` inside the stacks folder), and `_inside()` does the same for files a compose file names (`env_file`). Tests: `test_a_stack_name_can_never_point_outside_the_stacks_folder`, `test_an_env_file_outside_the_stack_folder_is_never_written`.
- **Clear-text logging (#134-#138):** the `__main__` self-tests no longer print passwords or hashes. **#133 (`manage.py`, temporary password) is intentional**: dismiss as "won't fix: one-time display on the admin's own terminal, never logged or stored".
- **Exception exposure:** every `except Exception` handler now returns `UNEXPECTED_ERROR` (`backend/api/errors.py`) and logs the detail; the health-check failure text no longer includes the exception (this should also close #102). That covers 52 alerts. The other 67 return the text of DockerMate's own errors (`ValidationError`, `*NotFoundError`, `ContainerOperationError`, `DockerConnectionError`, ...) on purpose, because the UI shows it. Dismiss as "false positive: authored user-facing message, not a stack trace":
  containers #8,#9,#11,#13,#14,#16,#17,#19,#20,#21,#23,#24,#25,#27,#28,#29,#31,#32,#33,#35,#36,#37,#39,#41,#42,#44,#45,#47,#48,#50,#51,#52,#57,#58,#59 · converter #2,#3 · cli #1 · images #61-#69 · stacks #95-#98 · volumes #105-#120.
  After the first re-scan these were also reported and are the same kind (dismiss, same reason): converter #5, #6 (conversion errors about the pasted `docker run` command), networks #71, #72, #80, #81, #84, #85, #87, #88, #92, #93 (`Docker error: ...` text from the daemon, e.g. "network has active endpoints", which the UI shows). #146 (self-test print of a password strength result) was fixed by printing only pass/fail.
  Known limit: `DockerConnectionError` text can include Docker daemon wording (not paths or traces). Re-check after the next CodeQL scan; alert numbers refer to the scan before this change.

### Stacks

#### STACK-002: An adopted draft writes environment secrets into the compose file in clear text
**Priority:** Low | **Where:** `StackManager.draft_from_project` (`backend/services/stack_manager.py`)
Adopting a running project rebuilds a compose file from its containers, so passwords in environment variables land in `stacks/<name>/docker-compose.yml`. The UI warns about this, and the file is in your own `stacks/` folder, but it is easy to forget.
**Fix idea:** Offer to move secret-looking keys (`*PASS*`, `*SECRET*`, `*TOKEN*`, `*KEY*`) into the stack's `.env` and reference them as `${VAR}`.

#### STACK-003: Relative bind mounts from imported stacks point at the wrong place
**Priority:** Low (warned, not fixed) | **Where:** `StackManager._preflight`
A Portainer or old-host stack that used `./data:/data` now resolves `./data` inside `stacks/<name>/`. Import warns about it, but the user has to copy the data or edit the path.
**Fix idea:** Optional "rewrite relative binds to this absolute path" helper in the import dialog.

### Volumes

#### VOL-001: Backup archives are owned by root
**Priority:** Low | **Where:** `backend/services/volume_manager.py`
Volume backups are written by a helper container running as root, so moving or deleting them from `exports/` needs `sudo`.
**Fix idea:** Run the helper with `--user` set to the owner of `exports/`.

### Authentication

#### AUTH-001: Password rules are not fully NIST SP 800-63B
**Priority:** Low | **Where:** `backend/auth/password_manager.py` (`validate_password_strength`)
Rules require 12+ characters with upper, lower and digit and reject common patterns. NIST prefers length and a breached-password check over composition rules.
**Fix idea:** Keep it as is for a single-user home lab, or drop the composition rule and raise the minimum length.

### Code quality (unverified or low value)

These came from the Feb 2026 audit and were not re-proven this round. They stay open until someone checks them.

| ID | Where | Note |
|---|---|---|
| CODE-001 | `backend/auth/middleware.py`, API routes | About 140 `except Exception` blocks. Most are request-boundary handlers that return JSON errors; narrow them where a specific error is expected. |
| CODE-002 | `backend/api/containers.py` volume validation | Checks structure, not that the host path exists. Docker creates missing bind paths as root-owned directories. |
| ERROR-001 / 002 | `backend/api/*.py` | Error JSON is mostly `{success, error, error_type}` but a few handlers omit `error_type`. |
| CODE-003 / API-002 | `backend/api/containers.py`, `containers.html` | The UI defaults the restart policy to `unless-stopped` but the API and `container_manager` default to `no` when it is omitted. The UI converts memory MB to bytes; the API takes bytes. Both are consistent when the UI is used, and surprising for direct API callers. |
| CODE-005 / 006 | `backend/auth/password_manager.py`, API routes | Possibly unused imports; some functions lack return type hints. |
| CONFIG-002 | `config.py` `parse_duration` | Does not reject zero or negative durations. |
| API-004 / DOC-002 | `backend/api/containers.py` | Endpoints accept a name or an id; the docstrings are not consistent about it. |
| DB-004 | backend services | A few manual `db.close()` calls instead of context managers. |
| DOC-001 / DOC-003 / DOC-004 | docs | Request-body rules are not in docstrings; Alpine/Tailwind versions are only discoverable from `frontend/static/vendor`; hardware profile logic is spread over `config.py` and `backend/utils/hardware_detector.py`. |
| TEST-002 | `tests/integration/` | Empty. There are no end-to-end workflow tests (create, start, stop, delete) against a real Docker. Unit tests use mocks. |
| TEST-003 | unit tests | Docker SDK mocks do not mirror real behaviour in every detail. Real-Docker checks are done by hand. |
| PERF-002 | `frontend/templates/containers.html` | The list refreshes every 10 s even when the tab is hidden. |
| FRONTEND-004 | `frontend/templates/containers.html` | Create modal is capped at 90vh with no small-screen layout work. |

---

## Resolved in this release (RC3)

| ID | What |
|---|---|
| DEPLOY-001 | Manual restart after first-time setup: gunicorn now serves HTTPS from the first start, so no restart is needed. |
| DESIGN-001 | "API routes without authentication" was a v2 decision. Reversed: every route needs a login except `/api/auth/*` and `/api/health`. |
| DB-001 / 002 / 003 | Ports/env JSON storage and database path issues: the mirror tables were removed. Docker is the source of truth; the path comes from `Config.DATABASE_PATH`. |
| PERF-003 / PERF-004 | Hardware profile is detected live and cached in memory; port conflicts are checked against live Docker. |
| SECURITY-002 | CSP, X-Frame-Options and related headers are set in `app.py`. |
| TEST-001 | `tests/unit/test_database.py` passes (10 tests). |
| FRONTEND-003 / API-001 / API-003 / PERF-001 | Login checks `response.ok`; request bodies are parsed inside a guard (`get_json(force=True)` is wrapped, so bad JSON gives a 400); container health polling uses exponential backoff. |
| bcrypt 5 | Passwords over 72 bytes raised an error after the dependency bump. Both hashing and verifying now cut to 72 bytes, as bcrypt 4 did, so existing hashes still verify. |
| Stack details image | The details view showed an arbitrary tag; it now shows the image the container was created from. |
| Adopted containers | Adopting a project now marks its containers managed immediately. |
| Dependencies | Werkzeug and cryptography vulnerabilities cleared (`pip-audit` reports none). |
| VOL-002 | After the v3 migration every old volume showed MANAGED (the old table defaulted the flag on), so Prune Unused could delete volumes DockerMate never created. A follow-up migration clears those notes; prune also never touches volumes that carry a compose project label, and the card says which project owns an unused volume. Found on the Raspberry Pi. |
| IMG-002 | A dangling image showed `(was <none>:latest)`: only the tag was remembered. It now keeps `repo:tag`, falling back to the repository in Docker's `RepoDigests`, then to a container's configured image. |
| STACK-004 | "Validate YAML" rejected any file with a top-level `volumes:` or `networks:` (valid compose). It now checks against the real compose root keys. |
| STACK-005 | Importing a stack that uses `env_file:` (Portainer's `stack.env`), `secrets:` or `configs:` files failed, because compose ran with a host project path the container cannot see. Compose now runs in a short-lived helper container that sees the stacks folder at its real host path, and import saves the .env box as the referenced env file. Drafts also keep non-ASCII text readable, escape `$`, and leave out image labels. |
| VOL-003 | The Prune dialog's button stayed enabled with nothing to prune; it now reads "Nothing to prune" and is disabled. Volume size shows "0 B" for an empty volume and "Not measured" when Docker cannot work it out (both used to say "Unknown"). |
| IMG-003 | A dangling image could still show UPDATE AVAILABLE from an old note; untagged images never show it now. The Images page also says when a dangling image is still used by a container and points to Containers. |
| CONT-001 | A managed container built from `:latest` stayed on the old image after the tag moved on (for example after pulling it from the Images page), with no sign anywhere. The container list now compares the container's image with what its tag points to and shows NEWER IMAGE READY with the existing ⬆ Update button (it recreates the container). A registry-side update still shows UPDATE AVAILABLE. |
| VOL-004 | "Where is this data?" in the volume Details: host path with the `sudo ls -la` command, and a read-only **Look inside** (helper container, volume mounted `:ro`, no network) that lists size, file count, the top two folder levels, what the data looks like (PostgreSQL, MySQL/MariaDB, Redis, MongoDB, SQLite) and containers created at about the same time. Docker does not record which container last used a volume, so those are hints only. |

Earlier resolved items (Sprints 1-5, RC1, RC2) are in [docs/archive/ISSUES-history.md](docs/archive/ISSUES-history.md).

---

## How to use this file

1. Found a problem? Add it under **Open** with an ID, priority, where it is, and what it affects.
2. Fixed one? Move it to **Resolved** with the release, and delete its long description.
3. An idea rather than a defect? Put it in Improvements.md instead.

**Priorities:** Critical = does not run or loses data; High = significant function broken or a security hole; Medium = incomplete or buggy with a workaround; Low = cosmetic or nice to have.
