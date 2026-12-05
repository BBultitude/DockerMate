# DockerMate - Design v3 (DRAFT for approval)

Supersedes DESIGN-v2.md once approved. Short on purpose: v2 stays as the long reference for anything not changed here.

## 1. Goal
A Portainer replacement for a home lab that **teaches the CLI**: every action shows the `docker` command it runs, and management stays simple (KISS).

## 2. What changed from v2

| v2 | v3 |
|---|---|
| UI first, CLI text in hand-written panels | **CLI is the spine**: one generator, one preview endpoint, one UI strip |
| SQLite mirrors Docker (containers, networks, volumes, images, stacks, host_config) | **Docker is the source of truth**; SQLite holds only our own data |
| Stacks re-implemented in Python | Stacks run the real `docker compose` |
| Host environment safety matrix, 5+ environment tags | One rule: `prod` containers are protected |
| Let's Encrypt and custom certificates | Dropped. Always HTTPS with a self-signed certificate (local network only) |
| Flask dev server | gunicorn, 1 worker (gthread) |
| API open, UI protected ("perimeter") | Every route needs a login except `/api/auth/*` and `/api/health` |

## 3. The CLI spine
- `backend/cli.py`: `commands(op, params, mode)` returns the command list. Pure functions, no Docker calls. Every value goes through `shlex.quote`.
- Modes: `short` (essential flags), `full` (one flag per line), `script` (`#!/bin/bash`, `set -e`).
- 29 operations across containers, images, networks, volumes and stacks. Update, retag, rollback and recreate return the same sequence the code runs (pull, stop, rename, run, rm).
- `POST /api/cli/preview {op, params, mode}` returns the commands (login required). For existing containers the preview is filled from the live container config.
- Stack commands come from `stack_argv()`, the same function the stack manager executes, so **shown = executed**.
- UI (`base.html`): Alpine store `cli`, a command strip with the last 20 commands (Copy, short/full/script), and a confirm dialog for destructive operations that shows the commands first.

## 4. Docker is the source of truth
Lists and state are read live from Docker on each request. SQLite keeps:

| Table | Purpose |
|---|---|
| `users`, `sessions` | login |
| `annotations(kind, name, key, value)` | our notes about Docker things, keyed by **name** so a recreate does not orphan them |
| `ip_reservations` | reserved IP ranges, keyed by network name |
| `update_history` | container update log, used by rollback (`old_image_id`) |
| `health_metrics`, `container_health` | health history (Docker keeps none) |

**Managed** means: created by DockerMate (immutable label `com.dockermate.managed=true`) or adopted by you (annotation). The label survives deleting the database. Annotations do not, so anything changed after creation (an environment tag, an adopted flag) is lost with the database and falls back to the creation-time label. Back up `data/dockermate.db`.

Image update status is stored as notes keyed by image ID and refreshed by the scheduler (first run 2 minutes after start, then every 6 hours). `GET /api/images/updates` only reads; `POST` runs a check.

Hardware (cores, RAM, Raspberry Pi) is detected live and cached in memory; there is no host table.

## 5. Containers and the protected rule
- Environment is `dev`, `test` or `prod` (old `stg`, `staging`, `uat` mean `test`), stored as an annotation with the creation label as fallback.
- **`prod` is protected.** The API needs `?confirm=<container name>` (or `confirm` in the JSON body) for any mutating action. The UI asks you to type the name. Update-all skips prod. This is the whole benefit for a home lab: no accidental restart of the DNS server while tinkering. There is no rules matrix.
- The container-count limit from the hardware profile is enforced in `create_container`.
- Port conflicts are checked against live Docker.
- Recreate is safe: the old container is renamed `<name>-old`, the new one is created with its networks and fixed IPs, and the old one is restored if anything fails. Rollback re-tags the saved old image ID.

## 6. Networks and IPAM
- Reservations are named ranges (for example `.10-.19`) per network name.
- `GET /api/networks/<id>/next-ip?range=<name>` returns the next free address inside the range, or the first free address outside all reservations. Used addresses come from live Docker.
- Create, connect and recreate accept a fixed IP; it is set with `--ip` and survives update, retag and rollback.
- The default networks (`bridge`, `host`, `none`) cannot be adopted or removed.

## 7. Volumes
Live list; sizes from `docker system df` (cached 30 s). Prune removes managed volumes only. Backup and restore run a throwaway `alpine` helper container and write to `exports/`, which DockerMate resolves to the host path so the command shown works on the host.

## 8. Stacks
A stack is a folder: `stacks/<name>/docker-compose.yml` (+ optional `.env`). Names match `^[a-z0-9][a-z0-9_-]*$`.
- Create validates with `docker compose config -q`. A rejected edit keeps the old file.
- Deploy is `docker compose -p <name> -f <file> up -d`; start, stop, logs and down are the matching compose commands. `--project-directory` and `--env-file` are added only when DockerMate runs in its own container, so relative bind mounts resolve on the host.
- Delete runs `down` (`-v` only if asked) and removes only the files DockerMate owns. Bind-mounted data is never deleted.
- The compose binary is pinned in the Dockerfiles and checked with sha256 per architecture.

## 9. Security
- Always HTTPS (self-signed, 825 days). Regenerated at start when it expires within 30 days or the host IPs changed. `DOCKERMATE_HOST_IP` adds the host's LAN address to the certificate.
- Global login guard; forced password change redirects to `/settings?force=1`.
- CSRF token on every mutating request; rate limits (login 5 failures per 15 minutes, mutations 30 per minute, deploy 10 per minute).
- `manage.py reset-password` signs out every session.
- Mounting `/var/run/docker.sock` gives DockerMate root-equivalent control of the host. Run it on a trusted network only.

## 10. What was removed
Let's Encrypt, custom certificate import, the `containers`, `networks`, `volumes`, `images`, `stacks`, `host_config`, `environments` and `ssl_certificates` tables, the host-environment safety matrix, the `/sync` endpoint and the entrypoint recovery sync.

## 11. Upgrading from v2
`alembic upgrade head` (run by the entrypoint) copies the environment tag and managed flag of containers, the managed flag of volumes, and stack descriptions into `annotations`, rewrites a stack's compose file and `.env` into `stacks/<name>/` when they are missing, then drops the mirror tables. A copy of the database is saved to `data/backups/dockermate-before-v3-<time>.db` first, and the migration stops if that copy cannot be made. Downgrading recreates the tables empty; restore the backup for the old data.
