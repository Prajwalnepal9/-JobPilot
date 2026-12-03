
import secrets
from pathlib import Path

root = Path(__file__).parent
text = (root / ".env.example").read_text(encoding="utf-8")
lines = [f"SECRET_KEY={secrets.token_urlsafe(48)}" if l.startswith("SECRET_KEY=") else l for l in text.splitlines()]
(root / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")
print(".env created")
