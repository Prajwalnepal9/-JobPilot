import hashlib, hmac, json, os, re, tempfile, time

os.environ.update(DATABASE_URL=f"sqlite:///{tempfile.mkdtemp()}/t.db", EMBEDDED_WORKER="false", ENV="development",
                  SECRET_KEY="test-secret-key-test-secret-key-123456", AI_API_KEY="", SMTP_HOST="",
                  PADDLE_WEBHOOK_SECRET="whsec", PADDLE_PRICE_PRO="pri_pro", PADDLE_PRICE_PREMIUM="pri_prem")
import pytest
from fastapi.testclient import TestClient
from app.db import SessionLocal
from app.main import app
from app.models import Application, User
from app.security import limiter, public_host
from app.services import billing, mailer, sources

CV = b"""Asha Sharma
asha@example.com  +977 9812345678
Backend Developer with 4 years of experience.
Skills: Python, FastAPI, PostgreSQL, Git, Linux, REST API
Experience: Built services used by 500 users. Education: BSc CSIT."""
JOB = {"title": "Backend Developer", "company": "Acme", "remote": "1",
       "description": "We need Python, FastAPI and PostgreSQL. Please send your CV to jobs@acme.example."}


@pytest.fixture(autouse=True)
def reset_limits():
    limiter.hits.clear()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def token(c, path):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)


def signup(c, email):
    r = c.post("/signup", data={"csrf": token(c, "/signup"), "name": "Asha Sharma", "email": email,
                                "password": "long-password-1", "terms": "1"})
    assert r.status_code == 200, r.text


def post(c, path, data=None, **kw):
    return c.post(path, data={"csrf": token(c, "/settings"), **(data or {})}, **kw)


def user(email):
    with SessionLocal() as db:
        return db.query(User).filter_by(email=email).one()


def test_public_pages(client):
    for p in ("/", "/login", "/signup", "/legal/privacy", "/legal/terms", "/legal/refunds", "/health"):
        assert client.get(p).status_code == 200
    assert client.get("/dashboard", follow_redirects=False).headers["location"] == "/login"
    assert client.post("/login", data={"email": "a@b.co", "password": "x"}).status_code == 403  # CSRF


def test_signup_explains_development_verification_email(client):
    r = client.post("/signup", data={"csrf": token(client, "/signup"), "name": "Asha Sharma",
                                     "email": "dev-email@example.com", "password": "long-password-1",
                                     "terms": "1"})
    assert r.status_code == 200
    assert "verification link is printed in the server console" in r.text


def test_local_verification_button_only_works_in_development(client, monkeypatch):
    from app.config import settings

    signup(client, "local-verify@example.com")
    assert "Verify locally" in client.get("/dashboard").text
    r = post(client, "/verify/dev")
    assert "Email verified for local development." in r.text
    assert "Verify locally" not in r.text

    monkeypatch.setattr(settings, "ENV", "production")
    assert post(client, "/verify/dev").status_code == 404


def test_full_flow(client, monkeypatch):
    signup(client, "asha@example.com")
    r = post(client, "/profile/cv", files={"cv": ("cv.txt", CV, "text/plain")})
    assert "CV analysed" in r.text and "fastapi" in r.text
    assert post(client, "/profile/review").status_code == 200
    r = post(client, "/jobs/add", JOB)
    match_path = r.url.path
    assert "jobs@acme.example" in r.text
    assert post(client, match_path + "/analyse").status_code == 200
    r = post(client, match_path + "/apply")
    app_path = r.url.path
    assert "Dear Hiring Team at Acme" in r.text
    send = {"subject": "Hi\r\nBcc: x@y.z", "cover_letter": "Hello", "status": "draft", "action": "send"}
    assert "Verify your email" in post(client, app_path, send).text
    with SessionLocal() as db:
        u = db.query(User).filter_by(email="asha@example.com").one()
        u.verified = True
        db.commit()
    monkeypatch.setattr("app.routers.account.public_host", lambda h: "93.184.216.34")
    post(client, "/settings/mail", {"host": "smtp.example.com", "port": "587", "username": "asha@example.com",
                                    "password": "app-pass"})
    sent = []
    monkeypatch.setattr(mailer, "send_as_user", lambda u, m: sent.append(m))
    assert "Application sent" in post(client, app_path, send).text
    assert "already sent" in post(client, app_path, send).text
    assert len(sent) == 1 and sent[0]["Bcc"] is None and sent[0]["To"] == "jobs@acme.example"
    for p in ("/dashboard", "/jobs", "/applications", "/automation", "/billing", "/settings", "/profile",
              "/settings/export"):
        assert client.get(p).status_code == 200, p
    r = post(client, "/settings/token")
    api = re.search(r'value="(jp_[^"]+)"', r.text).group(1)
    r = client.get("/api/ext/autofill", headers={"Authorization": f"Bearer {api}"})
    assert r.json()["first_name"] == "Asha"
    assert client.get("/api/ext/autofill").status_code == 401


def test_isolation_and_free_plan(client):
    client.cookies.clear()
    signup(client, "other@example.com")
    assert client.get("/jobs/1").status_code == 404
    assert client.get("/applications/1").status_code == 404
    assert client.get("/admin").status_code == 404
    r = post(client, "/automation", {"enabled": "1"})
    assert r.url.path == "/billing"


def hook(client, event, secret="whsec"):
    body = json.dumps(event).encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/paddle", content=body, headers={"Paddle-Signature": f"ts={ts};h1={sig}"})


def test_billing_webhook_and_automation(client):
    client.cookies.clear()
    signup(client, "pro@example.com")
    u = user("pro@example.com")
    ev = {"event_id": "evt_1", "event_type": "subscription.created", "occurred_at": "2026-12-01T00:00:00Z",
          "data": {"id": "sub_1", "status": "active", "customer_id": "ctm_1",
                   "custom_data": {"ref": billing.checkout_ref(u)},
                   "items": [{"price": {"id": "pri_pro"}}],
                   "current_billing_period": {"ends_at": "2099-01-01T00:00:00Z"}}}
    assert hook(client, ev, "wrong").status_code == 401
    assert hook(client, ev).json()["result"] == "updated"
    assert hook(client, ev).json()["result"] == "duplicate"
    assert user("pro@example.com").plan == "pro"
    post(client, "/profile/cv", files={"cv": ("cv.txt", CV, "text/plain")})
    post(client, "/jobs/add", JOB)
    r = post(client, "/automation", {"enabled": "1", "min_score": "50", "daily_limit": "3", "remote_only": "1",
                                     "action": "run"})
    assert "1 drafted, 0 sent" in r.text
    cancel = {**ev, "event_id": "evt_2", "event_type": "subscription.canceled", "occurred_at": "2026-12-02T00:00:00Z",
              "data": {**ev["data"], "status": "canceled"}}
    hook(client, cancel)
    assert user("pro@example.com").plan == "free"
    stale = {**ev, "event_id": "evt_3", "occurred_at": "2026-12-01T12:00:00Z"}
    hook(client, stale)
    assert user("pro@example.com").plan == "free"


def test_safety_helpers():
    for host in ("localhost", "127.0.0.1", "10.0.0.5", "169.254.169.254"):
        with pytest.raises(ValueError):
            public_host(host)
    assert sources.find_apply_email("Send your resume to talent@co.io") == "talent@co.io"
    assert sources.find_apply_email("For accommodations email accommodations@co.io to apply") == ""
    assert sources.find_apply_email("Questions? Contact sam@co.io") == ""
    assert sources.safe_url("javascript:alert(1)") == ""


def test_job_sources_parse(client):
    class R:
        def __init__(self, d): self.d = d
        def raise_for_status(self): return self
        def json(self): return self.d
    class C:
        def __init__(self, d): self.d = d
        def get(self, *a, **k): return R(self.d)
    g = sources.greenhouse(C({"jobs": [{"id": 1, "title": "Dev", "location": {"name": "Remote"},
                                        "absolute_url": "https://x.io/1", "content": "&lt;p&gt;Python&lt;/p&gt;"}]}), "x")
    lv = sources.lever(C([{"id": "a", "text": "Dev", "categories": {}, "hostedUrl": "https://x.io/a"}]), "x")
    ab = sources.ashby(C({"jobs": [{"id": "b", "title": "Dev", "jobUrl": "https://x.io/b"}]}), "x")
    an = sources.arbeitnow(C({"data": [{"slug": "s", "title": "Dev", "url": "https://x.io/s"}]}))
    assert g[0]["description"] == "Python" and g[0]["remote"]
    with SessionLocal() as db:
        assert sources.upsert(db, g + lv + ab + an) == 4
        assert sources.upsert(db, g) == 0


def test_jobsnepal_ingests_recent_jobs_and_internships():
    from datetime import date, timedelta

    class R:
        def __init__(self, text): self.text = text
        def raise_for_status(self): return self

    today = date.today()
    sitemap = f"""<sitemapindex><sitemap><loc>https://www.jobsnepal.com/jobs-sitemap.xml</loc></sitemap></sitemapindex>"""
    listing = f"""<urlset>
      <url><loc>https://www.jobsnepal.com/backend-developer-101</loc><lastmod>{today.isoformat()}T10:00:00+05:00</lastmod></url>
      <url><loc>https://www.jobsnepal.com/admin-intern-102</loc><lastmod>{(today - timedelta(days=40)).isoformat()}T10:00:00+05:00</lastmod></url>
      <url><loc>https://www.jobsnepal.com/opportunity-103</loc><lastmod>{today.isoformat()}T10:00:00+05:00</lastmod></url>
      <url><loc>https://evil.example/ignored-103</loc><lastmod>{today.isoformat()}T10:00:00+05:00</lastmod></url>
    </urlset>"""
    pages = {
        "https://www.jobsnepal.com/backend-developer-101":
            '<html><head><title>Backend Developer - Acme - 101 - JobsNepal</title>'
            '<meta property="og:title" content="Backend Developer"></head><body>'
            '<h1>Backend Developer</h1><p>Location: Kathmandu</p><p>Python FastAPI</p></body></html>',
        "https://www.jobsnepal.com/admin-intern-102":
            '<html><head><title>Admin Intern - Body &amp; Data - 102 - JobsNepal</title>'
            '<meta property="og:title" content="Admin Intern"></head><body>'
            '<h1>Admin Intern</h1><p>Location: Lalitpur, Nepal</p><p>Apply before 12 Dec, 2099</p>'
            '<p>Internship duties and learning experience.</p></body></html>',
        "https://www.jobsnepal.com/opportunity-103":
            '<html><head><title>Tender Notice - Acme - 103 - JobsNepal</title>'
            '<meta property="og:title" content="Tender Notice"></head><body>'
            '<p>Apply before 12 Dec, 2099</p><p>Purchase supplies for Acme.</p></body></html>',
    }

    class C:
        def get(self, url, **kwargs):
            return R(sitemap if url == sources.JOBSNEPAL_SITEMAP else
                     listing if url.endswith("/jobs-sitemap.xml") else pages[url])

    jobs = sources.jobsnepal(C())
    assert {(job["title"], job["company"], job["location"]) for job in jobs} == {
        ("Backend Developer", "Acme", "Kathmandu"),
        ("Admin Intern", "Body & Data", "Lalitpur, Nepal"),
    }
    assert all(job["source"] == "jobsnepal" for job in jobs)


def test_delete_account_removes_data(client):
    client.cookies.clear()
    signup(client, "bye@example.com")
    post(client, "/profile/cv", files={"cv": ("cv.txt", CV, "text/plain")})
    path = post(client, "/jobs/add", JOB).url.path
    post(client, path + "/apply")
    uid = user("bye@example.com").id
    assert post(client, "/settings/delete", {"password": "long-password-1"}).status_code == 200
    with SessionLocal() as db:
        assert db.get(User, uid) is None
        assert db.query(Application).filter_by(user_id=uid).count() == 0


@pytest.mark.parametrize("port", [587, 465])
def test_real_smtp_delivery(port, tmp_path, monkeypatch):
    """Exercises the TLS mail client against a local server (needs aiosmtpd and openssl)."""
    controller = pytest.importorskip("aiosmtpd.controller")
    import ssl, subprocess
    from email.message import EmailMessage
    key, crt = str(tmp_path / "k.pem"), str(tmp_path / "c.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-keyout", key,
                    "-out", crt, "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                   check=True, capture_output=True)
    server_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_ctx.load_cert_chain(crt, key)
    got = []

    class Handler:
        async def handle_DATA(self, server, session, envelope):
            got.append(envelope.rcpt_tos)
            return "250 OK"

    kwargs = {"ssl_context": server_ctx} if port == 465 else {"tls_context": server_ctx, "require_starttls": True}
    try:
        c = controller.Controller(Handler(), hostname="127.0.0.1", port=port, **kwargs)
        c.start()
    except (OSError, TimeoutError):
        pytest.skip("cannot bind this port here")
    real = ssl.create_default_context
    monkeypatch.setattr(mailer.ssl, "create_default_context", lambda: real(cafile=crt))
    monkeypatch.setattr(mailer, "public_host", lambda h: "127.0.0.1")
    try:
        msg = EmailMessage()
        msg["From"], msg["To"] = "a@x.io", "b@x.io"
        msg.set_content("hi")
        mailer._deliver("localhost", port, "", "", msg)
        assert got == [["b@x.io"]]
    finally:
        c.stop()
