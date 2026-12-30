# DockerMate 🐋

**A home lab Docker manager that teaches you the CLI**

A lightweight Portainer replacement for home labs, Raspberry Pi deployments and self-hosters. Every action shows the `docker` command it runs, and management stays simple.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.15](https://img.shields.io/badge/python-3.15-blue.svg)](https://www.python.org/downloads/)
[![Docker](https://img.shields.io/badge/docker-20.10+-blue.svg)](https://www.docker.com/)
[![Version](https://img.shields.io/badge/version-1.0.0--RC3-green.svg)](PROJECT_STATUS.md)

---

## 🎯 Project Overview

DockerMate is built for:
- 🏠 Single-user home labs (5-100 containers)
- 🔧 Self-hosters running personal services (media, home automation, development)
- 📚 People who want to learn Docker CLI commands while using a GUI
- 🥧 Small hardware (Raspberry Pi 3+ to home servers)
- 🌐 Offline networks (all JavaScript and CSS are bundled, no CDN calls)

**Not for:**
- ❌ Enterprise or compliance-driven deployments
- ❌ Multi-user or multi-tenant use
- ❌ Public internet exposure
- ❌ Multiple hosts or orchestration

---

## ✨ Key Features

### The CLI is the spine
- **Every action shows its command**: a command strip lists the last 20 commands with Copy, and three modes: short, full (one flag per line) and script (`#!/bin/bash`, `set -e`).
- **Shown is what runs**: stack commands come from the same function the stack manager executes.
- **Destructive actions** show their commands in a confirm dialog first.

### Docker is the source of truth
- Containers, images, networks, volumes and stacks are read live from Docker. Nothing is mirrored into a database that can drift.
- SQLite holds only your login, sessions, notes (environment tag, adopted flag), IP reservations, update history and health history.
- "Managed" means created by DockerMate (a label that survives deleting the database) or adopted by you.

### Management
- **🐳 Containers**: create, start, stop, restart, delete, update, retag, rollback, reconfigure, import external containers. Containers tagged `prod` are protected: you must type the name to change them.
- **📦 Images**: pull, tag, delete, update detection by registry digest (checked every 6 hours).
- **🌐 Networks**: create, connect with a fixed IP, named IP reservations with next-free-IP, adopt, topology view.
- **💾 Volumes**: sizes, prune (managed only), backup and restore to `exports/`.
- **📚 Stacks**: real `docker compose`. A stack is a folder with `docker-compose.yml` (+ `.env`). Import from Portainer or an old host, or adopt a running project.
- **🏥 Health**: health page and dashboard card for Docker, the database, containers, images, networks, volumes and DockerMate itself, with CPU, memory and disk history.
- **🔁 Converter**: turn a `docker run` command into compose YAML.

### Deployment and security
- Always HTTPS (self-signed certificate), CSRF protection, rate limiting, login on every route.
- Offline ready: all assets are vendored.
- Python 3.15 image for amd64 and arm64, published to GitHub Container Registry.

---

## 🚀 Quick Start

### Prerequisites

- **Docker 20.10+**
- **Docker Compose v2** (for the compose install)
- **Python 3.15** (only for local development)
- Linux on amd64, arm64 or armv7 (Raspberry Pi 3/4/5 included), or WSL2/macOS with Docker

### Installation

#### Option 1: Docker Compose (recommended)

```bash
git clone https://github.com/BBultitude/DockerMate.git
cd DockerMate

# The container needs your host's docker group to open the Docker socket
export DOCKER_GID=$(getent group docker | cut -d: -f3)

# Build and start (HTTPS, self-signed certificate)
docker compose up -d --build

# Open https://localhost:5000, accept the certificate warning once,
# and create the admin account on the setup page.

docker compose logs -f     # logs
docker compose down        # stop
```

`docker-compose.dev.yml` is the live-reload development setup, not for normal use. See the [compose guide](DOCKER_COMPOSE_GUIDE.md).

#### Option 2: Pre-built image from GitHub Container Registry

```bash
mkdir -p dockermate/{data,stacks,exports} && cd dockermate
sudo chown 1000:1000 data stacks exports   # the container runs as uid 1000

docker run -d \
  --name dockermate \
  --restart unless-stopped \
  --group-add $(getent group docker | cut -d: -f3) \
  -p 5000:5000 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD/data":/app/data \
  -v "$PWD/stacks":/app/stacks \
  -v "$PWD/exports":/app/exports \
  ghcr.io/bbultitude/dockermate:edge
```

Tags: `:edge` follows `master`; `:1.0.0-RC3` (and later `:X.Y.Z`) are releases; `:latest` is the newest stable release. Use bind mounts for `stacks/` and `exports/` so DockerMate can resolve their host paths.

If the package is private you will need `docker login ghcr.io` first.

#### Option 3: Local development

```bash
git clone https://github.com/BBultitude/DockerMate.git
cd DockerMate

python3.15 -m venv venv
source venv/bin/activate

pip install -r requirements-dev.txt   # runtime + pytest, pytest-cov, pip-audit

alembic upgrade head
python3 app.py                        # https://localhost:5000
```

Run the tests with `make test` (or `python -m pytest tests`).

### First-time setup

1. Open `https://localhost:5000` and accept the certificate warning.
2. Create the admin account.
3. Start managing your Docker environment.

To put your host's LAN address into the certificate, set `DOCKERMATE_HOST_IP` (see the compose file).

---

## 🔄 Moving from Portainer or another host

Stacks are plain compose files in `stacks/<name>/`, so they survive rebuilds, upgrades and even deleting the database. To bring existing stacks in:

1. **You have the compose file.** On the Stacks page choose **Create / Import Stack**. Use the **same name as the existing project**, load or paste the file, add its `.env` if it has one, and save. Review the report, then deploy. Compose adopts the existing containers and named volumes, and only recreates a container whose settings differ.
2. **The project is running and you do not have the file.** It appears under **Not managed by DockerMate**. Click **Adopt** to get a draft rebuilt from the live containers, review it, and save. This is lossy (healthchecks, `depends_on`, devices and logging settings are not rebuilt), so the first deploy may recreate containers. Named volumes and bind-mounted data are kept.

Before you deploy, read the report. It warns about:
- Relative `./` bind mounts: these now resolve inside `stacks/<name>/`. Copy the data there or use an absolute path.
- `build:` sections, whose files must be in the stack folder.
- External networks or volumes that do not exist yet.
- Variables the compose file uses that are not set.
- A name that differs from the old project (it would create a second copy instead of adopting).

Back up `data/dockermate.db` and `stacks/` before a big move. Details: [DOCKER_COMPOSE_GUIDE.md](DOCKER_COMPOSE_GUIDE.md#stacks).

---

## 🔐 Security and Passwords

### Password requirements

- Minimum 12 characters
- At least one uppercase letter, one lowercase letter and one digit
- Common weak patterns (`password`, `admin`, `qwerty`, ...) are rejected anywhere in the password

Good: `CorrectHorseBattery42`, `SecureHomeLab!2026`. Rejected: `password123`, `admin2024`, `docker`.

Use a password manager. Length beats complexity.

### Password reset

```bash
# Docker
docker exec -it dockermate python manage.py reset-password --temp

# Local
python manage.py reset-password --temp
```

This prints a temporary password, signs out every session, and forces a change at the next login.

### Notes backup

Notes you added after creating things (environment tag, adopted flag, stack description) live in the database. Export and restore them with:

```bash
docker exec dockermate python manage.py export-notes /app/exports/notes.json   # saved in ./exports
docker exec dockermate python manage.py import-notes /app/exports/notes.json
```

### Security model

**Protected**
- HTTPS only (self-signed certificate, valid 825 days, regenerated before it expires or when the host IPs change)
- Every page and every API route needs a login. Only `/api/auth/*` and `/api/health` are open.
- CSRF token on every mutating request
- Rate limits: login 5 failures per 15 minutes, mutations 30 per minute, deploy 10 per minute
- Secure session cookies (HttpOnly, Secure, SameSite=Strict) and bcrypt password hashing
- `prod` containers need a typed confirmation before any change

**Trade-offs**
- Mounting `/var/run/docker.sock` gives DockerMate root-equivalent control of the host. `:ro` on the socket does not limit what the Docker API allows.
- Single user; no roles.
- The network perimeter is still your main defence.

**Requirements**
- 🚫 Never expose DockerMate to the public internet.
- ✅ Run it on a trusted network or VLAN, and use a VPN for remote access.

For enterprise needs use **Portainer Business Edition** or fork DockerMate.

---

## 📖 Documentation

- **[DESIGN-v3.md](DESIGN-v3.md)**: active design (DESIGN-v1.md and DESIGN-v2.md are history)
- **[PROJECT_STATUS.md](PROJECT_STATUS.md)**: current status and verification
- **[DOCKER_COMPOSE_GUIDE.md](DOCKER_COMPOSE_GUIDE.md)**: running, developing and stacks with compose
- **[docs/STORAGE_CONFIGURATION.md](docs/STORAGE_CONFIGURATION.md)**: data paths and environment variables
- **[CONTRIBUTING.md](CONTRIBUTING.md)**: how to contribute
- **[ISSUES.md](ISSUES.md)**: open defects
- **[Improvements.md](Improvements.md)**: backlog

---

## 🏗️ Project Status

**Version:** v1.0.0-RC3 (Release Candidate 3)
**Last updated:** December 30, 2026

The v3 rewrite is complete: CLI spine, Docker as the source of truth, real compose stacks, stack import and adopt, Python 3.15 with current dependencies, and a GitHub-to-GHCR image pipeline. 415 tests pass, `pip-audit` is clean, and the image passes the Trivy gate.

What is left before 1.0.0: run the image workflow on GitHub, tag the first release, run it on a Raspberry Pi for a week, and fix the two Medium items in [ISSUES.md](ISSUES.md). See [PROJECT_STATUS.md](PROJECT_STATUS.md).

---

## 🗺️ Roadmap

See [Improvements.md](Improvements.md) for the full backlog. The near-term items are:

- 🏷️ First release `v1.0.0-RC3`, then 1.0.0
- ♿ Shared modal component (dialog semantics, Escape, focus)
- 🥧 Slower healthcheck defaults for Raspberry Pi with USB storage
- 📥 Import stacks straight from a Portainer data folder
- 🧾 Audit log, and an optional Docker socket proxy
- 🎨 Built Tailwind stylesheet (removes the in-browser compile)

---

## 🌟 Why DockerMate?

### vs Portainer
- ✅ Simpler and focused on the home lab
- ✅ Shows the CLI command for every action
- ✅ Offline ready, no CDN calls
- ✅ Stacks are plain compose files on disk
- ❌ No enterprise features or multi-host (by design)

### vs Dockge
- ✅ Full container, image, network and volume management, not just stacks
- ✅ IP management, update detection and rollback, health page
- ❌ Less stack-focused

### vs the Docker CLI
- ✅ Visual interface for quick operations that still shows the commands
- ✅ Update detection and one-click updates
- ❌ Not a scripting tool (use the script mode to copy what it does)

---

## 🤝 Contributing

See **[CONTRIBUTING.md](CONTRIBUTING.md)**.

**Good contributions:** bug fixes, Raspberry Pi performance, documentation, home lab features, tests for risky code, UI and accessibility.
**Not accepted:** enterprise features (LDAP, SAML, RBAC, multi-user), dependencies that break offline use, features that do not work on a Raspberry Pi, cloud-specific integrations.

---

## 🐛 Reporting Issues

- **Bug or idea:** [GitHub Issues](https://github.com/BBultitude/DockerMate/issues)
- **Security problem:** please do not post details in a public issue. Open an issue asking for a private contact, or use GitHub's private vulnerability reporting on the repository if it is enabled.
- **Question:** [GitHub Discussions](https://github.com/BBultitude/DockerMate/discussions)

---

## 📝 License

MIT. See [LICENSE](LICENSE). Commercial use, modification, distribution and private use are allowed; there is no warranty, and the licence and copyright notice must stay.

---

## 🙏 Acknowledgments

**Inspiration:** [Portainer](https://www.portainer.io/), [Dockge](https://github.com/louislam/dockge), [Home Assistant](https://www.home-assistant.io/), [Pi-hole](https://pi-hole.net/)

**Technologies:** [Docker](https://www.docker.com/) and the [Docker SDK for Python](https://docker-py.readthedocs.io/), [Flask](https://flask.palletsprojects.com/), [SQLAlchemy](https://www.sqlalchemy.org/), [gunicorn](https://gunicorn.org/), [Alpine.js](https://alpinejs.dev/), [Tailwind CSS](https://tailwindcss.com/), [Chart.js](https://www.chartjs.org/), [js-yaml](https://github.com/nodeca/js-yaml)

**Community:** [r/homelab](https://reddit.com/r/homelab) and [r/selfhosted](https://reddit.com/r/selfhosted)

---

## 🏅 Project Stats

- **Tests:** 415 passing; 60% of `backend/` covered (`app.py` is not measured)
- **Platforms:** linux/amd64, linux/arm64 (image); the compose binary also supports armv7
- **Image size:** about 370 MB (amd64)
- **Vendored assets:** about 700 KB (Alpine.js, Chart.js, Tailwind, js-yaml)
- **Database:** SQLite (one file, easy to back up)
- **Offline support:** yes

---

*"Because your home lab deserves better than docker ps | grep"*
