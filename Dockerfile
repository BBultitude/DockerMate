FROM python:3.15-slim-trixie

# Metadata
LABEL maintainer="DockerMate Contributors"
LABEL description="Intelligent Docker Management for Home Labs"

# Install system dependencies and create app user
RUN apt-get update && apt-get upgrade -y && apt-get install -y \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 dockermate

# docker compose (standalone binary) runs the stacks; see docker/install-compose.sh
ARG TARGETARCH
ARG COMPOSE_VERSION=5.8.1
COPY --chmod=755 docker/install-compose.sh /tmp/install-compose.sh
RUN /tmp/install-compose.sh && rm /tmp/install-compose.sh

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