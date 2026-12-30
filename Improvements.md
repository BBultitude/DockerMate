# Improvements.md

## PURPOSE
Live backlog of planned improvements for DockerMate, aligned with [DESIGN-v3.md](DESIGN-v3.md). Open defects are in [ISSUES.md](ISSUES.md). The long Feb 2026 history (sprint narratives, decision log, completed-item write-ups, superseded v2 items) is in [docs/archive/Improvements-history.md](docs/archive/Improvements-history.md).

**Version:** v1.0.0 | **Last reviewed:** December 30, 2026

## CATEGORIES
- **FEAT**: new functionality
- **FIX**: bug fixes
- **REF**: code improvements without behaviour change
- **SEC**: security
- **DEBT**: technical debt and architecture
- **OPS**: build, release and operations

Priority: High / Medium / Low. Effort is a rough guess.

---

## OPEN

### FEAT
| ID | Item | Priority | Notes |
|---|---|---|---|
| FEAT-014 | Unused image detection and auto-prune | Medium | Image removal exists; no "unused for N days" detection or scheduled prune. |
| FEAT-015 | Tag drift detection (dangling images after a pull) | Medium | Health page counts dangling images; no per-tag tracking. |
| FEAT-016 | Guided subnet picker for network create | Medium | Subnet is a text field today. Radio buttons plus a CIDR builder would stop /16 accidents (see also ISSUES UI-015). |
| FEAT-018 | Detailed network IP allocation view | Medium | IP chooser and next-free-IP exist (v3 section 6); a full per-network allocation table does not. |
| FEAT-006 | Container templates | Medium | Save a container config and create from it. The Docker run to Compose converter covers part of this. |
| FEAT-008 | Scheduled auto-prune of deleted containers' leftovers | Low | Only if FEAT-014 is built. |
| FEAT-009 | Export deleted containers | Low | Superseded in part by `manage.py export-notes` and the CLI script mode. |
| FEAT-010 | WebSocket live updates | Low | Polling every 10 s is fine for a home lab. Revisit if load becomes a problem. |
| FEAT-C | Import stacks straight from a Portainer data folder | Medium | Today you paste or upload a compose file. A read-only mount of Portainer's `compose/<id>/` folders could list every stack for one-click import. |
| FEAT-D | Move secrets out of adopted drafts into `.env` | Low | See ISSUES STACK-002. |
| FEAT-E | Rewrite relative binds on import | Low | See ISSUES STACK-003. |
| FEAT-A | Root-owned backup archives | Low | See ISSUES VOL-001. Run the helper with `--user`. |
| FEAT-B | Built Tailwind stylesheet (Tailwind CLI) | Low | Removes the console warning and the runtime compile. Keep offline support: the built file stays vendored. |

### SEC
| ID | Item | Priority | Notes |
|---|---|---|---|
| SEC-002 | Tighten the Content Security Policy | Medium | A CSP is sent (`app.py`), but it still allows `unsafe-inline`, `unsafe-eval` (Alpine.js) and the CDN hosts, although every asset is vendored locally. Drop the CDN hosts now; the rest needs the Alpine CSP build. |
| SEC-004 | Audit log | Medium | Who did what and when. The CLI strip shows the last 20 commands in the browser only. |
| SEC-005 | Docker socket hardening | Medium | Socket proxy (read/write allow-list) in front of `docker.sock`, documented as an optional setup. Today DockerMate has root-equivalent control (stated in README and DESIGN-v3 section 9). |

### DEBT / REF
| ID | Item | Priority | Notes |
|---|---|---|---|
| DEBT-001 | Test coverage gaps | Medium | `backend/` is at 60% (Dec 2026, 415 tests); `app.py` is not measured. Per project preference, add tests when touching risky code, not as a coverage drive. |
| DEBT-002 | Error handling consistency | Medium | See ISSUES CODE-001 and ERROR-001/002. |
| DEBT-B | Decide the future of health history | Low | `health_metrics` and `container_health` are the only time series left. If the charts are not used, drop them and the metrics worker. |
| DEBT-C | Modal component (dialog semantics, Escape, focus) | Medium | One shared fix for ISSUES UI-012. |
| REF-002 | Extract validation logic from `backend/api/containers.py` | Low | |
| DEBT-004 / 005 | Frontend state management; configuration management | Low | Revisit only if pages grow further. |

### OPS (new)
| ID | Item | Priority | Notes |
|---|---|---|---|
| OPS-001 | First image release | High | Merge to `master`, then `git tag v1.0.0 && git push origin v1.0.0`. The Image workflow publishes `ghcr.io/bbultitude/dockermate:1.0.0` and moves `:latest` (pre-release tags such as `-rc1` never move it). After that the install docs pin `:X.Y.Z`: bump `VERSION` and the docs together for each release. Set the GHCR package to Public if others should pull without logging in. |
| OPS-002 | Watch Python 3.15 and dependency updates | Medium | The image is on `python:3.15-slim-trixie`. Dependabot raises pip, Actions and base-image updates weekly; a new dependency without a 3.15 wheel (and no compiler in the image) will fail the build. Fix: pin back one version or add a build stage. |
| OPS-003 | Run the GitHub workflows once and fix anything they find | High | Setup-python on 3.15, the arm64 QEMU build and the Trivy gate have only been tried locally (Trivy on amd64). |
| OPS-004 | Slower healthcheck defaults for Raspberry Pi | Medium | See ISSUES DEPLOY-002. |

---

## DONE (shipped, kept short)

| ID | Item | Shipped |
|---|---|---|
| FEAT-001 | Container filtering (status, environment, image, managed/external) | Feb 2026 |
| FEAT-002 / 011 | Container health monitoring and post-creation health polling | Feb 2026 |
| FEAT-003 | Bulk container operations | Feb 2026 |
| FEAT-004 | Container logs viewer | Feb 2026 |
| FEAT-005 | Docker Compose support: now real `docker compose` (v3 section 8) | RC3 |
| FEAT-007 | Backup and restore for volumes (alpine helper to `exports/`) | RC3 |
| FEAT-012 | Import/adopt unmanaged containers | Feb 2026, reworked in v3 |
| FEAT-013 | Retag and redeploy | Feb 2026 |
| FEAT-017 | Adopt/release non-DockerMate networks | Feb 2026, reworked in v3 |
| FEAT-019 | Full health page and dashboard health card | Feb 2026 |
| FEAT-020 | Bulk import resources (Settings page) | Feb 2026 |
| FEAT-021 / 022 | Container command field; multi-registry notes | RC2 |
| FEAT-F | **Stack import and adopt**: create/import a stack with its `.env` and a pre-deploy report (relative binds, build contexts, missing external networks/volumes, unset variables, existing containers that will be adopted); Adopt button drafts a compose file from a running project | RC3 |
| FIX-001 / 002 | Database init tests; password reset CLI (`manage.py reset-password --temp`) | Feb 2026 |
| SEC-001 / 003 | Rate limiting; CSRF protection | Feb 2026 |
| SEC-006 | bcrypt 5 compatibility (72-byte cut); latest dependencies; `pip-audit` clean | RC3 |
| DEBT-003 | Database migration strategy (Alembic runs in the entrypoint; v3 migration backs up the database first) | RC3 |
| DEBT-006 / 007 | Alpine.js everywhere; shared navigation component | Feb 2026 |
| v3 | CLI spine (29 operations, preview endpoint, command strip), Docker as the source of truth (annotations table), IPAM with named ranges and fixed IPs, protected `prod` containers, gunicorn, global login guard, mirror tables dropped | RC3 |

## SUPERSEDED BY v3 (not planned)
Anything that mirrored Docker in SQLite (container/network/volume/image/stack tables, `/sync`, entrypoint recovery sync), the host-environment safety matrix and more than three environment tags, Let's Encrypt and custom certificates, hand-written CLI panels, "perimeter" security with an open API. See DESIGN-v3.md sections 2 and 10.

---

## NOTES

- **Prioritisation:** security and data safety first, then home-lab usability, then polish.
- **Not accepted** (README): enterprise features (LDAP, SAML, RBAC, multi-user), dependencies that break offline use, features that do not work on a Raspberry Pi.
- **Ownership:** this file was last edited directly (Dec 2026) at the project owner's request; earlier it was maintained in Claude Projects, so re-sync there if you keep both.
- **Housekeeping for the process docs** (not edited here): `CLAUDE.md` and `Handoff.md` scan for `Design-v*.md`, but the files are named `DESIGN-v*.md`; on a case-sensitive filesystem the session-start scan finds nothing. Change the pattern to `DESIGN-v*.md`.
- **Version history before 1.0.0** is in [docs/archive/Improvements-history.md](docs/archive/Improvements-history.md).
