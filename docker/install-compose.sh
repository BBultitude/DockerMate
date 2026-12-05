#!/bin/sh
# Installs the docker compose binary that runs DockerMate's stacks (used by Dockerfile and Dockerfile.dev).
# Pinned to one release and verified against its published SHA-256, per architecture.
# Needs: COMPOSE_VERSION (set in the Dockerfile) and, optionally, TARGETARCH (set by BuildKit).
set -eu

case "${TARGETARCH:-$(dpkg --print-architecture)}" in
  amd64)     ARCH=x86_64;  SHA256=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359 ;;
  arm64)     ARCH=aarch64; SHA256=e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce ;;
  arm|armhf) ARCH=armv7;   SHA256=33e4ffe998e3aee4bedeac7d1a4546c8937ecf9d87aa377860efd1591c19245f ;;
  *) echo "docker compose: unsupported architecture" >&2; exit 1 ;;
esac

curl -fsSL -o /usr/local/bin/docker-compose \
  "https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/docker-compose-linux-${ARCH}"
echo "${SHA256}  /usr/local/bin/docker-compose" | sha256sum -c -
chmod +x /usr/local/bin/docker-compose
