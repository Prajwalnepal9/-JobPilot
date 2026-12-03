import io, re, zipfile
from pypdf import PdfReader
from docx import Document

SKILLS = """python java javascript typescript c++ c# go rust php ruby swift kotlin scala sql html css react angular vue
next.js node.js express django flask fastapi spring laravel rails .net flutter react native android ios
postgresql mysql mongodb redis elasticsearch aws azure gcp docker kubernetes terraform ansible jenkins git ci/cd linux
graphql rest api microservices machine learning deep learning nlp pytorch tensorflow pandas numpy spark airflow
data analysis data engineering power bi tableau excel figma ui/ux photoshop illustrator seo sem google analytics
content writing copywriting social media marketing email marketing salesforce hubspot customer support
project management agile scrum jira product management business analysis accounting bookkeeping quickbooks
financial analysis recruitment human resources cybersecurity penetration testing networking devops qa
selenium automation testing wordpress shopify video editing graphic design translation teaching nursing""".split()
PHRASES = ["react native", "next.js", "node.js", "ci/cd", "rest api", "machine learning", "deep learning",
           "data analysis", "data engineering", "power bi", "ui/ux", "google analytics", "content writing",
           "social media marketing", "email marketing", "customer support", "project management",
           "product management", "business analysis", "financial analysis", "human resources",
           "penetration testing", "automation testing", "video editing", "graphic design"]
_part_words = {w for p in PHRASES for w in p.split()} - {"excel"}
VOCAB = sorted((set(SKILLS) - _part_words) | set(PHRASES))
ROLES = ["software engineer", "software developer", "full stack developer", "backend developer", "frontend developer",
         "web developer", "mobile developer", "data analyst", "data scientist", "data engineer", "devops engineer",
         "qa engineer", "product manager", "project manager", "ui/ux designer", "graphic designer",
         "marketing manager", "content writer", "accountant", "customer support", "sales representative",
         "hr officer", "business analyst", "machine learning engineer"]


def has_term(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9+#])", text) is not None


def extract_skills(text: str) -> list[str]:
    low = text.lower()
    return [s for s in VOCAB if has_term(low, s)]


def read_cv(filename: str, data: bytes) -> str:
    name = filename.lower()
    try:
        if name.endswith(".pdf"):
            if not data.startswith(b"%PDF"):
                raise ValueError("That file is not a valid PDF.")
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join((p.extract_text() or "") for p in reader.pages[:15])
        elif name.endswith(".docx"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if sum(i.file_size for i in z.infolist()) > 30 * 1024 * 1024:
                    raise ValueError("That document is too large once unpacked.")
            doc = Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs]
            parts += [c.text for t in doc.tables for r in t.rows for c in r.cells]
            text = "\n".join(parts)
        elif name.endswith(".txt"):
            text = data.decode("utf-8", errors="ignore")
        else:
            raise ValueError("Upload a PDF, DOCX or TXT file.")
    except ValueError:
        raise
    except Exception:
        raise ValueError("The file could not be read. Try exporting it again as a PDF or DOCX.")
    text = re.sub(r"[ \t]+", " ", text.replace("\x00", "")).strip()
    if len(text) < 80:
        raise ValueError("Very little text was found. Scanned image CVs are not supported; export a text-based file.")
    return text[:40000]


def parse_profile(text: str) -> dict:
    low = text.lower()
    phone = re.search(r"(\+?\d[\d\s\-()]{7,17}\d)", text)
    linkedin = re.search(r"(https?://)?(www\.)?linkedin\.com/in/[\w\-%]+", text, re.I)
    years = [int(y) for y in re.findall(r"(\d{1,2})\+?\s*years?(?:\s+of)?\s+(?:\w+\s+)?experience", low)]
    titles = [r for r in ROLES if has_term(low, r)][:5]
    phone_value = phone.group(1).strip() if phone else ""
    if re.fullmatch(r"(19|20)\d\d\s*-\s*(19|20)\d\d", phone_value):
        phone_value = ""
    return {"skills": extract_skills(text), "titles": titles, "years": min(max(years, default=0), 50),
            "phone": phone_value, "linkedin": linkedin.group(0) if linkedin else "",
            "headline": titles[0].title() if titles else ""}
