"""
SSL/TLS Certificate Manager

DockerMate always serves HTTPS with a self-signed certificate. It is made on
first start and regenerated when it is close to expiry or the host's IP changed
(see needs_regeneration). There is no Let's Encrypt or custom certificate support:
DockerMate is for the local network, not the internet.

Design decisions:
- 2048-bit RSA keys (good security/performance balance)
- 825 day validity (Chrome's maximum for private certificates)
- Subject Alternative Names: hostname, local IP and the host IPs found by
  _detect_host_ips(), so the browser accepts the address you actually use

References:
- cryptography library docs: https://cryptography.io/
- Chrome cert requirements: https://support.google.com/chrome/a/answer/7391219
"""

from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.backends import default_backend
from datetime import datetime, timedelta, timezone
import socket
import struct
import os
import ipaddress
import logging
from typing import Dict, List, Optional

# Import Config for centralized paths
try:
    from config import Config
    DEFAULT_SSL_DIR = Config.SSL_DIR
except ImportError:
    # Fallback for standalone testing
    DEFAULT_SSL_DIR = '/app/data/ssl'

logger = logging.getLogger(__name__)


def _detect_host_ips() -> List[str]:
    """
    Detect the host machine's routable IP addresses from inside a container.

    Order of priority:
        1. DOCKERMATE_HOST_IP env var  (explicit, most reliable)
        2. Default gateway from /proc/1/net/route  (Docker bridge host-side IP)
        3. host.docker.internal  (Docker Desktop / BuildKit)

    Returns a de-duplicated list; may be empty if none are reachable.
    """
    seen: set = set()
    ips: List[str] = []

    def _add(ip_str: str) -> None:
        try:
            normalized = str(ipaddress.IPv4Address(ip_str))
            if normalized not in seen:
                seen.add(normalized)
                ips.append(normalized)
        except (ValueError, TypeError):
            pass

    # 1. Explicit override
    env_ip = os.environ.get('DOCKERMATE_HOST_IP', '').strip()
    if env_ip:
        _add(env_ip)

    # 2. Default gateway from routing table (Linux only)
    try:
        with open('/proc/1/net/route') as fh:
            for line in fh.readlines()[1:]:
                fields = line.strip().split()
                if len(fields) >= 3 and fields[1] == '00000000':  # default route
                    gw_int = int(fields[2], 16)
                    _add(socket.inet_ntoa(struct.pack('<I', gw_int)))
                    break
    except Exception:
        pass

    # 3. host.docker.internal (Docker Desktop / BuildKit)
    try:
        _add(socket.gethostbyname('host.docker.internal'))
    except Exception:
        pass

    return ips


class CertificateManager:
    """
    Manage SSL/TLS certificates for DockerMate
    
    Supports:
    - Self-signed certificate generation
    - Certificate renewal detection
    """
    
    # Certificate validity period (825 days = Chrome's maximum)
    # Why 825? Chrome enforces max 398 days for public CAs, but allows
    # 825 days for self-signed/private CAs
    DEFAULT_VALIDITY_DAYS = 825
    
    # Key size (2048-bit RSA)
    # Why 2048? Good balance of security and performance for home labs
    # 4096-bit would be overkill for home use and slower
    KEY_SIZE = 2048
    
    @staticmethod
    def generate_self_signed_cert(
        output_dir: str = None,
        hostname: Optional[str] = None,
        organization: str = 'DockerMate',
        country: str = 'US'
    ) -> Dict[str, str]:
        """
        Generate self-signed SSL certificate for home lab use
        
        This creates a certificate that browsers will show a warning for,
        but that's expected and acceptable for home labs. Users add a
        one-time security exception.
        
        Args:
            output_dir: Where to save cert.pem and key.pem
            hostname: Server hostname (auto-detected if None)
            organization: Organization name for cert
            country: Two-letter country code
        
        Returns:
            dict: {
                'cert_path': '/path/to/cert.pem',
                'key_path': '/path/to/key.pem',
                'expires_at': datetime object,
                'hostname': 'server-hostname',
                'ip_address': '192.168.1.100'
            }
        
        Raises:
            OSError: If cannot create output directory
            RuntimeError: If certificate generation fails
        
        Example:
            >>> result = CertificateManager.generate_self_signed_cert()
            >>> print(f"Certificate: {result['cert_path']}")
            >>> print(f"Expires: {result['expires_at']}")
        """
        # Use default SSL directory if not specified
        if output_dir is None:
            output_dir = DEFAULT_SSL_DIR

        try:
            # Create output directory if needed
            os.makedirs(output_dir, exist_ok=True)
            logger.info(f"Generating self-signed certificate in {output_dir}")
            
            # Get hostname if not provided
            if hostname is None:
                hostname = socket.gethostname()
            
            # Get local IP address
            try:
                # Connect to Google DNS to get local IP (doesn't actually send data)
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(('8.8.8.8', 80))  # NOSONAR
                local_ip = s.getsockname()[0]
                s.close()
            except Exception as e:
                logger.warning(f"Could not detect local IP: {e}, using 127.0.0.1")
                local_ip = '127.0.0.1'
            
            # Generate private key
            logger.info("Generating RSA private key (2048-bit)...")
            private_key = rsa.generate_private_key(
                public_exponent=65537,
                key_size=CertificateManager.KEY_SIZE,
                backend=default_backend()
            )
            
            # Certificate subject (who the cert is for)
            subject = issuer = x509.Name([
                x509.NameAttribute(NameOID.COUNTRY_NAME, country),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization),
                x509.NameAttribute(NameOID.COMMON_NAME, hostname),
            ])
            
            # Calculate validity period
            not_valid_before = datetime.now(timezone.utc)
            not_valid_after = not_valid_before + timedelta(
                days=CertificateManager.DEFAULT_VALIDITY_DAYS
            )
            
            # Build Subject Alternative Names (SAN)
            # This allows the cert to work for multiple hostnames/IPs
            san_list = [
                x509.DNSName(hostname),
                x509.DNSName('localhost'),
                x509.DNSName('dockermate'),  # Common Docker hostname
            ]

            # Collect all IPs, deduplicated
            added_ips: set = set()

            def _add_ip(ip_str: str) -> None:
                try:
                    addr = ipaddress.IPv4Address(ip_str)
                    if str(addr) not in added_ips:
                        added_ips.add(str(addr))
                        san_list.append(x509.IPAddress(addr))
                except (ValueError, TypeError) as e:
                    logger.warning(f"Skipping invalid IP {ip_str!r}: {e}")

            _add_ip('127.0.0.1')
            _add_ip(local_ip)           # container's own bridge IP

            # Host machine IPs (gateway / env var / host.docker.internal)
            host_ips = _detect_host_ips()
            for hip in host_ips:
                _add_ip(hip)
            if host_ips:
                logger.info(f"  Host IPs added to SANs: {host_ips}")
            
            # Create certificate
            logger.info("Creating certificate...")
            cert = x509.CertificateBuilder().subject_name(
                subject
            ).issuer_name(
                issuer
            ).public_key(
                private_key.public_key()
            ).serial_number(
                x509.random_serial_number()
            ).not_valid_before(
                not_valid_before
            ).not_valid_after(
                not_valid_after
            ).add_extension(
                x509.SubjectAlternativeName(san_list),
                critical=False,  # Not critical for self-signed
            ).sign(
                private_key,
                hashes.SHA256(),
                backend=default_backend()
            )
            
            # Write certificate to file
            cert_path = os.path.join(output_dir, 'cert.pem')
            with open(cert_path, 'wb') as f:
                f.write(cert.public_bytes(serialization.Encoding.PEM))
            logger.info(f"Certificate written to: {cert_path}")
            
            # Write private key to file
            key_path = os.path.join(output_dir, 'key.pem')
            with open(key_path, 'wb') as f:
                f.write(private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption()
                ))
            logger.info(f"Private key written to: {key_path}")
            
            # Set secure permissions on private key (owner read/write only)
            os.chmod(key_path, 0o600)  # nosonar(python:S2612)
            logger.info("Set private key permissions to 600 (owner only)")
            
            result = {
                'cert_path': cert_path,
                'key_path': key_path,
                'expires_at': not_valid_after,
                'issued_at': not_valid_before,
                'hostname': hostname,
                'ip_address': local_ip,
                'san_ips': list(added_ips),
            }

            logger.info("Certificate generated successfully")
            logger.info(f"  Hostname: {hostname}")
            logger.info(f"  SANs (IPs): {list(added_ips)}")
            logger.info(f"  Expires: {not_valid_after.strftime('%Y-%m-%d')}")
            
            return result
            
        except Exception as e:
            logger.error(f"Failed to generate certificate: {e}")
            raise RuntimeError(f"Certificate generation failed: {e}")
    
    @staticmethod
    def needs_regeneration(cert_path: str, renew_days: int = 30) -> bool:
        """True if the cert is missing/unreadable, expires within renew_days,
        or lacks a host IP we would add today (e.g. the host's IP changed)."""
        try:
            with open(cert_path, 'rb') as f:
                cert = x509.load_pem_x509_certificate(f.read(), default_backend())
            if cert.not_valid_after_utc - datetime.now(timezone.utc) < timedelta(days=renew_days):
                return True
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            have = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
            return not set(_detect_host_ips()) <= have
        except Exception as e:
            logger.warning(f"Certificate check failed, regenerating: {e}")
            return True

    @staticmethod
    def ensure_certificate() -> tuple:
        """(cert_path, key_path) of the certificate to serve, generating a new
        self-signed one first if it is missing, expiring soon or lacks a host IP."""
        cert_path = os.path.join(DEFAULT_SSL_DIR, 'cert.pem')
        key_path = os.path.join(DEFAULT_SSL_DIR, 'key.pem')
        if CertificateManager.needs_regeneration(cert_path):
            logger.info("Generating self-signed certificate...")
            CertificateManager.generate_self_signed_cert()
        return cert_path, key_path

    @staticmethod
    def get_certificate_info(cert_path: str) -> Optional[Dict[str, any]]:
        """
        Extract information from a certificate file
        
        Args:
            cert_path: Path to certificate file
        
        Returns:
            dict with certificate details, or None if invalid
        
        Example:
            >>> info = CertificateManager.get_certificate_info('/app/data/ssl/cert.pem')
            >>> print(f"Subject: {info['subject']}")
            >>> print(f"Issuer: {info['issuer']}")
        """
        try:
            with open(cert_path, 'rb') as f:
                cert = x509.load_pem_x509_certificate(f.read(), default_backend())
            
            return {
                'subject': cert.subject.rfc4514_string(),
                'issuer': cert.issuer.rfc4514_string(),
                'serial_number': cert.serial_number,
                'not_valid_before': cert.not_valid_before,
                'not_valid_after': cert.not_valid_after,
                'signature_algorithm': cert.signature_algorithm_oid._name,
            }
        except Exception as e:
            logger.error(f"Failed to read certificate: {e}")
            return None
