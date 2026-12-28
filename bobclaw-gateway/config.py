"""
BoBClaw Gateway — Configuration
Loads from ../.secrets/bobclaw.env or local .env
"""
import os
from pathlib import Path

from dotenv import load_dotenv
from core.execution.limits import value as limit_value, gateway_rate

# Load env: check .secrets first, then local
_SECURE_ENV = Path(__file__).parent.parent / ".secrets" / "bobclaw.env"
_LOCAL_ENV = Path(__file__).parent / ".env"

# override=False: real process env (launchers / pytest conftest setdefault) wins
# over .secrets — prevents .secrets leaking into pytest. (Matches pipeline config.)
if _SECURE_ENV.exists():
    load_dotenv(_SECURE_ENV, override=False)
else:
    load_dotenv(_LOCAL_ENV)


# Secrets that are trivially guessable and must be rejected.
_SECRET_BLOCKLIST: frozenset[str] = frozenset(
    {"changeme", "secret", "password", "bobclaw", "none", ""}
)


def _bounded_int_env(
    name: str, default: int, minimum: int = 0, maximum: int = 10
) -> int:
    """Read an int env var, clamped to a safe range; falls back to *default*.

    Parsing failures fall back rather than raising: a typo in an env file must
    not stop the gateway from starting.
    """
    try:
        return max(minimum, min(maximum, int(os.getenv(name, str(default)))))
    except (TypeError, ValueError):
        return default


class BoBClawGatewayConfig:
    """Gateway service configuration."""

    # -- Server --
    PORT: int = int(os.getenv("BOBCLAW_GATEWAY_PORT", "7826"))
    # Safer default: bind loopback only. Matches the release repo (bob) default.
    # Override with BOBCLAW_GATEWAY_HOST=0.0.0.0 to expose on all interfaces.
    HOST: str = os.getenv("BOBCLAW_GATEWAY_HOST", "127.0.0.1")

    # Trust the reverse proxy's X-Forwarded-For for client-IP resolution (the
    # rate-limit / audit-log key). OFF by default (loopback / direct connection —
    # request.remote is the real client). Enable ONLY behind EXACTLY ONE trusted
    # proxy — see client_ip.py; the rightmost XFF entry is used, so a client cannot
    # spoof it to evade the rate limiter.
    TRUST_X_FORWARDED_FOR: bool = os.getenv("TRUST_X_FORWARDED_FOR", "false").lower() == "true"

    # -- TLS --
    TLS_ENABLED: bool = os.getenv("TLS_ENABLED", "false").lower() == "true"
    TLS_CERT: str = os.getenv("TLS_CERT", "ssl/cert.pem")
    TLS_KEY: str = os.getenv("TLS_KEY", "ssl/key.pem")

    # -- Auth --
    # Support both JWT_SECRET (gateway-specific) and BOBCLAW_SECRET (shared secret)
    JWT_SECRET: str = os.getenv("JWT_SECRET") or os.getenv("BOBCLAW_SECRET", "")
    # The SHARED secret core also reads (core.config.BOBCLAW_SECRET) — read explicitly
    # (not via the JWT_SECRET fallback) so the gateway→core scope vouch (Neck Beard P3)
    # is keyed on the same value on both sides even when a gateway-only JWT_SECRET is
    # set. Empty ⇒ the vouch is "" ⇒ core fails closed (scope not honored).
    BOBCLAW_SECRET: str = os.getenv("BOBCLAW_SECRET", "")
    BOBCLAW_PASSWORD: str = os.getenv("BOBCLAW_PASSWORD", "")
    TOTP_SECRET: str = os.getenv("TOTP_SECRET", "")
    # Accepted TOTP step tolerance (RFC 6238 §5.2). 0 accepts only the exact
    # current step, so a phone whose clock is off by a single 30s step has a
    # *correct* code rejected; 1 (default) accepts +/- one step. Bounded so a
    # typo cannot widen the acceptance window indefinitely.
    TOTP_VALID_WINDOW: int = _bounded_int_env("BOBCLAW_TOTP_VALID_WINDOW", 1)

    # -- Token lifetimes --
    ACCESS_TOKEN_MINUTES: int = int(os.getenv("ACCESS_TOKEN_MINUTES", "15"))
    REFRESH_TOKEN_DAYS: int = int(os.getenv("REFRESH_TOKEN_DAYS", "90"))
    # Scoped agent (Neck Beard MODE) bearer tokens — standalone, non-refreshable
    # in v0. Longer-lived than the 15-min human access token because a headless
    # agent has no interactive refresh loop yet (Phase 5 adds revocation/refresh).
    AGENT_TOKEN_DAYS: int = int(os.getenv("AGENT_TOKEN_DAYS", "30"))
    PORTAL_TOKEN_DAYS: int = int(os.getenv("PORTAL_TOKEN_DAYS", "30"))

    # -- Agent inner gates (family permission layer) --
    # "strict" (default): agent bearer tokens are face-allow-listed on /ws/chat
    # (_face_denied_for_agent) and default-denied off _AGENT_ALLOWED_ROUTES on
    # REST (auth_middleware). "open": household-trust mode — agent tokens behave
    # like human tokens inside Bob so faces/teams/dispatch work as they did
    # pre-family-layer. Outer auth (JWT, login, TOTP) is untouched either way.
    # PATCH-LATER: "open" is an owner's choice for a household where every
    # member is trusted; it goes away once the scope-authority migration
    # lands. Set the value in .secrets/bobclaw.env;
    # conftest forces "strict" so the denial tests always exercise the gate.
    AGENT_INNER_GATES: str = os.getenv("BOB_AGENT_INNER_GATES", "strict").lower()

    # -- Rate limiting (in-memory; per-process) --
    RATE_LIMIT_PER_MINUTE: int = gateway_rate('gateway.requests')
    RATE_LIMIT_BURST: int = gateway_rate('gateway.burst')

    # -- CORS --
    ALLOWED_ORIGINS: list[str] = [
        origin.strip()
        for origin in os.getenv("ALLOWED_ORIGINS", "").split(",")
        if origin.strip()
    ]

    # -- Upstream services --
    CORE_URL: str = os.getenv("CORE_URL", "http://localhost:7825")
    CLAUDE_PIPELINE_URL: str = os.getenv("CLAUDE_PIPELINE_URL", "http://localhost:7823")

    # -- Database --
    POSTGRES_URL: str = os.getenv(
        "POSTGRES_URL", ""
    )

    # -- Redis (pub/sub for live approval notifications) --
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")

    # -- Logging --
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

    # -- History replay (trailing-N context for conversation continuity) --
    # Transport ceilings for the history fetched per turn, NOT the model budget: core fits the history
    # to the routed backend's real context window (core/context). Set these to 20 / 8192 to restore
    # the old behaviour.
    HISTORY_MESSAGE_COUNT: int = int(os.getenv("BOBCLAW_HISTORY_MESSAGES", "5000"))
    HISTORY_MAX_CHARS: int = int(os.getenv("BOBCLAW_HISTORY_MAX_CHARS", "6000000"))

    # -- Streaming concurrency (per-user cap on simultaneously live chat streams) --
    MAX_CONCURRENT_STREAMS_PER_USER: int = limit_value("gateway.chat_streams")

    # -- Audit logging --
    AUDIT_LOG_ENABLED: bool = os.getenv("AUDIT_LOG_ENABLED", "true").lower() == "true"

    @classmethod
    def validate(cls) -> None:
        """Validate required configuration. Raises ValueError on missing fields."""
        errors = []

        # JWT_SECRET
        if not cls.JWT_SECRET:
            errors.append("JWT_SECRET (or BOBCLAW_SECRET) is required")
        else:
            if len(cls.JWT_SECRET) < 32:
                errors.append("JWT_SECRET must be at least 32 characters")
            if cls.JWT_SECRET.lower() in _SECRET_BLOCKLIST:
                errors.append(f"JWT_SECRET is too common / placeholder: {cls.JWT_SECRET!r}")

        # BOBCLAW_PASSWORD
        if not cls.BOBCLAW_PASSWORD:
            errors.append("BOBCLAW_PASSWORD is required")
        if cls.BOBCLAW_PASSWORD and cls.BOBCLAW_PASSWORD.lower() in _SECRET_BLOCKLIST:
            errors.append(
                f"BOBCLAW_PASSWORD is too common / placeholder: {cls.BOBCLAW_PASSWORD!r}"
            )

        # TOTP_SECRET
        if not cls.TOTP_SECRET:
            errors.append("TOTP_SECRET is required")
        if cls.TOTP_SECRET and len(cls.TOTP_SECRET) < 16:
            errors.append("TOTP_SECRET must be at least 16 characters")
        if cls.TOTP_SECRET and cls.TOTP_SECRET.lower() in _SECRET_BLOCKLIST:
            errors.append(
                f"TOTP_SECRET is too common / placeholder: {cls.TOTP_SECRET!r}"
            )

        if errors:
            raise ValueError(f"Config errors: {'; '.join(errors)}")


config = BoBClawGatewayConfig()
