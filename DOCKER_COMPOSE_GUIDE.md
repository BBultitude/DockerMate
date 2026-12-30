# Docker Compose Guide

How to run DockerMate with Docker Compose, how to develop on it, and how stacks work (including moving them in from Portainer or another host).

Design reference: [DESIGN-v3.md](DESIGN-v3.md). Install overview: [README.md](README.md).

## Contents
1. [Run it](#run-it)
2. [Develop](#develop)
3. [Stacks](#stacks)
4. [Troubleshooting](#troubleshooting)
5. [Useful commands](#useful-commands)

---

## Run it

Uses `docker-compose.yml`. DockerMate runs over HTTPS with a self-signed certificate.

```bash
git clone https://github.com/BBultitude/DockerMate.git
cd DockerMate

# The container runs as uid 1000, which is not in the docker group: give it the socket's group
export DOCKER_GID=$(getent group docker | cut -d: -f3)

docker compose up -d --build
```

Open `https://<host>:5000`, accept the certificate warning once, and create the admin account on the setup page.

### Use the published image instead of building

The Image workflow publishes `ghcr.io/bbultitude/dockermate` (`:X.Y.Z` are releases, `:latest` is the newest stable one, `:edge` follows `master`). Pin the version you want and change it when you upgrade. Replace the `build: .` and `image:` lines in `docker-compose.yml` with:

```yaml
    image: ghcr.io/bbultitude/dockermate:1.0.0
```

then `docker compose pull && docker compose up -d`.

### What gets mounted

| Host folder | In the container | Holds |
|---|---|---|
| `./data` | `/app/data` | `dockermate.db`, `ssl/`, `secret_key`, `backups/` |
| `./stacks` | `/app/stacks` | one folder per stack with `docker-compose.yml` and `.env` |
| `./exports` | `/app/exports` | volume backups |
| `/var/run/docker.sock` | same | Docker access. **This is root-equivalent control of the host**, even with `:ro`. |

Use bind mounts (not named volumes) for `stacks/` and `exports/`: DockerMate maps them to host paths so the commands it runs and shows work on the host.

### Settings

Set in the `environment:` section of the compose file.

| Variable | Default | Description |
|---|---|---|
| `TZ` | `UTC` | Time zone |
| `DOCKERMATE_SESSION_EXPIRY` | `8h` | Login session length |
| `DOCKERMATE_REMEMBER_ME_EXPIRY` | `7d` | "Remember me" length |
| `DOCKERMATE_HOST_IP` | unset | Host LAN address to add to the certificate, so the browser accepts it by IP |
| `SECRET_KEY` | generated once in `data/secret_key` | Flask secret key |
| `DOCKERMATE_DATA_DIR` | `/app/data` | Where data lives (see [docs/STORAGE_CONFIGURATION.md](docs/STORAGE_CONFIGURATION.md)) |
| `DOCKERMATE_DATABASE_PATH` | `<data dir>/dockermate.db` | Database file |

### Upgrade

```bash
git pull
docker compose up -d --build        # or: docker compose pull && docker compose up -d
```

The entrypoint runs `alembic upgrade head` before starting. The v3 migration (which drops the old mirror tables) first copies the database to `data/backups/` and stops if it cannot. Your stacks are not affected: their files are in `./stacks` and their containers belong to compose.

**Back up `data/dockermate.db`** (or run `manage.py export-notes`): it holds your login and the notes you added after creating things. Stacks, containers, networks and volumes do not depend on it.

---

## Develop

Uses `docker-compose.dev.yml` and `Dockerfile.dev` (installs `requirements-dev.txt`, so `pytest` is available in the container). The container is named `dockermate-dev`.

```bash
export DOCKER_GID=$(getent group docker | cut -d: -f3)
docker compose -f docker-compose.dev.yml up --build
```

The dev file bind-mounts `backend/`, `frontend/`, `app.py`, `manage.py`, `migrations/` and `alembic.ini`, so edits show up inside the container. DockerMate still runs under **gunicorn (one worker) over HTTPS**, exactly as in production. gunicorn does not reload Python code on its own, so:

```bash
docker restart dockermate-dev       # after changing Python files
```

Template and static file changes only need a browser refresh.

### Tests

```bash
make test                                    # on the host (needs requirements-dev.txt)
docker exec dockermate-dev python -m pytest tests -q    # inside the dev container
```

Local setup without Docker: see "Option 3" in the [README](README.md#option-3-local-development) (Python 3.15, `pip install -r requirements-dev.txt`).

### When to rebuild

| Change | Action |
|---|---|
| Python or template file (mounted) | `docker restart dockermate-dev` for Python; refresh the browser for templates |
| `requirements.txt` or `requirements-dev.txt` | `docker compose -f docker-compose.dev.yml up --build` |
| `Dockerfile.dev`, `docker/install-compose.sh` | `up --build` |
| A file that is not mounted (e.g. `gunicorn.conf.py`) | `up --build` |

### Docker socket access (first time)

```bash
sudo usermod -aG docker $USER
newgrp docker            # or log out and in
docker ps                # should work without sudo
```

---

## Stacks

A stack is a folder. DockerMate keeps no copy of it in the database, and the real `docker compose` does all the work, so every compose feature works (networks, `depends_on`, healthchecks, profiles, `build`).

```
stacks/
└── media/                      # the folder name is the compose project name
    ├── docker-compose.yml      # the stack
    └── .env                    # optional variables compose reads
```

Names match `^[a-z0-9][a-z0-9_-]*$` (anything else is converted, for example `My Media` becomes `my-media`).

### What each button runs

The Details dialog shows these commands, and DockerMate runs the same ones (`backend/cli.py` `stack_argv`):

| Action | Command |
|---|---|
| Create / edit | `docker compose -p <name> -f <file> config -q` (a rejected edit keeps the old file) |
| Deploy | `docker compose -p <name> -f <file> up -d` (creates what is missing, recreates only what changed) |
| Stop / Start | `docker compose -p <name> -f <file> stop` / `start` |
| Logs | `docker compose -p <name> -f <file> logs --tail 100` |
| Delete | `docker compose -p <name> -f <file> down` (`-v` only if you ticked "remove volumes") |

Because DockerMate runs in a container itself, it runs compose in a short-lived helper container (a copy of its own image, removed afterwards) that sees the stacks folder at its real host path. That way `./data:/data`, `env_file:`, `secrets:` and `configs:` resolve exactly as they would on the host. You may see a `com.dockermate.helper` container for a few seconds during an action. Delete removes only `docker-compose.yml`, `.env` and the temporary candidate file. Any data a compose file bind-mounts inside the stack folder stays, and so does the folder.

### Surviving rebuilds, upgrades and database loss

What defines a stack lives outside the database:

| Thing | Where it lives |
|---|---|
| The stack definition | `stacks/<name>/docker-compose.yml` and `.env` (your bind mount) |
| Which containers belong to it | compose labels on the containers (`com.docker.compose.project`) |
| Named volumes and networks | Docker |
| Description, deployed time, "managed" marks | notes in `data/dockermate.db` |

So rebuilding or replacing DockerMate (same `stacks/` folder mounted) keeps every stack and does not touch running containers. If you lose the database, the stacks still list from their files; only the description and deploy time are gone, and the managed mark is applied again the next time you deploy. This was checked on real Docker: a fresh DockerMate on the same `stacks/` and `data/` folders redeployed two stacks without recreating a container.

### Moving stacks in (from Portainer or another host)

**1. You have the compose file** (best case)

1. Stacks page, **Create / Import Stack**.
2. Name: use **exactly the name of the existing compose project**. Find it with `docker inspect <container> --format '{{index .Config.Labels "com.docker.compose.project"}}'`, or read the names under **Not managed by DockerMate**. A different name creates a second copy instead of adopting the running one.
3. Load the file (or paste it). If the old stack had environment variables, paste or load its `.env` too.
4. Save, read the report, then **Deploy**.

Deploying under the same project name makes compose adopt the existing containers and named volumes. It recreates a container only if its configuration differs from the file. Its data in named volumes is kept.

**2. The project is running and you have no file**

It is listed under **Not managed by DockerMate**. **Adopt** rebuilds a draft compose file from the live containers (image, ports, mounts, environment, labels, restart policy, command, user, privileged, capabilities, CPU and memory limits, networks). Review it, then save and deploy.

The draft is lossy: healthchecks, `depends_on`, devices, logging and similar settings are not rebuilt, so the first deploy may recreate containers. Named volumes are marked `external` so compose never prefixes, copies or removes them. If the old tool still has the original file (the Adopt dialog shows `com.docker.compose.project.config_files`), use that instead.

**Files next to the compose file.** If the file says `env_file: stack.env` (Portainer's convention), paste that file's contents into the **.env / stack.env** box and DockerMate saves them both as `.env` and as `stack.env`. Files that DockerMate cannot upload (`secrets:` or `configs:` with `file: ./x`) must be copied into `stacks/<name>/` first: create the folder, copy the files in, then import again (a folder without a `docker-compose.yml` is fine).

**The report** after a save lists what will differ. Read it before deploying:

| Warning | What it means | What to do |
|---|---|---|
| Relative bind mount (`./data`) | It now resolves inside `stacks/<name>/` | Copy the data there, or change the path to an absolute one |
| `build:` section | Build files must exist in the stack folder | Copy them in |
| External network or volume does not exist | Deploy will fail | Create it first (Networks and Volumes pages) |
| Variable `X` is not set | Compose will substitute an empty value | Add it to the `.env` |
| Name was changed | Names are lower-cased and cleaned | Rename the stack to match the old project if you want to adopt it |
| N existing containers belong to this project | Deploy adopts them | Expected when migrating |

**Before a big move:** back up `data/dockermate.db`, `stacks/`, and (for important data) run a volume backup from the Volumes page.

**Secrets:** an adopted draft includes environment values (passwords) in plain text in `docker-compose.yml`. Move them to `.env` if you share or back up the stacks folder.

---

## Troubleshooting

**Cannot connect to the Docker daemon / permission denied on the socket**
`DOCKER_GID` is wrong. Run `export DOCKER_GID=$(getent group docker | cut -d: -f3)` and recreate the container (`docker compose up -d --force-recreate`). Check the socket on the host: `ls -l /var/run/docker.sock`.

**Permission denied writing `./data`, `./stacks` or `./exports`**
The container runs as uid 1000. `sudo chown -R 1000:1000 data stacks exports`.

**Browser says the certificate is invalid for the IP**
Set `DOCKERMATE_HOST_IP=<your LAN IP>` and restart. The certificate is regenerated when the host IPs change.

**Port 5000 already in use**
`ss -tlnp | grep 5000`, stop that process, or change the left side of `"5000:5000"` in the compose file.

**A stack deploy says "docker compose rejected the file"**
The last lines of compose's own error are shown. Check indentation and that referenced networks and volumes exist.

**A stack's bind-mounted data is missing after import**
The compose file used relative paths. See the report in "Moving stacks in".

**429 "Rate limit exceeded"**
Login allows 5 failures per 15 minutes, deploys 10 per minute and other changes 30 per minute. Wait and retry. Limits reset when the container restarts.

**Forgot the password**
`docker exec -it dockermate python manage.py reset-password --temp` (use `dockermate-dev` for the dev container).

**Container reports unhealthy on a Raspberry Pi with USB storage**
The default healthcheck (10 s timeout) can be too strict. Raise `timeout` to 30 s and `interval` to 60 s in your compose file (known item DEPLOY-002 in [ISSUES.md](ISSUES.md)).

**Changes not showing in the dev container**
Python files need `docker restart dockermate-dev` (gunicorn does not reload). If a bind-mounted change still does not appear, `docker compose -f docker-compose.dev.yml up -d --force-recreate`.

---

## Useful commands

```bash
docker compose logs -f                      # follow logs
docker compose logs --tail 100              # last 100 lines
docker compose restart dockermate           # restart
docker compose down                         # stop (keeps ./data, ./stacks, ./exports)
docker exec -it dockermate bash             # shell inside
docker exec dockermate python manage.py export-notes /app/exports/notes.json
docker exec dockermate python manage.py import-notes /app/exports/notes.json
cp data/dockermate.db data/dockermate.db.bak    # back up the database (stop first for a clean copy)
```

Do not run `docker compose down -v` or delete `./data` unless you want to lose your login and notes.

---

MIT licence. See [LICENSE](LICENSE).
