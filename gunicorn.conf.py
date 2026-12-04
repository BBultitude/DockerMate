"""
gunicorn settings for DockerMate (run: gunicorn -c gunicorn.conf.py app:app).

One worker with threads on purpose: the login rate limiter, the health-result cache
and the background jobs (metrics, image update check) all live in a single process.
"""

from backend.ssl.cert_manager import CertificateManager

bind = "0.0.0.0:5000"
workers = 1
worker_class = "gthread"
threads = 8
timeout = 120  # image pulls and container updates can take a while

# Always HTTPS: self-signed certificate, created or renewed here before the server starts
certfile, keyfile = CertificateManager.ensure_certificate()

accesslog = "-"
errorlog = "-"


def post_worker_init(worker):
    """Runs inside the worker once the app is loaded: folders, database, background jobs."""
    from app import startup
    startup()
