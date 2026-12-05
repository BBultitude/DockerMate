#!/bin/bash
# Docker entrypoint script for DockerMate development
# Handles database initialization and setup

set -e

echo "======================================================================"
echo "DockerMate Development Container Starting"
echo "======================================================================"

# Run database migrations
echo "Running database migrations..."
alembic upgrade head
echo "✓ Database migrations applied"

# Initialize database (backward compatibility)
echo ""
echo "Initializing database..."
python3 << 'EOF'
from backend.models.database import init_db, SessionLocal
from backend.models.user import User
from backend.utils.hardware_detector import get_hardware

# Initialize database (creates tables)
print("Creating database tables...")
init_db()

db = SessionLocal()
try:
    if not db.query(User).first():
        print("No user found. Please visit /setup to create your admin account.")
        print("")
    else:
        print("✓ User already exists, skipping creation")
finally:
    db.close()

# Hardware is detected live (nothing is stored)
hw = get_hardware()
print(f"✓ Hardware: {hw.profile_name} ({hw.cpu_cores} CPUs, {hw.ram_gb}GB RAM, up to {hw.max_containers} managed containers)")

print("✓ Database initialization complete")
EOF

echo ""
echo "======================================================================"
echo "Starting Flask Application"
echo "======================================================================"
echo "Access DockerMate at: https://localhost:5000"
echo ""
echo "First run? Open the URL above and create the admin account on the setup page."
echo "(Your browser will warn about the self-signed certificate.)"
echo "======================================================================"
echo ""

# Start the app under gunicorn (HTTPS, 1 worker + threads; see gunicorn.conf.py)
exec gunicorn -c gunicorn.conf.py app:app