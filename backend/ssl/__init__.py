"""
SSL/TLS Package

Manages the self-signed certificate that DockerMate serves HTTPS with.

Modules:
- cert_manager: Self-signed certificate generation, custom import, and validation

Behaviour:
- A self-signed certificate is generated on first run and stored in /app/data/ssl/
- Valid for 825 days (~2 years); your browser needs a one-time security exception
- Host LAN IPs are added to the certificate (see DOCKERMATE_HOST_IP)
"""

from .cert_manager import CertificateManager

__all__ = ['CertificateManager']
