"""الإعداد من البيئة فقط. لا أسرار في الكود، ولا طباعة لأي قيمة سرية."""
import os


def _int(env, name, default):
    try:
        return int(str(env.get(name, default)).strip())
    except (TypeError, ValueError):
        return default


def _bool(env, name, default=False):
    v = str(env.get(name, "")).strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


class Config:
    def __init__(self, env=None):
        e = env if env is not None else os.environ
        # APEX_LIVE=1 (أو LIVE_MODE=true) بيطفّي DRY_RUN صراحةً. مفيد لما واجهة الاستضافة ترفض تعديل قيمة موجودة.
        self.live_mode = _bool(e, "APEX_LIVE", False) or _bool(e, "LIVE_MODE", False)
        self.safe_mode = _bool(e, "APEX_SAFE_MODE", False)  # مفتاح إيقاف: بيغلب أي وضع حي
        self.dry_run = self.safe_mode or (_bool(e, "DRY_RUN", True) and not self.live_mode)
        self.port = _int(e, "PORT", 10000)
        # تليجرام
        self.tg_token = e.get("TG_TOKEN", "")
        self.owner_user_id = str(e.get("OWNER_USER_ID", "")).strip()
        self.alert_chat_id = str(e.get("ALERT_CHAT_ID", "")).strip()
        self.tg_webhook_secret = e.get("TG_WEBHOOK_SECRET", "")
        # التوقيع الداخلي بين البوابة والنواة
        self.hmac_secret = e.get("INTERNAL_HMAC_SECRET", "")
        self.hmac_max_skew = _int(e, "HMAC_MAX_SKEW_SECONDS", 300)
        # الذاكرة الدائمة
        self.database_url = e.get("DATABASE_URL", "")
        self.supabase_url = e.get("SUPABASE_URL", "").rstrip("/")
        self.supabase_key = e.get("SUPABASE_SERVICE_KEY", "")
        self.sqlite_path = e.get("SQLITE_PATH") or ("/data/apex.sqlite3" if os.access("/data", os.W_OK) else "/tmp/apex.sqlite3")
        # المحركات
        self.redis_url = e.get("REDIS_URL", "")
        self.qdrant_url = e.get("QDRANT_URL", "").rstrip("/")
        self.qdrant_key = e.get("QDRANT_API_KEY", "")
        self.n8n_url = e.get("N8N_URL", "").rstrip("/")
        self.playwright_url = e.get("PLAYWRIGHT_URL", "").rstrip("/")
        # البدائل بعد نقل الأحمال الثقيلة من Render (512MB)
        self.state_url = e.get("APEX_STATE_URL", "").rstrip("/")   # Cloudflare DO: أقفال وطابور وموافقات
        self.state_key = e.get("APEX_STATE_KEY", "")
        self.github_token = e.get("GITHUB_TOKEN", "")              # لتشغيل GitHub Actions
        self.github_repo = e.get("GITHUB_REPO", "")                # owner/name
        self.github_ref = e.get("GITHUB_REF_NAME", "main")
        # الموديلات
        self.gemini_keys = [k.strip() for k in e.get("GEMINI_KEYS", "").split(",") if k.strip()]
        self.gemini_model_fast = e.get("GEMINI_MODEL_FAST", "gemini-flash-lite")
        self.gemini_model_deep = e.get("GEMINI_MODEL_DEEP", "gemini-flash")
        self.groq_keys = [k.strip() for k in e.get("GROQ_API_KEY", "").split(",") if k.strip()]
        self.openrouter_keys = [k.strip() for k in e.get("OPENROUTER_API_KEY", "").split(",") if k.strip()]
        self.daily_token_cap = _int(e, "DAILY_TOKEN_CAP", 200000)
        # السلوك
        self.heartbeat_minutes = _int(e, "HEARTBEAT_MINUTES", 60)
        self.approval_ttl_seconds = _int(e, "APPROVAL_TTL_SECONDS", 600)
        self.lock_ttl_ms = _int(e, "LOCK_TTL_MS", 30000)
        self.cache_threshold = float(e.get("CACHE_SIMILARITY", "0.92"))
        self.agents_parallel = _int(e, "AGENTS_PARALLEL", 3)

    def masked(self):
        """ملخص آمن: بيقول موجود/مش موجود، مش القيمة."""
        return {
            "dry_run": self.dry_run, "live_mode": self.live_mode, "safe_mode": self.safe_mode,
            "tg_token": bool(self.tg_token),
            "owner_set": bool(self.owner_user_id),
            "hmac_set": bool(self.hmac_secret),
            "supabase": bool(self.supabase_url and self.supabase_key),
            "database_url": bool(self.database_url),
            "redis": self.redis_url.split("@")[-1] if self.redis_url else "off",
            "state_do": bool(self.state_url and self.state_key),
            "github_actions": bool(self.github_token and self.github_repo),
            "qdrant": self.qdrant_url or "off",
            "n8n": self.n8n_url or "off",
            "playwright": self.playwright_url or "off",
            "gemini_keys": len(self.gemini_keys),
            "groq_keys": len(self.groq_keys), "openrouter_keys": len(self.openrouter_keys),
            "daily_token_cap": self.daily_token_cap,
        }

    def redis_target(self):
        url = self.redis_url
        if "://" in url:
            url = url.split("://", 1)[1]
        if "@" in url:
            url = url.rsplit("@", 1)[1]
        db = 0
        if "/" in url:
            url, db_s = url.split("/", 1)
            db = _int({"d": db_s}, "d", 0)
        host, _, port_s = url.partition(":")
        return host or "127.0.0.1", _int({"p": port_s or "6379"}, "p", 6379), db
