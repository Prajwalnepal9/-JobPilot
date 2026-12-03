"""Job ingestion from public, documented job-board APIs. No scraping behind logins."""
import html, logging, re
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse
from xml.etree import ElementTree
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..config import settings
from ..models import Job, now

log = logging.getLogger("jobpilot.sources")
SLUG = re.compile(r"^[A-Za-z0-9_\-.]{1,80}$")
JOBSNEPAL_HOST = "www.jobsnepal.com"
JOBSNEPAL_SITEMAP = f"https://{JOBSNEPAL_HOST}/sitemap.xml"
NON_JOB_SLUG_TERMS = ("tender", "quotation", "proposal", "expression-of-interest", "rfp", "rfq", "rfi",
                      "sealed-bid", "vendor", "request-for", "terms-of-reference", "consultancy-service",
                      "katashana", "aahavana", "parastavana")
NON_JOB_TITLE = re.compile(
    r"\b(?:tender|quotation|terms of reference|expression of interest|vendor registration|"
    r"consultancy service announcement|request for proposal|call for proposal|call for quotation|"
    r"sealed bid|invitation for bid|request for quotation)\b|"
    r"आह्वान|सूचना|बोलपत्र|कोटेशन|निविदा", re.I)


def clean(raw: str) -> str:
    raw = html.unescape(raw or "")
    raw = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", raw)
    raw = re.sub(r"<[^>]+>", " ", raw)
    raw = re.sub(r"[ \t\xa0]+", " ", html.unescape(raw))
    return re.sub(r"\n\s*\n\s*", "\n\n", raw).strip()[:20000]


def safe_url(url: str) -> str:
    url = (url or "").strip()
    return url[:800] if url.lower().startswith(("https://", "http://")) else ""


BLOCKED_LOCAL = ("noreply", "no-reply", "privacy", "dpo", "accommodat", "accessib", "security", "abuse",
                 "support", "info", "legal", "press", "gdpr", "dataprotection")


def find_apply_email(text: str) -> str:
    """Only returns an address when the surrounding sentence clearly invites applications by email."""
    for m in re.finditer(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", text or ""):
        email = m.group(0).strip(".").lower()
        if any(b in email.split("@")[0] for b in BLOCKED_LOCAL):
            continue
        before = re.split(r"[.!?\n]\s", text[max(0, m.start() - 140):m.start()])[-1].lower()
        if re.search(r"\b(apply|application|applications|cv|resume|résumé)\b", before) and \
                re.search(r"\b(to|at|via|email)\b|:", before):
            return email
    return ""


def _item(source, ext, title, company, location, remote, url, desc):
    return {"source": source[:80], "external_id": str(ext)[:200], "title": clean(title)[:300] or "Untitled",
            "company": (company or "Unknown")[:200], "location": (location or "")[:300], "remote": bool(remote),
            "url": safe_url(url), "description": desc, "apply_email": find_apply_email(desc)}


def arbeitnow(client):
    data = client.get("https://www.arbeitnow.com/api/job-board-api").raise_for_status().json()
    return [_item("arbeitnow", j["slug"], j["title"], j.get("company_name"), j.get("location"), j.get("remote"),
                  j.get("url"), clean(j.get("description"))) for j in data.get("data", [])]


def greenhouse(client, board):
    data = client.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
                      params={"content": "true"}).raise_for_status().json()
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        out.append(_item(f"greenhouse:{board}", j["id"], j["title"], j.get("company_name") or board.title(), loc,
                         "remote" in loc.lower(), j.get("absolute_url"), clean(j.get("content"))))
    return out


def lever(client, board):
    data = client.get(f"https://api.lever.co/v0/postings/{board}", params={"mode": "json"}).raise_for_status().json()
    out = []
    for j in data:
        loc = (j.get("categories") or {}).get("location", "")
        parts = [j.get("descriptionPlain", "")]
        parts += [f"{x.get('text', '')}\n{clean(x.get('content'))}" for x in j.get("lists", [])]
        parts.append(j.get("additionalPlain", ""))
        out.append(_item(f"lever:{board}", j["id"], j["text"], board.title(), loc,
                         j.get("workplaceType") == "remote" or "remote" in (loc or "").lower(),
                         j.get("hostedUrl"), "\n\n".join(p for p in parts if p)[:20000]))
    return out


def ashby(client, board):
    data = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{board}").raise_for_status().json()
    return [_item(f"ashby:{board}", j["id"], j["title"], board.title(), j.get("location"), j.get("isRemote"),
                  j.get("jobUrl"), clean(j.get("descriptionHtml") or j.get("descriptionPlain")))
            for j in data.get("jobs", [])]


class _JobsNepalHTML(HTMLParser):
    BLOCKS = {"br", "div", "h1", "h2", "h3", "li", "p", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts = []
        self.text_parts = []
        self.meta = {}
        self.in_title = False
        self.ignored = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "style", "noscript"}:
            self.ignored = True
        elif tag == "meta":
            key = attrs.get("property", "").lower()
            if key in {"og:title", "og:description"}:
                self.meta[key] = attrs.get("content", "")
        elif tag == "title":
            self.in_title = True
        elif not self.ignored and tag in self.BLOCKS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self.ignored = False
        elif tag == "title":
            self.in_title = False
        elif not self.ignored and tag in self.BLOCKS:
            self.text_parts.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        if not self.ignored:
            self.text_parts.append(data)


def _xml_tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _jobsnepal_url(url):
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname == JOBSNEPAL_HOST


def _jobsnepal_sitemap_entries(client):
    root = ElementTree.fromstring(client.get(JOBSNEPAL_SITEMAP).raise_for_status().text)
    sitemap_urls = [
        node.text.strip() for node in root.iter()
        if _xml_tag(node) == "loc" and node.text and node.text.strip().endswith("/jobs-sitemap.xml")
        and _jobsnepal_url(node.text.strip())
    ]
    entries = []
    for sitemap_url in sitemap_urls:
        sitemap = ElementTree.fromstring(client.get(sitemap_url).raise_for_status().text)
        for node in sitemap:
            if _xml_tag(node) != "url":
                continue
            values = {_xml_tag(child): (child.text or "").strip() for child in node}
            url, modified = values.get("loc", ""), values.get("lastmod", "")
            if not _jobsnepal_url(url) or not modified:
                continue
            try:
                date = datetime.fromisoformat(modified.replace("Z", "+00:00")).date()
            except ValueError:
                continue
            entries.append((url, date))
    return entries


def _jobsnepal_job(client, url):
    page = _JobsNepalHTML()
    response = client.get(url).raise_for_status()
    page.feed(response.text[:2_000_000])
    title = clean(page.meta.get("og:title", ""))
    full_text = clean("".join(page.text_parts))
    description = full_text
    details = re.search(r"\bDetails\s*/\s*requirements\s*:", full_text, re.I)
    if details:
        description = full_text[details.start():]
    description = re.split(r"\bMore Jobs from this company\b", description, maxsplit=1, flags=re.I)[0]
    description = (description or page.meta.get("og:description", ""))[:20000]
    if not title or not description:
        return None
    page_title = clean("".join(page.title_parts))
    parts = [part.strip() for part in page_title.split(" - ")]
    company = parts[-3] if len(parts) >= 4 and parts[-1].lower() == "jobsnepal" and parts[-2].isdigit() else "Unknown"
    flat_description = " ".join(full_text.split())
    company_match = re.search(
        r"\bRegister\s+Company\s+FREE\s+(.*?)\s+Apply\s+before\s*:", flat_description, re.I)
    if company_match:
        company = company_match.group(1).strip()
    city_match = re.search(
        r"\bCity\s+(.{2,100}?)\s+(?=(?:More Jobs|Similar Jobs|Position Type|Position Level|Experience|"
        r"Education|Posted Date|Apply Before|Salary)\b)",
        flat_description, re.I)
    location_match = city_match or re.search(
        r"\b(?:work\s+)?(?:location|duty station)\s*:\s*([^\n]{2,160})", description, re.I)
    location = location_match.group(1).strip(" -:;") if location_match else "Nepal"
    location = re.split(r"\b(?:job\s+type|position\s+type|duration|posted\s+date|apply\s+before)\b",
                        location, maxsplit=1, flags=re.I)[0].strip() or "Nepal"
    if re.search(r"\bapply\s+(?:before|by)\b", description, re.I):
        deadline = re.search(
            r"\bapply\s+(?:before|by)\s*:?\s*(?:\d{1,2}:\d{2}\s*(?:am|pm),?\s*)?"
            r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+),?\s+(\d{4})",
            description, re.I)
        if deadline:
            try:
                closing = datetime.strptime(f"{deadline[1]} {deadline[2]} {deadline[3]}", "%d %B %Y").date()
            except ValueError:
                try:
                    closing = datetime.strptime(f"{deadline[1]} {deadline[2]} {deadline[3]}", "%d %b %Y").date()
                except ValueError:
                    closing = None
            if closing and closing < datetime.now().date():
                return None
    path = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    external_id = re.search(r"-(\d+)$", path)
    return _item("jobsnepal", external_id.group(1) if external_id else path, title, company, location,
                 "remote" in location.lower(), url, description)


def jobsnepal(client):
    today = datetime.now().date()
    general, internships = [], []
    for url, modified in _jobsnepal_sitemap_entries(client):
        slug = urlparse(url).path.rsplit("/", 1)[-1].lower()
        if modified >= today - timedelta(days=60) and re.search(r"(?:^|[-_])intern(?:ship)?(?:[-_]|$)", slug):
            internships.append((url, modified))
        elif modified >= today - timedelta(days=21) and not any(term in slug for term in NON_JOB_SLUG_TERMS):
            general.append((url, modified))
    general.sort(key=lambda entry: (entry[1], entry[0]), reverse=True)
    internships.sort(key=lambda entry: (entry[1], entry[0]), reverse=True)
    selected = list(dict.fromkeys(url for url, _ in general[:20] + internships[:8]))
    items = []
    for url in selected:
        try:
            item = _jobsnepal_job(client, url)
        except httpx.HTTPError as exc:
            log.warning("JobsNepal listing failed for %s: %s", url, exc)
            continue
        if item and not NON_JOB_TITLE.search(item["title"]):
            items.append(item)
    return items


def upsert(db: Session, items: list[dict]) -> int:
    added = 0
    for item in items:
        job = db.scalar(select(Job).where(Job.source == item["source"], Job.external_id == item["external_id"]))
        if job:
            for k, v in item.items():
                setattr(job, k, v)
            job.fetched_at = now()
        else:
            db.add(Job(**item))
            db.flush()
            added += 1
    db.commit()
    return added


def sync_all(db: Session) -> dict:
    tasks = []
    if settings.ENABLE_ARBEITNOW:
        tasks.append(("arbeitnow", arbeitnow))
    tasks.append(("jobsnepal", jobsnepal))
    for fn, boards in ((greenhouse, settings.GREENHOUSE_BOARDS), (lever, settings.LEVER_BOARDS),
                       (ashby, settings.ASHBY_BOARDS)):
        for b in boards:
            if SLUG.match(b):
                tasks.append((f"{fn.__name__}:{b}", lambda c, f=fn, b=b: f(c, b)))
    result = {}
    with httpx.Client(timeout=30, headers={"User-Agent": f"{settings.APP_NAME}/1.0"}) as client:
        for name, task in tasks:
            try:
                result[name] = upsert(db, task(client))
            except Exception as exc:  # one broken source must not stop the others
                db.rollback()
                log.warning("source %s failed: %s", name, exc)
                result[name] = "failed"
    return result
