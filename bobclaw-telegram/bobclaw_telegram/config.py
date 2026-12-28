"""bobclaw-telegram — env-driven configuration (fail-closed).

Values come from the process environment first, then ``.secrets/bobclaw.env``
at the repo root (the same shared env file the gateway uses; CRLF-tolerant
because it is shared with Windows tooling).

- ``TELEGRAM_BOT_TOKEN`` (required) — BotFather token.
- ``TELEGRAM_ALLOWED_USERS`` (required) — comma-separated *numeric* Telegram
  user ids. Fail-closed: empty, missing, or any non-numeric entry is a fatal
  startup error. Usernames are never accepted.
- ``BOBCLAW_GATEWAY`` (optional, default ``127.0.0.1:7836``).
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = _REPO_ROOT / ".secrets" / "bobclaw.env"
DEFAULT_GATEWAY = "127.0.0.1:7836"

# Fixed refusal text for non-allowlisted users (no details leaked).
NOT_AUTHORIZED_REPLY = "not authorized"


class ConfigError(ValueError):
    """Missing/invalid configuration — startup must refuse to run."""


@dataclass(frozen=True)
class Config:
    bot_token: str = field(repr=False)
    allowed_users: frozenset[int]
    gateway: str = field(default=DEFAULT_GATEWAY)
    channel_directory: Path | None = None
    approvals: str | None = None
    kind: str = 'telegram'

    def is_allowed(self, user_id: object) -> bool:
        """Auth gate: allowlisted numeric user ids only — never usernames.

        A string that merely *looks* numeric (or a username) is refused: the
        gate compares the integer id Telegram asserts, nothing else.
        """
        return isinstance(user_id, int) and not isinstance(user_id, bool) \
            and user_id in self.allowed_users


def _parse_allowed_users(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ConfigError(
                f"TELEGRAM_ALLOWED_USERS: {part!r} is not a numeric user id "
                "(usernames are never accepted)"
            )
        ids.add(int(part))
    if not ids:
        raise ConfigError(
            "TELEGRAM_ALLOWED_USERS is required and must list at least one "
            "numeric Telegram user id (fail-closed)"
        )
    return frozenset(ids)


def _read_env_file(env_file: Path | str) -> dict[str, str]:
    from dotenv import dotenv_values
    path = Path(env_file)
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    except OSError as exc:
        raise ConfigError(f"cannot read env file {path}: {exc}")
    return {k: v for k, v in dotenv_values(stream=io.StringIO(text)).items() if v is not None}


def load_config(
    environ: dict[str, str] | None = None,
    env_file: Path | str = ENV_FILE,
) -> Config:
    """Build the config or raise ConfigError. Process env wins over the file."""
    env = os.environ if environ is None else environ
    if env.get('BOB_CHANNEL_LANE'):
        # Packaged entry is selected BEFORE any source env/password handling.
        import json
        import re
        lane = env['BOB_CHANNEL_LANE']
        if not re.fullmatch('[a-z][a-z0-9-]{0,31}', lane):
            raise ConfigError('Invalid channel lane.')
        kind = env.get('BOB_CHANNEL_KIND', 'telegram')
        if kind not in {'telegram', 'discord'}:
            raise ConfigError('Invalid channel kind.')
        directory = Path('/var/lib/bob-channels') / lane / kind
        control = json.loads((Path('/etc/bob/channels') / lane / (kind+'.json')).read_text())
        if not control.get('enrolled') or not (directory / 'bearer').is_file():
            raise ConfigError('Channel is not enrolled.')
        token = (directory / 'bot-token').read_text().strip()
        return Config(token, frozenset(), '127.0.0.1:' + str(control['gateway_port']), directory, control['approvals'], kind)
    file_vals = _read_env_file(env_file)

    def _get(key: str, default: str = "") -> str:
        return (env.get(key) or file_vals.get(key) or default).strip()

    bot_token = _get("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        raise ConfigError(
            "TELEGRAM_BOT_TOKEN is required (set it in the environment or "
            f"{ENV_FILE})"
        )
    allowed_users = _parse_allowed_users(_get("TELEGRAM_ALLOWED_USERS"))
    gateway = _get("BOBCLAW_GATEWAY", DEFAULT_GATEWAY) or DEFAULT_GATEWAY
    return Config(bot_token=bot_token, allowed_users=allowed_users, gateway=gateway)
