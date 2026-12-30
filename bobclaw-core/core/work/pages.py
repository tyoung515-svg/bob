"""The pages of Library apps: made self-contained, kept as files that only core touches, and made ready to run."""

import asyncio
import base64
import hashlib
import html
import json
import logging
import mimetypes
import os
import posixpath
import re
import zlib
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from core.execution.models import ExecutionError
from core.portal_resources import ResourceError

from .rules import BAD_TEXT
from .store import SCOPE
from .validation import Problem, invalid, site

logger = logging.getLogger(__name__)

TEXT_LIMIT = 128 * 1024  # page_html, and one file on the PC
PAGE_LIMIT = 5 * 1024 * 1024  # as builder.files.PREVIEW_CAP
KEEP = 20
NEIGHBOURS = 8
SAVED_LIMIT = 512 * 1024
SAVED_KEYS = 200
NEIGHBOUR_TYPES = {".css", ".js", ".mjs", ".json", ".svg", ".txt"}

# A page runs in a frame without an address of its own. There a browser refuses to save and to send a form, so these two
# stand-ins come first. The PC app puts a store that is kept in front of them.
STAND_INS = """<script data-bob>(()=>{
for(const n of['localStorage','sessionStorage']){try{const s=window[n];if(s){s.setItem('__bob','1');s.removeItem('__bob');continue}}catch(_){}
const d=new Map(),a={getItem:k=>d.has(String(k))?d.get(String(k)):null,setItem:(k,v)=>{d.set(String(k),String(v))},removeItem:k=>{d.delete(String(k))},clear:()=>d.clear(),key:i=>[...d.keys()][+i]??null};
try{Object.defineProperty(window,n,{configurable:true,value:new Proxy(a,{get:(o,k)=>k==='length'?d.size:k in o?o[k]:d.get(String(k)),set:(o,k,v)=>(d.set(String(k),String(v)),true),deleteProperty:(o,k)=>(d.delete(String(k)),true),ownKeys:()=>[...d.keys()],getOwnPropertyDescriptor:(o,k)=>d.has(String(k))?{configurable:true,enumerable:true,writable:true,value:d.get(String(k))}:undefined})})}catch(_){}}
const send=(f,b)=>{if(!f.noValidate&&!(b&&b.formNoValidate)&&!f.reportValidity())return;
const e=new SubmitEvent('submit',{bubbles:true,cancelable:true,submitter:b||null});if(f.dispatchEvent(e)&&(b&&b.getAttribute('formmethod')||f.getAttribute('method')||'').toLowerCase()==='dialog'){const d=f.closest('dialog');if(d)d.close(b?b.value:'')}};
const goes=b=>b&&b.form&&!b.disabled&&(b.type==='submit'||b.type==='image');
addEventListener('click',e=>{if(e.defaultPrevented)return;const b=e.target.closest&&e.target.closest('button,input');if(goes(b)){e.preventDefault();send(b.form,b)}});
addEventListener('keydown',e=>{const i=e.target;if(e.key!=='Enter'||e.defaultPrevented||e.isComposing||i.tagName!=='INPUT'||!i.form||[...i.form.elements].some(goes))return;e.preventDefault();send(i.form)});
HTMLFormElement.prototype.requestSubmit=function(b){send(this,b)};
})()</script>"""

# For a page that is opened as a file in a browser, where nothing around it keeps it from the internet.
OFFLINE = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' \
blob: data:; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; connect-src data: blob:; \
worker-src blob: data:; base-uri 'none'; form-action 'none'">"""

LINK = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{name}</title><style>
:root{{color-scheme:light dark;background:canvas;color:canvastext}}
body{{font:18px/1.5 system-ui,sans-serif;margin:0;min-height:90vh;padding:24px;box-sizing:border-box;display:flex;
flex-direction:column;align-items:center;justify-content:center;gap:24px;text-align:center;overflow-wrap:anywhere}}
h1{{font-size:28px;margin:0}}
a{{background:#2d5f4c;color:#fff;text-decoration:none;font-weight:600;font-size:20px;padding:16px 28px;border-radius:12px}}
p{{max-width:30em;margin:0;opacity:.75;font-size:16px}}
</style></head><body><h1>{name}</h1><a href="{url}" rel="noreferrer">Open {site}</a>
<p>This app is a website. If the button does nothing here, say to Bob in the chat: open {name} in my browser.</p></body></html>"""


def link_page(name, url):
    """For an app that is a website, where the website itself cannot be shown."""
    return LINK.format(name=html.escape(name), url=html.escape(url), site=html.escape(site(url)))


def ready(text, first=STAND_INS):
    """The page as it is sent: with the stand-ins first, but after a doctype, which has to stay in front."""
    start = re.match(r"(?:\ufeff|\s|(?><!--.*?-->))*+<!doctype[^>]*>", text, re.I | re.S)
    at = start.end() if start else 0
    return text[:at] + first + text[at:]


def answer(path, text, source, modified_at):
    data = text.encode()
    return dict(
        path=path,
        mime="text/html",
        bytes_b64=base64.b64encode(data).decode(),
        size=len(data),
        truncated=False,
        provenance=dict(source=source, modified_at=modified_at, sha256=hashlib.sha256(data).hexdigest()),
    )


# ---------------------------------------------------------------- one page with everything inside

EMBED = {"link": "href", "script": "src", "img": "src", "audio": "src", "video": "src", "source": "src"}
# These and the others in this file stay fast on a text that is made to slow them down.
CSS_FILE = re.compile(
    r"""(@import\s{0,9})?url\(\s{0,9}(?:"([^"]*)"|'([^']*)'|([^'"()\s]+))\s{0,9}\)|(@import)\s{0,9}(?:"([^"]*)"|'([^']*)')""",
    re.I,
)
MODULE = re.compile(
    r"""(?:^|[\n;])[ \t]*(?:import|export)\b(?:[^;'"()=]{0,1000}?\bfrom)?\s{0,9}(?:"([^"\n]+)"|'([^'\n]+)')"""
)


class Tags(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.lines = [0, *(m.end() for m in re.finditer("\n", text))]
        self.found = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        line, column = self.getpos()
        raw = self.get_starttag_text()
        at = self.lines[line - 1] + column
        self.found.append((tag, {k: v or "" for k, v in attrs}, at, at + len(raw), raw))

    handle_startendtag = handle_starttag


class Fold:
    """`fetch(path)` gives the bytes of a file beside the page, or None. What could not be put in is in `missing`, and
    what the page loads from the internet in `outside`."""

    def __init__(self, fetch):
        self.fetch, self.missing, self.outside = fetch, [], []

    async def get(self, address, folder=""):
        """(path, bytes), or None when the address is not a file or the file is not there."""
        try:
            parts = urlsplit(address.strip())
        except ValueError:
            return None
        if parts.scheme in ("http", "https") or parts.netloc:
            self.outside.append(address.strip())
        elif parts.path and parts.scheme not in ("data", "blob", "about", "javascript"):
            path = posixpath.normpath(posixpath.join(folder, unquote(parts.path)))
            inside = not parts.scheme and not path.startswith(("/", "..")) and "\\" not in path
            data = await self.fetch(path) if inside else None
            if data is not None:
                return path, data
            self.missing.append(path)

    async def style(self, css, folder=""):
        out, last = [], 0
        for m in CSS_FILE.finditer(css):
            got = await self.get(next(filter(None, (m[i] for i in (2, 3, 4, 6, 7))), ""), folder)
            if got and (m[1] or m[5]):  # A style that loads another style stays in two files.
                self.missing.append(got[0])
            elif got:
                out += [css[last : m.start()], f'url("{inline(*got)}")']
                last = m.end()
        return re.sub("</(?=style)", r"<\\/", "".join(out) + css[last:], flags=re.I)

    async def page(self, text):
        out, late, last = [], [], 0
        for tag, a, start, end, raw in Tags(text).found:
            if start < last:
                continue
            body = re.compile(rf"</{tag}\s*>", re.I).search(text, end) if tag in ("script", "style") else None
            inner = text[end : body.start()] if body else ""
            if tag == "style":
                new = await self.style(inner)
                if new != inner:
                    out += [text[last:end], new]
                    last = body.start()
                continue
            if frame := a.get({"iframe": "src", "embed": "src", "object": "data"}.get(tag)):
                if got := await self.get(frame):
                    self.missing.append(got[0])
                continue
            address = a.get(EMBED.get(tag))
            style = tag == "link" and "stylesheet" in a.get("rel", "").lower().split()
            if tag == "script" and a.get("type") == "module" and not address:
                await self.imports(inner)
            if not address or tag == "link" and not style:
                continue
            got = await self.get(address)
            if not got:
                continue
            path, data = got
            if style:
                media = f' media="{html.escape(a["media"])}"' if a.get("media") else ""
                css = await self.style(data.decode("utf-8", "replace"), posixpath.dirname(path))
                new = f"<style{media}>{css}</style>"
            elif tag == "script":
                end = body.end() if body else end
                code = data.decode("utf-8", "replace")
                if a.get("type") == "module":
                    await self.imports(code, posixpath.dirname(path))
                code = re.sub("</(?=script)", r"<\\/", code, flags=re.I).replace("<!--", r"<\!--")
                kind = f' type="{html.escape(a["type"])}"' if a.get("type") else ""
                new = f"<script{kind}>{code}</script>"
                if ("defer" in a or "async" in a) and a.get("type") != "module":
                    late.append(new)
                    new = ""
            else:
                uri = inline(path, data)
                new = re.sub(r"""\ssrcset\s*=\s*("[^"]*"|'[^']*')""", "", raw, flags=re.I)
                new = re.sub(
                    rf"""(\s{EMBED[tag]}\s*=\s*)("[^"]*"|'[^']*'|[^\s>]+)""", lambda m: f'{m[1]}"{uri}"', new, count=1, flags=re.I
                )
            out += [text[last:start], new]
            last = end
        page = "".join(out) + text[last:]
        if late:  # These run when the page is there, in their order.
            at = page.lower().rfind("</body>")
            at = len(page) if at < 0 else at
            page = page[:at] + "".join(late) + page[at:]
        return page

    async def imports(self, code, folder=""):
        """Parts of a program that only a server could hand out."""
        for double, single in MODULE.findall(code):
            if got := await self.get(double or single, folder):
                self.missing.append(got[0])


def inline(path, data):
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


# ---------------------------------------------------------------- what an agent hands over


def problem(code, detail, field=None):
    return Problem(422, code, detail, **(dict(field=field) if field else {}))


def not_html(field):
    return problem("page_not_html", "This is not a web page. Choose a file that ends in .html.", field)


def too_large():
    return problem(
        "page_too_large", "This page is too large. From the PC it can have about 110 KB, with everything in it 5 MB."
    )


def names(items):
    items = [i if len(i) <= 80 else i[:79] + "…" for i in dict.fromkeys(items)]
    return ", ".join(items[:8]) + (f" and {len(items) - 8} more" if len(items) > 8 else "")


async def whole(text, fetch, field):
    """The page with its files inside, or the reason why Bob cannot keep it."""
    if not isinstance(text, str) or not re.search(r"<[a-z!][^<>]*>", text, re.I):
        raise not_html(field)
    try:
        if len(text.encode()) > TEXT_LIMIT:
            raise too_large()
    except UnicodeEncodeError:
        invalid(field, BAD_TEXT)
    fold = Fold(fetch)
    page = await fold.page(text)
    if fold.outside:
        raise problem(
            "page_needs_internet",
            f"This page loads parts from the internet, and pages in Bob have none: {names(fold.outside)}. "
            "Put them into the page itself.",
        )
    if fold.missing:
        raise problem(
            "page_needs_files",
            f"This page needs files that could not be put inside it: {names(fold.missing)}. "
            "Put them into the page itself and try again.",
        )
    if len(page.encode()) > PAGE_LIMIT:
        raise too_large()
    return page


async def alone(path):
    """For a page that came as text: there are no files beside it."""


class NotRead(Exception):
    """What the PC said instead of a file. The agent gets it as it is."""

    def __init__(self, said, value):
        super().__init__("The PC did not read the page.")
        self.said = said
        # Only a step that ran has a result. Without one the person or the PC said no, or nobody has answered yet.
        self.ran = value.get("status") in ("done", "failed") and bool(value.get("result"))
        self.large = value.get("status") == "done" or self.ran and "128 KiB" in said


async def from_pc(path, read):
    """A page on the PC with the files beside it. `read(path)` is the ordinary PC step, with its own questions."""
    if not isinstance(path, str) or not path.lower().endswith((".html", ".htm")):
        raise not_html("page_file")

    async def content(target):
        said = await read(target)
        value = json.loads(said)
        result = value["result"]["payload"]["result"] if value.get("result") else {}
        if value.get("status") != "done" or "content" not in result or result.get("truncated_for_broker"):
            raise NotRead(said, value)
        return result["content"]

    asked = {}

    async def fetch(name):
        kind = posixpath.splitext(name)[1].lower()
        if name not in asked and len(asked) < NEIGHBOURS and kind in NEIGHBOUR_TYPES:
            try:
                asked[name] = (await content(path[: max(path.rfind("/"), path.rfind("\\")) + 1] + name)).encode(errors="replace")
            except NotRead as no:
                if not no.ran:
                    raise
                asked[name] = None
        return asked.get(name)

    try:
        text = await content(path)
    except NotRead as no:
        if no.large:
            raise too_large() from None
        raise
    return await whole(text, fetch, "page_file")


def workspace_page(root, path):
    """An .html file of a Builder project with the files beside it inside. What cannot be put in stays as it is."""
    from core.builder import files

    told = files.preview(root, path)
    if told["mime"] != "text/html" or not told["bytes_b64"]:
        return told

    async def fetch(name):
        try:
            beside = files.preview(root, posixpath.join(posixpath.dirname(path), name))
        except (ExecutionError, ResourceError, OSError):
            return None
        return base64.b64decode(beside["bytes_b64"]) if beside["bytes_b64"] else None

    try:
        text = ready(asyncio.run(Fold(fetch).page(base64.b64decode(told["bytes_b64"]).decode())))
    except Exception as exc:  # Whatever is odd about the page, it can still be shown.
        logger.warning("A Builder page is shown as it is (%s)", type(exc).__name__)
        return told
    return told if len(text.encode()) > PAGE_LIMIT else answer(path, text, "workspace", told["provenance"]["modified_at"])


# ---------------------------------------------------------------- the files


def folder(owner, id):
    from core.tool_jobs import service

    key = hashlib.sha256(f"{owner}\0{id}".encode()).hexdigest()[:32]
    return Path(service.lane_root()) / "library-pages" / key


def put(target, data):
    target.parent.parent.mkdir(mode=0o700, exist_ok=True)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    beside = target.with_name(f".{uuid4().hex}")
    try:
        with open(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        beside.replace(target)
    finally:
        beside.unlink(missing_ok=True)


def load(owner, id, page):
    """The text of a kept page, or None when there is none or its file is gone."""
    if not page:
        return None
    try:
        return (folder(owner, id) / f"{page['sha256']}.html").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


async def keep(store, id, text):
    """The record of a page, and what stores its text: call that when the change itself is accepted, so that a refused one
    leaves no file. The text itself is in no change, no waiting card and no history."""
    data = text.encode()
    sha = hashlib.sha256(data).hexdigest()
    now = ((await store.current("app", id))[0] or {}).get("page")
    last = await store.conn.fetchval(
        f"SELECT max((after_item->'page'->>'version')::int) FROM work_changes WHERE {SCOPE} AND kind='app' AND id=$3",
        *store.key,
        id,
    )
    waiting = await store.conn.fetch(
        """SELECT details#>>'{fields,page,sha256}' AS sha,(details#>>'{fields,page,version}')::int AS version
        FROM approvals WHERE user_id=$1 AND action_type='work_change' AND status='pending' AND details->>'id'=$2""",
        store.owner,
        id,
    )
    used = {sha, now and now["sha256"], *(r["sha"] for r in waiting)}

    def write():
        here = folder(store.owner, id)
        put(here / f"{sha}.html", data)
        kept = sorted(here.glob("*.html"), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in kept[KEEP:]:
            if old.stem not in used:
                old.unlink(missing_ok=True)

    if not now or now["sha256"] != sha:
        version = max(last or 0, now["version"] if now else 0, *(r["version"] or 0 for r in waiting)) + 1
        now = dict(version=version, sha256=sha, size=len(data), at=datetime.now(UTC).isoformat(timespec="seconds"))
    return now, lambda: asyncio.to_thread(write)


# ---------------------------------------------------------------- what was typed in a page


def saved(owner, id):
    try:
        return json.loads((folder(owner, id) / "saved.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError) as exc:  # A damaged file must not keep the page from opening.
        if isinstance(exc, ValueError):
            logger.warning("What was typed in a page of the Library cannot be read any more")
        return dict(rev=0, store={})


def merge(owner, id, change):
    """Put what one window changed into what is kept, key by key, so two windows do not wipe each other."""
    new, gone = (change.get("set", {}), change.get("remove", [])) if isinstance(change, dict) else (None, None)
    if (
        not isinstance(new, dict)
        or not isinstance(gone, list)
        or change.keys() - {"set", "remove"}
        or any(not isinstance(text, str) for text in (*new.values(), *gone))
    ):
        raise ExecutionError("invalid_args", 422, "Check these values and try again.")
    now = saved(owner, id)
    store = {k: v for k, v in now["store"].items() if k not in frozenset(gone)}
    # Half of an emoji, as a page can cut it, is no text that every app can read again.
    store |= {k.encode(errors="replace").decode(): v.encode(errors="replace").decode() for k, v in new.items()}
    size = sum(len(k.encode()) + len(v.encode()) for k, v in store.items())
    if size > SAVED_LIMIT or len(store) > SAVED_KEYS:
        raise ExecutionError("saved_too_large", 413, "This app has no room left for more data.")
    rev = now["rev"] + (store != now["store"])
    if rev > now["rev"]:
        put(folder(owner, id) / "saved.json", json.dumps(dict(rev=rev, store=store), ensure_ascii=False).encode())
    return dict(rev=rev, size=size)


def packed(value):
    """The way from the gateway to core: 1 MB at most, and there a key named "limit" would be read as a number."""
    return base64.b64encode(zlib.compress(json.dumps(value).encode())).decode()


def unpacked(text):
    return json.loads(zlib.decompress(base64.b64decode(text)))
