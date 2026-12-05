FROM python:3.11-slim-bookworm

# Read version from VERSION file
ARG VERSION
COPY VERSION /tmp/VERSION
RUN VERSION=$(cat /tmp/VERSION 2>/dev/null || echo "1.0.0") && \
    echo "Building DockerMate version: $VERSION"

# Metadata
LABEL maintainer="DockerMate Contributors"
LABEL description="Intelligent Docker Management for Home Labs"
LABEL version="${VERSION:-1.0.0}"

# Install system dependencies and create app user
RUN apt-get update && apt-get install -y \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 dockermate

# docker compose (standalone binary) runs the stacks. Pinned to one release and verified
# against its published SHA-256, per architecture.
ARG TARGETARCH
ARG COMPOSE_VERSION=5.8.1
RUN case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
      amd64)       ARCH=x86_64;  SHA256=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359 ;; \
      arm64)       ARCH=aarch64; SHA256=e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce ;; \
      arm|armhf)   ARCH=armv7;   SHA256=33e4ffe998e3aee4bedeac7d1a4546c8937ecf9d87aa377860efd1591c19245f ;; \
      *) echo "docker compose: unsupported architecture" >&2; exit 1 ;; \
    esac \
 && curl -fsSL -o /usr/local/bin/docker-compose \
      "https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/docker-compose-linux-${ARCH}" \
 && echo "${SHA256}  /usr/local/bin/docker-compose" | sha256sum -c - \
 && chmod +x /usr/local/bin/docker-compose

# Create app directory
WORKDIR /app

# Copy requirements first (for layer caching)
COPY requirements.txt .

# Install Python packages
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code (.dockerignore excludes secrets, .git, .env, certs, etc.)
COPY --chown=dockermate:dockermate --chmod=755 . .

# Create data directories and set permissions
RUN mkdir -p \
    /app/data/ssl \
    /app/data/backups \
    /app/stacks \
    /app/exports \
    && chown -R dockermate:dockermate /app \
    && chmod +x docker-entrypoint.sh manage.py

# Switch to app user
USER dockermate

# Expose HTTPS port
EXPOSE 5000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
  CMD curl -fk https://localhost:5000/api/health || exit 1

# Run application via entrypoint (handles migrations and setup)
ENTRYPOINT ["/app/docker-entrypoint.sh"]