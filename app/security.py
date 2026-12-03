import base64, hashlib, hmac, ipaddress, secrets, socket, time
from collections import defaultdict, deque
from threading import Lock
from cryptography.fernet import Fernet
from itsdangerous import BadSignature, URLSafeTimedSerializer
from .config import settings


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        test = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(test.hex(), digest)
    except ValueError:
        return False


def _fernet() -> Fernet:
    key = hashlib.sha256(("enc:" + settings.SECRET_KEY).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


def sign(data: dict, salt: str) -> str:
    return URLSafeTimedSerializer(settings.SECRET_KEY, salt=salt).dumps(data)


def unsign(token: str, salt: str, max_age: int) -> dict | None:
    try:
        return URLSafeTimedSerializer(settings.SECRET_KEY, salt=salt).loads(token, max_age=max_age)
    except BadSignature:
        return None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RateLimiter:
    """In-memory sliding window. Suitable for a single web process."""

    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = Lock()

    def allow(self, key: str, limit: int, window: int) -> bool:
        t = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= t - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(t)
            return True


limiter = RateLimiter()


def public_host(host: str) -> str:
    """Resolve a user-supplied mail host and refuse internal addresses (SSRF guard).
    Returns one vetted IP address."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ValueError("That mail server name could not be resolved.")
    ips = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if not ips or any(not ip.is_global for ip in ips):
        raise ValueError("That mail server address is not allowed.")
    return str(ips[0])
