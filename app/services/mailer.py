import logging, smtplib, ssl
from email.message import EmailMessage
from email.utils import formataddr
from ..config import settings
from ..security import decrypt, public_host

log = logging.getLogger("jobpilot.mail")
ALLOWED_PORTS = {465, 587, 2525}


class _SMTP(smtplib.SMTP):
    """Connect to a pre-vetted IP while validating TLS against the host name."""
    def __init__(self, host, ip, port):
        self._ip = ip
        super().__init__(timeout=30)
        self._host = host
        self.connect(ip, port)
        self._host = host


class _SMTPSSL(smtplib.SMTP_SSL):
    def __init__(self, host, ip, port, context):
        self._ip, self._name = ip, host
        super().__init__(timeout=30, context=context)
        self.connect(ip, port)

    def _get_socket(self, host, port, timeout):
        import socket
        sock = socket.create_connection((self._ip, port), timeout)
        return self.context.wrap_socket(sock, server_hostname=self._name)


def _deliver(host, port, user, password, msg, vet=True):
    context = ssl.create_default_context()
    ip = public_host(host) if vet else host
    if port == 465:
        server = _SMTPSSL(host, ip, port, context)
    else:
        server = _SMTP(host, ip, port)
        server.starttls(context=context)
    with server:
        if user:
            server.login(user, password)
        server.send_message(msg)


def system_email(to: str, subject: str, body: str) -> None:
    if not settings.SMTP_HOST:
        log.warning("SMTP not configured. Email to %s | %s\n%s", to, subject, body)
        return
    msg = EmailMessage()
    msg["From"] = settings.SMTP_FROM or settings.SMTP_USER
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        _deliver(settings.SMTP_HOST, settings.SMTP_PORT, settings.SMTP_USER, settings.SMTP_PASSWORD, msg, vet=False)
    except (OSError, smtplib.SMTPException) as exc:
        log.error("system email failed: %s", exc)


def build_application(user, to, subject, body, filename, blob) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((user.name, user.mail.username))
    msg["To"] = to
    msg["Reply-To"] = user.mail.username
    msg["Subject"] = " ".join(subject.split())
    msg.set_content(body)
    if blob:
        sub = {"pdf": "pdf", "docx": "vnd.openxmlformats-officedocument.wordprocessingml.document"}
        ext = filename.rsplit(".", 1)[-1].lower()
        msg.add_attachment(blob, maintype="application", subtype=sub.get(ext, "octet-stream"), filename=filename)
    return msg


def send_as_user(user, msg: EmailMessage) -> None:
    acct = user.mail
    if acct.port not in ALLOWED_PORTS:
        raise ValueError("Mail port must be 465, 587 or 2525.")
    _deliver(acct.host, acct.port, acct.username, decrypt(acct.password_enc), msg)
