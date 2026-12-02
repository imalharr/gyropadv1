import datetime
import ipaddress
import socket
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from paths import get_appdata_dir

APPDATA_DIR = get_appdata_dir()
CERT_PATH = APPDATA_DIR / "cert.pem"
KEY_PATH = APPDATA_DIR / "key.pem"


def get_lan_ip() -> str:
    """Detect the primary LAN IPv4 address of this machine."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            # Does not actually send packets; binds to the interface routing to 8.8.8.8
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                return ip
    except OSError:
        pass

    return "127.0.0.1"


def _cert_matches_ip(cert_path: Path, target_ip: str) -> bool:
    """Return True if cert exists, is currently valid, and has target_ip in its SAN."""
    if not cert_path.exists():
        return False
    try:
        cert_bytes = cert_path.read_bytes()
        cert = x509.load_pem_x509_certificate(cert_bytes)

        now = datetime.datetime.now(datetime.timezone.utc)
        if now < cert.not_valid_before_utc or now >= cert.not_valid_after_utc:
            return False

        san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        ips = [str(ip) for ip in san_ext.value.get_values_for_type(x509.IPAddress)]
        return target_ip in ips
    except Exception:
        return False


def ensure_cert(lan_ip: str | None = None) -> tuple[Path, Path, str]:
    """
    Ensure a valid self-signed certificate exists for the current LAN IPv4
    stored in %APPDATA%\\GyroWheel.
    Regenerates cert.pem and key.pem if missing, expired, or if LAN IP changed.
    Returns (cert_path, key_path, lan_ip).
    """
    if lan_ip is None:
        lan_ip = get_lan_ip()

    CERT_PATH.parent.mkdir(parents=True, exist_ok=True)

    if KEY_PATH.exists() and _cert_matches_ip(CERT_PATH, lan_ip):
        return CERT_PATH, KEY_PATH, lan_ip

    print(f"[certgen] Generating self-signed certificate for IP {lan_ip} in {CERT_PATH.parent}...")

    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, lan_ip),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "GyroWheel"),
    ])

    now = datetime.datetime.now(datetime.timezone.utc)
    san_entries: list[x509.GeneralName] = [
        x509.IPAddress(ipaddress.IPv4Address(lan_ip)),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        x509.DNSName("localhost"),
    ]

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(
            x509.SubjectAlternativeName(san_entries),
            critical=False,
        )
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None),
            critical=True,
        )
        .sign(private_key, hashes.SHA256())
    )

    KEY_PATH.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    CERT_PATH.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    return CERT_PATH, KEY_PATH, lan_ip
