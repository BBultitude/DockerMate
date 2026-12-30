# DockerMate - Project Status

**Last Updated:** December 30, 2026
**Version:** v1.0.0
**Design authority:** [DESIGN-v3.md](DESIGN-v3.md) (v1 and v2 are history)
**Phase:** v3 rewrite complete and verified; first GHCR release pending

---

## Summary

DockerMate is a Portainer replacement for a home lab that teaches the CLI: every action shows the `docker` command it runs, and management stays simple. After the February 2026 RC2, the project was reworked as v3: the CLI is the spine, Docker is the source of truth (SQLite only keeps users, sessions, notes, IP reservations, update history and health history), stacks run the real `docker compose`, and every route needs a login.

Since then the dependencies and Python were brought up to date (Python 3.15, all packages latest, `pip-audit` clean), a GitHub-to-GHCR image pipeline was added, and stacks can now be imported from Portainer or an older host, or adopted from running containers, without breaking on rebuilds.

---

## Milestones

| Phase | What | Status |
|---|---|---|
| Sprints 1-5, polish, RC1, RC2 (Jan-Feb 2026) | Auth, containers, images, networks, volumes, stacks, health, offline assets, Pi testing | Done (details: [archive](docs/archive/PROJECT_STATUS-sprints.md)) |
| v3 Phase 1 | Security and ops fixes (login crash, timeouts, shared recreate logic, secret key, HTTPS start) | Done |
| v3 Phase 2 | CLI spine: `backend/cli.py` (29 operations), `POST /api/cli/preview`, command strip and confirm dialog | Done |
| v3 Phase 3 | gunicorn (1 worker, threads); live-Docker networks (IPAM, fixed IPs), volumes (backup/restore), images (update notes), containers (protected `prod`), stacks (real `docker compose`) | Done |
| v3 Phase 4 | Alembic migration drops the mirror tables, backing the database up first | Done |
| Dependencies | Python 3.15 (`python:3.15-slim-trixie`), all runtime dependencies at latest, bcrypt 5 fix, requirements split into runtime and dev | Done |
| Stack migration | Import with `.env` and pre-deploy report; Adopt from a running project; verified that rebuilds keep stacks | Done |
| Pipeline | CI (pytest, pip-audit), image workflow (Trivy gate, amd64+arm64 push to GHCR), Dependabot | Written, not yet run on GitHub |
| Phone UI | Every page has a phone layout; shared dialog handling (UI-012) | Done |
| Release | Tag `v1.0.0` (publishes `:1.0.0` and `:latest`) | After the Pi test |

---

## What works now

- **Containers:** create, start/stop/restart, delete, update, retag, rollback (via the saved image ID), reconfigure, import external containers. `prod` containers are protected: the API needs `?confirm=<name>` and the UI asks you to type it. Container-count limit from the hardware profile; port conflicts checked live.
- **Images:** pull, tag, delete; update detection by registry digest, checked 2 minutes after start and every 6 hours.
- **Networks:** live list, create with a subnet, connect with a fixed IP, named IP reservations with next-free-IP, adopt/release, topology view.
- **Volumes:** live list with sizes, create, prune (managed only), backup and restore to `exports/`.
- **Stacks:** a stack is `stacks/<name>/docker-compose.yml` (+ `.env`). Create validates with `docker compose config`; deploy/start/stop/logs/down run the real compose commands; delete keeps bind-mounted data. Import a compose file and `.env` (a report lists what will differ), or Adopt a running project.
- **Health:** health page and dashboard card (containers, images, networks, volumes, DockerMate, Docker and database), CPU/memory/disk history.
- **CLI strip:** short, full and script modes; last 20 commands; Copy; confirm dialog for destructive actions.
- **Converter:** Docker run command to compose YAML.
- **Security:** always HTTPS (self-signed, regenerated before expiry or when host IPs change), global login guard (open: `/api/auth/*`, `/api/health`), CSRF on every mutation, rate limits (login 5 failures per 15 minutes, mutations 30 per minute, deploy 10 per minute), bcrypt, `manage.py reset-password`.
- **Offline:** all JavaScript and CSS are vendored (about 700 KB).

---

## Verification (Dec 2026)

| Check | Result |
|---|---|
| Unit tests | 440 passed (Python 3.15, latest dependencies) |
| Coverage | 62% of `backend/` (`app.py` is not measured) |
| `pip-audit -r requirements.txt` | No known vulnerabilities |
| Trivy (CRITICAL, fixable) on the built image | Clean |
| Image build | Starts healthy; migrations apply to a fresh database on SQLAlchemy 2.1; compose 5.8.1 is in the image |
| Real-Docker stack test | Import of an original compose file kept the same container ID; Adopt recreated the container and kept its named volume; a fresh DockerMate on the same `stacks/` and `data/` redeployed both stacks without recreating containers |
| Browser review | Every page loads without JavaScript errors; findings are listed in [ISSUES.md](ISSUES.md) |

Not yet checked: the GitHub workflows themselves (setup-python on 3.15, the arm64 QEMU build) and the arm64 and armv7 images at runtime.

---

## Known limits

- The Docker socket gives DockerMate root-equivalent control of the host. Keep it on a trusted network and never expose it to the internet.
- Single user; no roles.
- Annotations (environment tag set after creation, adopted flag, stack description) live in `data/dockermate.db`. Back it up, or use `manage.py export-notes`.
- Adopt rebuilds a compose file from live containers and is lossy (healthchecks, depends_on, devices, logging). Use the original file when you have it.
- Relative `./` bind mounts in an imported compose file resolve inside `stacks/<name>/`, not where the old tool kept them.
- Open defects and polish items: [ISSUES.md](ISSUES.md). Backlog: [Improvements.md](Improvements.md).

---

## Next steps

1. Merge, then run the Image workflow once and fix anything it finds (Improvements OPS-003).
2. Test on the Raspberry Pi, including the phone layout on a real phone.
3. Tag `v1.0.0` to publish the first image (OPS-001). From then on the install docs pin `:X.Y.Z`.
4. Raspberry Pi healthcheck defaults (OPS-004 / DEPLOY-002).
5. Decide whether to keep health history charts (DEBT-B).

### Release criteria for 1.0.0
- The image is published and has run for a week on the Pi without a manual restart.
- ISSUES.md has no Medium items left that affect daily use (DEPLOY-002).
- README install steps verified on a clean machine.

---

## Documents

| File | Purpose |
|---|---|
| [README.md](README.md) | Overview, install, security, migration from Portainer |
| [DESIGN-v3.md](DESIGN-v3.md) | Active design |
| [DOCKER_COMPOSE_GUIDE.md](DOCKER_COMPOSE_GUIDE.md) | Running, developing and stacks with compose |
| [ISSUES.md](ISSUES.md) | Open defects |
| [Improvements.md](Improvements.md) | Backlog |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to contribute |
| [docs/STORAGE_CONFIGURATION.md](docs/STORAGE_CONFIGURATION.md) | Data paths and environment variables |
| [docs/archive/](docs/archive/) | Feb 2026 sprint, issue and improvement history |
