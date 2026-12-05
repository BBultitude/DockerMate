#!/bin/bash
# Docker entrypoint for DockerMate: apply database migrations, then start gunicorn.
# (Folders, tables and the background jobs are set up inside the app itself: see app.startup().)

set -e

echo "Running database migrations..."
alembic upgrade head
echo "✓ Database migrations applied"

echo ""
echo "Starting DockerMate at https://localhost:5000 (self-signed certificate: your browser will warn once)."
echo "First run? Open that address and create the admin account on the setup page."
echo ""

# HTTPS, 1 worker + threads: see gunicorn.conf.py
exec gunicorn -c gunicorn.conf.py app:app
