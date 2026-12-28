"""The owner's own time zone. Their apps send it with every calendar request; nobody has to set it."""
from contextvars import ContextVar
from datetime import datetime, timezone
import logging
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
# The zone for the turn being answered. None means nobody knows it.
current = ContextVar("owner_zone", default=None)
# Gateway memory: owner -> device -> zone. The None device is the one that asked last.
SEEN = {}


def valid(name):
    try:
        return ZoneInfo(name).key
    except (KeyError, TypeError, ValueError, OSError):
        return None


def tz(name=None):
    name = valid(name or current.get())
    return ZoneInfo(name) if name else None


def device(claims):
    """Each phone is itself, all PCs are one. A messenger or a wake-up has no clock of its own."""
    if not claims or claims.get("token_type") == "channel":
        return claims.get("channel_account_stated") if claims and claims.get("channel_kind") == "app" else None
    return "pc"


def remember(owner, claims, name):
    if name := valid(name):
        SEEN.setdefault(owner, {}).update({device(claims): name, None: name})


async def known(pool, lane, owner, claims):
    """The zone of the device that is asking, else the last one seen, else the one most calendar entries have."""
    seen = SEEN.get(owner)
    if seen:
        return seen.get(device(claims)) or seen[None]
    try:
        # An agent that did not know the zone wrote UTC, so UTC says nothing about where the owner is.
        return valid(await pool.fetchval(
            """SELECT data->>'zone' FROM work_entries WHERE lane=$1 AND owner=$2 AND NOT deleted
               AND data->>'zone' NOT IN ('UTC','Etc/UTC')
               GROUP BY 1 ORDER BY count(*) DESC, max(created_at) DESC LIMIT 1""", lane, owner))
    except Exception as exc:
        logger.warning("The owner's time zone could not be read (%s)", type(exc).__name__)
        return None


def local(text, zone=None):
    """A clock time without an offset is the owner's, also across a clock change. Anything else stays as it is."""
    try:
        at = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return text
    here = tz(zone)
    return at.replace(tzinfo=here).isoformat() if here and len(text) > 10 and at.tzinfo is None else text


def line():
    """For the system prompt. Date only: a time would change the prompt, and lose its cache, on every turn."""
    here = tz()
    now = datetime.now(here or timezone.utc)
    day = f"{now:%A} {now:%Y-%m-%d}"
    if here is None:
        return (f"Owner's date: unknown, because their time zone is unknown. The server's date is {day} in UTC; the owner "
                "may already be in another day. Ask for their city or time zone before you use a local day or clock time.")
    offset = f"{now:%z}"
    return (f"Owner's date: {day}. Their time zone, from their app or calendar: {here.key}, now UTC{offset[:3]}:{offset[3:5]}. Today, tomorrow and clock "
            "times mean this zone. For the time of day use a clock tool; datetime_calc and get_server_time answer in this zone.")
