import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    value = os.getenv(name, default)
    return value.split(" #")[0].strip()


def flag(name: str, default: str = "false") -> bool:
    return env(name, default).lower() in {"1", "true", "yes", "on"}


def csv(name: str) -> list[str]:
    return [x.strip() for x in env(name).split(",") if x.strip()]


class Settings:
    APP_NAME = env("APP_NAME", "JobPilot")
    ENV = env("ENV", "development")
    BASE_URL = env("BASE_URL", "http://localhost:8000").rstrip("/")
    SECRET_KEY = env("SECRET_KEY", "change-me")
    DATABASE_URL = env("DATABASE_URL", f"sqlite:///{ROOT / 'jobpilot.db'}")
    ADMIN_EMAILS = [e.lower() for e in csv("ADMIN_EMAILS")]
    SUPPORT_EMAIL = env("SUPPORT_EMAIL", "support@example.com")
    AI_PROVIDER = env("AI_PROVIDER", "anthropic")
    AI_API_KEY = env("AI_API_KEY")
    AI_MODEL = env("AI_MODEL", "claude-haiku-5-5")
    AI_BASE_URL = env("AI_BASE_URL")
    SMTP_HOST = env("SMTP_HOST")
    SMTP_PORT = int(env("SMTP_PORT", "587") or 587)
    SMTP_USER = env("SMTP_USER")
    SMTP_PASSWORD = env("SMTP_PASSWORD")
    SMTP_FROM = env("SMTP_FROM")
    ENABLE_ARBEITNOW = flag("ENABLE_ARBEITNOW", "true")
    GREENHOUSE_BOARDS = csv("GREENHOUSE_BOARDS")
    LEVER_BOARDS = csv("LEVER_BOARDS")
    ASHBY_BOARDS = csv("ASHBY_BOARDS")
    PADDLE_ENV = env("PADDLE_ENV", "sandbox")
    PADDLE_CLIENT_TOKEN = env("PADDLE_CLIENT_TOKEN")
    PADDLE_WEBHOOK_SECRET = env("PADDLE_WEBHOOK_SECRET")
    PADDLE_API_KEY = env("PADDLE_API_KEY")
    PADDLE_PRICE_PRO = env("PADDLE_PRICE_PRO")
    PADDLE_PRICE_PREMIUM = env("PADDLE_PRICE_PREMIUM")
    EMBEDDED_WORKER = flag("EMBEDDED_WORKER", "true")
    WORKER_INTERVAL_MINUTES = int(env("WORKER_INTERVAL_MINUTES", "60") or 60)
    MAX_UPLOAD_BYTES = 5 * 1024 * 1024

    @property
    def production(self) -> bool:
        return self.ENV == "production"

    def validate(self) -> None:
        if self.production:
            if self.SECRET_KEY == "change-me" or len(self.SECRET_KEY) < 32:
                raise RuntimeError("Set a strong SECRET_KEY (32+ characters) before running in production.")
            if not self.BASE_URL.startswith("https://"):
                raise RuntimeError("BASE_URL must use https:// in production.")
            if not self.SMTP_HOST:
                raise RuntimeError("SMTP_HOST is required in production for email verification.")


settings = Settings()
