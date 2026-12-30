"""Apps of the Library that are a website or a page, from the agent's tool to what a phone and a PC get."""

import asyncio
import base64
import html
import json
import sys
import time
from uuid import UUID, uuid4

import pytest
from core.builder.service import Builder
from core.execution import chat_records, timer_context
from core.execution.attention import describe
from core.execution.models import Authority, ExecutionError
from core.portal_resources import register_project_folder
from core.tools import pc_tools
from core.tools.shared_work import work_change, work_read
from core.work import pages
from core.work.store import transaction
from core.work.validation import Problem, found_address, web_address
from tests import test_wake_turns_postgres as turns
from tests import test_work_2_postgres as work
from tests.test_detached_turns_postgres import new_broker
from tests.test_look_api import context
from tests.test_work_1_postgres import headers, phone_token
from tests.test_pc_link import linked, phone_pc, waiting  # noqa: F401

db, core, api, execution_app = turns.db, turns.core, work.api, work.execution_app
call = work.call
pytestmark = pytest.mark.asyncio
SITE = "https://planner.example.com/week"
NOT_AN_ADDRESS = "This is not a web address. Paste the whole link."


@pytest.fixture
def agent(db, monkeypatch):
    """Set whether the agent's turn may change things without asking."""
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    token = timer_context.current.set(dict(context(scope), may_change=True))
    yield lambda may: timer_context.current.set(dict(context(scope), may_change=may))
    timer_context.current.reset(token)


async def tool(action, id=None, **fields):
    return await work_change.ainvoke(dict(kind="app", action=action, id=id, fields=fields))


async def app(api, id):
    return next(a for a in (await call(api, "GET", "/library"))["items"] if a["id"] == id)


async def preview(db, **args):
    pool, scope = db
    page = await Builder(pool).command(Authority(scope.lane, scope.owner, scope.owner, {}, "portal"), "builder.preview", args)
    return page, page["bytes_b64"] and base64.b64decode(page["bytes_b64"]).decode()


@pytest.fixture
def kept(tmp_path, monkeypatch):
    """The folder of the server where the pages are."""
    monkeypatch.setattr("core.tool_jobs.service.lane_root", lambda: tmp_path)
    return tmp_path / "library-pages"


@pytest.fixture
def pc(monkeypatch):
    """A PC whose files are given. A file may also be the whole answer of the PC step."""
    files, asked = {}, []

    async def invoke(operation, args, key):
        assert operation == "pc.read" and list(args) == ["path"]
        asked.append(args["path"])
        found = files.get(args["path"], dict(status="failed", result=receipt(status="failed", reason="No such file")))
        return json.dumps(found if isinstance(found, dict) else dict(status="done", result=receipt(status="done", content=found)))

    monkeypatch.setattr(pc_tools, "invoke", invoke)
    files["asked"] = asked
    return files


def receipt(**result):
    return dict(payload=dict(result=result), signature="ab")


async def page_of(db, id="old", **fields):
    """An app with a page, as the server keeps it."""
    page = dict(version=1, sha256="a" * 64, size=5, at="2026-12-30T00:00:00+00:00")
    async with transaction(db[0], db[1].lane, db[1].owner) as store:
        await store.write("app", "create", id, dict(name="Old", page=page, **fields))
    return page


@pytest.mark.parametrize("given, kept", [
    ("example.com/x", "https://example.com/x"), (" HTTP://Example.com/A?b=1#c ", "http://Example.com/A?b=1#c"),
    ("https://ร้าน.example/เมนู", "https://ร้าน.example/เมนู"), ("http://nas:8080", "http://nas:8080"),
    ("http://[::1]:3000/", "http://[::1]:3000/"), ("192.168.1.5:3000", "https://192.168.1.5:3000"),
    ("", None), (None, None), ("https://e.com/" + "x" * 1986, "https://e.com/" + "x" * 1986),
])
async def test_web_addresses_that_are_kept(given, kept):
    assert web_address(given) == kept


@pytest.mark.parametrize("given", [
    "meal planner", "planner", "https://", "https://user:secret@example.com", "https://user@example.com", "javascript:alert(1)",
    "javascript://example.com/%0aalert(1)", "file:///C:/page.html", "ftp://example.com", "mailto:me@example.com",
    "https://example.com and more", "https://exam\nple.com", "https://example.com:port", "https://good.com\\.bad.com",
    "https://a..com", "https://e.com/" + "x" * 1987, 7, ["https://example.com"], "https://example.com/\u202egpj.exe",
    "https://docs.example.com/d/1a2b…", "https://docs.example.com/d/1a2b...",
])
async def test_what_is_not_a_web_address(given):
    with pytest.raises(Problem) as refused:
        web_address(given)
    assert refused.value.status == 422
    assert refused.value.body == dict(error=dict(code="url_not_valid", detail=NOT_AN_ADDRESS), field="url")


async def test_one_address_in_a_text():
    assert found_address("Plans the week: https://planner.example.com/week.") == SITE
    assert found_address(f"[Planner]({SITE}) and again {SITE}/") in (SITE, SITE + "/")
    assert found_address("See www.example.com/a_(b)!") == "https://www.example.com/a_(b)"
    for text in ("", "Uses Node.js", f"{SITE} or https://other.example.com", "https://", "see http://"):
        assert found_address(text) is None, text


async def test_a_link_becomes_an_app_that_opens(db, api, agent):
    made = await tool("create", name="Meal planner", url="planner.example.com/week", summary="Plans the week")
    assert made["done"] and made["open"] == f"pc_window action=show page=app:{made['id']}"
    item = await app(api, made["id"])
    assert (item["url"], item["page"], item["opens"], item["app"]) == (SITE, None, "anywhere", None)
    assert "found_url" not in item

    page, text = await preview(db, library_id=made["id"])
    assert page["mime"] == "text/html" and page["size"] == len(text.encode()) and not page["truncated"]
    assert f'href="{SITE}"' in text and ">Open planner.example.com</a>" in text
    say = "This app is a website. If the button does nothing here, say to Bob in the chat: open Meal planner in my browser."
    assert f"<p>{say}</p>" in text
    # The frame around it can be white while the PC is dark, so the page brings the background that fits its text.
    assert ":root{color-scheme:light dark;background:canvas;color:canvastext}" in text
    assert (await preview(db, library_id=made["id"]))[0] == page  # The picture of an app names this checksum.

    await tool("change", made["id"], name='<b>"A"</b>', url="https://example.com/?a=1&b=<2>")
    text = (await preview(db, library_id=made["id"]))[1]
    assert "<b>" not in text and html.escape('<b>"A"</b>') in text and 'href="https://example.com/?a=1&amp;b=&lt;2&gt;"' in text

    refused = await tool("change", made["id"], url="meal planner")
    assert not refused["done"] and refused["error"] == dict(code="url_not_valid", detail=NOT_AN_ADDRESS)
    undone = await work_change.ainvoke(dict(kind="app", action="undo"))
    assert undone["done"] and (await app(api, made["id"]))["url"] == SITE
    gone = await tool("delete", made["id"])
    assert gone["done"] and "open" not in gone
    with pytest.raises(ExecutionError, match="not_found"):
        await preview(db, library_id=made["id"])
    assert "open" not in await tool("create", name="Only an idea")
    told = await tool("create", name="Page", page=dict(sha256="b" * 64))
    assert told["error"]["code"] == "invalid_args" and told["field"] == "page" and "url (the address" in told["allowed"]


async def test_fields_sent_as_text_count_too(db, api, agent):
    said = await work_change.ainvoke(dict(kind="app", action="create", fields='{"name": "Recipes", "url": "food.example"}'))
    assert (await app(api, said["id"]))["url"] == "https://food.example"
    for wrong in ("Recipes", "[1]"):
        with pytest.raises(ValueError, match="valid dictionary"):
            await work_change.ainvoke(dict(kind="app", action="create", fields=wrong))
    # What the model reads about the field is as before.
    assert {"type": "object", "additionalProperties": True} in work_change.args["fields"]["anyOf"]


async def test_the_card_says_the_address(db, api, agent):
    made = await tool("create", name="Meal planner")
    agent(False)
    waiting = await tool("change", made["id"], url="planner.example.com/week")
    assert waiting["waiting"] and "open" not in waiting and (await app(api, made["id"]))["url"] is None
    details = work.decode(await db[0].fetchval("SELECT details FROM approvals"))
    facts = describe("approval", dict(action_type="work_change", details=details))["facts"]
    assert {"label": "Web address", "value": SITE + " (was no web address)"} in facts
    await call(api, "POST", f"/approvals/{waiting['approval_id']}/decide", dict(decision="approve"))
    assert (await app(api, made["id"]))["url"] == SITE


async def test_an_old_record_offers_the_address_in_its_text(db, api, agent):
    pool, scope = db
    old = '{"name":"Old","kind":"app","status":"ready","summary":"%s","icon":null,"project_id":null,"has_command":%s}'
    for id, summary, command in (("a", f"Open {SITE} there.", "false"), ("b", SITE, "true"), ("c", "No link", "false")):
        await pool.execute(
            "INSERT INTO work_library(lane,owner,id,revision,data,created_by) VALUES($1,$2,$3,0,$4,'{}')",
            scope.lane, scope.owner, id, old % (summary, command))
    a, b, c = [await app(api, id) for id in "abc"]
    assert a["found_url"] == SITE and a["opens"] is None and a["url"] is a["page"] is None
    assert "found_url" not in b and b["opens"] == "pc" and "found_url" not in c
    rows = {r["id"]: r for r in (await work_read.ainvoke(dict(kind="library")))["items"]}
    assert rows["a"]["hint"] == "Set url to this address with work_change if the person wants to open it."
    assert "hint" not in rows["b"] and "hint" not in rows["c"]
    saved = await tool("change", "a", url=rows["a"]["found_url"])
    assert saved["done"] and saved["open"] and "found_url" not in await app(api, "a")


async def test_the_website_replaces_the_page_and_undo_brings_it_back(db, api):
    page = await page_of(db)
    changed = await call(api, "PATCH", "/library/old", dict(url="planner.example.com/week"))
    assert changed["note"] == "The website replaces the page. Undo brings the page back."
    assert (changed["item"]["url"], changed["item"]["page"]) == (SITE, None)
    again = await call(api, "PATCH", "/library/old", dict(url=SITE + "2"))
    assert "note" not in again
    # Never both: the address was changed again, so the page can only come back after that is undone.
    refused = await call(api, "POST", "/work/undo", dict(change_id=changed["change_id"]), 409)
    assert refused["error"]["code"] == "nothing_to_undo" and (await app(api, "old"))["page"] is None
    await call(api, "POST", "/work/undo", dict(change_id=again["change_id"]))
    back = await call(api, "POST", "/work/undo", dict(change_id=changed["change_id"]))
    assert (back["item"]["url"], back["item"]["page"], back["left"]) == (None, page, [])
    await call(api, "PATCH", "/library/old", dict(url=SITE))
    async with transaction(db[0], db[1].lane, db[1].owner) as store:
        result = await store.write("app", "change", "old", dict(page=dict(page, version=2)))
    assert result["note"] == "The page replaces the website. Undo brings the website back."


async def test_apps_and_older_apps(db, api, monkeypatch, tmp_path):
    """The PC app through the broker, and an app from before that sends the fields it knows."""
    broker = new_broker(api, monkeypatch, tmp_path)
    refusal = sys.modules[type(broker).__module__].BrokerError

    async def pc(op, **kw):
        return await asyncio.to_thread(broker._handlers[op], kw)

    made = await pc("library.create", id="site", name="Planner", url="planner.example.com/week")
    assert made["item"]["url"] == SITE
    with pytest.raises(refusal) as wrong:
        await pc("library.change", id="site", url="my planner")
    assert (wrong.value.code, wrong.value.detail) == ("url_not_valid", NOT_AN_ADDRESS)
    assert wrong.value.work_fields == dict(field="url")
    for old in (dict(name="Week planner", summary="New", revision=made["item"]["revision"]),
                dict(used_at="2026-12-30T03:00:00Z"), dict(id="site", name="again", has_command=False)):
        method, path, status = ("POST", "/library", 200) if "id" in old else ("PATCH", "/library/site", 200)
        assert (await call(api, method, path, old, status))["item"]["url"] == SITE
    assert (await pc("library.change", id="site", url=None))["item"]["opens"] is None
    for method, path in (("POST", "/library"), ("PATCH", "/library/site")):
        refused = await call(api, method, path, dict(name="x", page=dict(sha256="b" * 64)), 422)
        assert refused["error"]["code"] == "invalid_args" and refused["field"] == "page"


async def test_an_import_is_not_confused_by_a_website(db, api):
    await call(api, "POST", "/library", dict(id="site", name="Planner", url=SITE), 201)
    moved = await call(api, "POST", "/work/import", dict(zone="UTC", library=[dict(id="page", name="Page", launch="open_result")]))
    assert moved["moved"]["library"] == 1 and not moved["kept"]


@pytest.mark.parametrize("wrong", [
    dict(sha256="../../etc/passwd"), dict(sha256="A" * 64), dict(sha256="a" * 64 + "\n"), dict(sha256=None), dict(size="5"),
    dict(version=None), dict(more=1), "a page",
])
async def test_only_a_page_bob_stored_is_kept(db, wrong):
    page = dict(version=1, sha256="a" * 64, size=5, at="2026-12-30T00:00:00+00:00")
    async with transaction(db[0], db[1].lane, db[1].owner) as store:
        with pytest.raises(Problem) as refused:
            await store.write("app", "create", "app", dict(name="App", page={**page, **wrong} if type(wrong) is dict else wrong))
    assert refused.value.body["field"] == "page"


# ---------------------------------------------------------------- pages kept in Bob

PAGE = "<!doctype html><title>Week</title><form><input></form>"


async def test_a_page_as_text_is_kept_and_opens(db, api, agent, kept):
    made = await tool("create", name="Week", page_html=PAGE)
    assert made["done"] and made["open"] == f"pc_window action=show page=app:{made['id']}"
    item = await app(api, made["id"])
    page = item["page"]
    assert item["opens"] == "anywhere" and item["url"] is None
    assert page.keys() == {"version", "sha256", "size", "at"} and page["version"] == 1 and page["size"] == len(PAGE)
    file, = kept.glob("*/*")
    assert file.read_text() == PAGE and file.name == page["sha256"] + ".html"
    assert [f.stat().st_mode & 0o777 for f in (kept, file.parent, file)] == [0o700, 0o700, 0o600]

    shown, text = await preview(db, library_id=made["id"])
    assert text == "<!doctype html>" + pages.STAND_INS + PAGE[15:]
    assert shown["mime"] == "text/html" and shown["size"] == len(text.encode())
    assert shown["provenance"]["sha256"] == pages.hashlib.sha256(text.encode()).hexdigest()
    # Nothing but the page's file has the text.
    for table in ("work_library", "work_changes"):
        assert "<form>" not in str([tuple(r) for r in await db[0].fetch(f"SELECT * FROM {table}")])

    assert (await tool("change", made["id"], page_html=PAGE))["change_id"] is None  # The same page again.
    # A model that fills in every field with null has not said anything about the page.
    await tool("change", made["id"], summary="Plans", page_html=None, page_file=None)
    assert (await app(api, made["id"]))["page"] == page
    second = await tool("change", made["id"], page_html=PAGE + "2")
    assert (await app(api, made["id"]))["page"]["version"] == 2 and "note" not in second
    website = await tool("change", made["id"], url=SITE)
    assert website["note"] == "The website replaces the page. Undo brings the page back."
    await work_change.ainvoke(dict(kind="app", action="undo"))
    assert (await preview(db, library_id=made["id"]))[1].endswith("</form>2")
    await work_change.ainvoke(dict(kind="app", action="undo"))
    assert (await app(api, made["id"]))["page"] == page
    third = await tool("change", made["id"], page_html=PAGE + "3")
    assert third["done"] and (await app(api, made["id"]))["page"]["version"] == 3

    # A page whose file is gone is not brought back by an undo, and is there again when it is saved once more.
    file.unlink()
    refused = await work_change.ainvoke(dict(kind="app", action="undo"))
    assert refused["error"] == dict(code="nothing_to_undo", detail="Bob no longer keeps that version of the page. Nothing was changed.")
    assert (await app(api, made["id"]))["page"]["version"] == 3
    now = file.with_name((await app(api, made["id"]))["page"]["sha256"] + ".html")
    now.unlink()
    assert (await tool("change", made["id"], page_html=PAGE + "3"))["change_id"] is None
    assert (await preview(db, library_id=made["id"]))[1].endswith("</form>3")
    await call(api, "PATCH", "/library/" + made["id"], dict(page=None), 422)
    await tool("delete", made["id"])
    with pytest.raises(ExecutionError, match="not_found"):
        await preview(db, library_id=made["id"])


@pytest.mark.parametrize("may", [True, False])
async def test_a_refused_app_leaves_no_file(db, api, agent, kept, may):
    agent(may)
    for wrong in (dict(name=""), dict(name="Week", status="someday")):
        assert (await tool("create", page_html=PAGE, **wrong))["error"]["code"] == "invalid_args"
    await tool("change", "nobody", page_html=PAGE)
    assert not kept.exists()
    await tool("create", id="week", name="Week", page_html=PAGE)
    assert len(list(kept.glob("*/*.html"))) == 1


async def test_only_an_agent_with_the_window_is_told_to_use_it(db, api, agent, kept, monkeypatch):
    from core.tools.memory_tools import memory_tool_face_id

    token = memory_tool_face_id.set("planner")
    try:
        site = await tool("create", name="Planner", url=SITE)
        page = await tool("create", name="Week", page_html=PAGE)
    finally:
        memory_tool_face_id.reset(token)
    assert site["open"] == f"pc_open path={SITE}"
    assert page["open"] == "You cannot open it here. Say: Library, Week, Open (on the phone Explore), or ask the Assistant."


async def test_a_waiting_page(db, api, agent, kept):
    agent(False)
    waiting = await tool("create", id="week", name="Week", page_html=PAGE + "x" * 5000)
    assert waiting["waiting"]
    details = await db[0].fetchval("SELECT details::text FROM approvals")
    assert "<form>" not in details and "page_html" not in details
    facts = describe("approval", dict(action_type="work_change", details=json.loads(details)))["facts"]
    assert {"label": "Page", "value": "a page of 5 KB"} in facts
    await call(api, "POST", f"/approvals/{waiting['approval_id']}/decide", dict(decision="approve"))
    assert (await preview(db, library_id="week"))[1].endswith("xxx")

    # The newest twenty stay, and the one that is used and the one that waits, however old they are.
    waiting = await tool("change", "week", page_html=PAGE + "waits")
    agent(True)
    for n in range(24):
        # Kept but not used by the app, as when the change itself is refused afterwards.
        async with transaction(db[0], db[1].lane, db[1].owner) as store:
            await (await pages.keep(store, "week", PAGE + str(n)))[1]()
        await asyncio.sleep(0.002)
    left = [f.read_text() for f in kept.glob("*/*.html")]
    assert len(left) == 22 and PAGE + "waits" in left and PAGE + "x" * 5000 in left
    assert PAGE + "23" in left and PAGE + "4" in left and PAGE + "3" not in left
    await call(api, "POST", f"/approvals/{waiting['approval_id']}/decide", dict(decision="approve"))
    assert (await preview(db, library_id="week"))[1].endswith("waits")


@pytest.mark.parametrize("fields, code, detail", [
    (dict(page_html="Just words"), "page_not_html", "This is not a web page. Choose a file that ends in .html."),
    (dict(page_html=7), "page_not_html", None),
    (dict(page_html=""), "page_not_html", None),
    (dict(page_file="C:\\notes.txt"), "page_not_html", "This is not a web page. Choose a file that ends in .html."),
    (dict(page_file="words.html"), "page_not_html", None),
    (dict(page_html="<p>" + "ก" * 43700), "page_too_large",
     "This page is too large. From the PC it can have about 110 KB, with everything in it 5 MB."),
    (dict(page_file="large.html"), "page_too_large", None),
    (dict(page_file="cut.html"), "page_too_large", None),
    (dict(page_html='<img src="a.png"><script src="/b.js"></script><img src="a.png"><style>@import "c.css"</style>'
                    '<div style=""></div><script type="module">import x from "./d.js"</script><iframe src="C:\\e.html"></iframe>'),
     "page_needs_files", "This page needs files that could not be put inside it: a.png, /b.js, c.css, d.js, \\e.html. "
     "Put them into the page itself and try again."),
    (dict(page_html='<link rel="stylesheet" href="https://cdn.example.com/a.css"><link rel="icon" href="gone.ico">'
                    '<script src="//cdn.example.com/b.js"></script><style>p{background:url(http://c.example.com/c.png)}</style>'),
     "page_needs_internet", "This page loads parts from the internet, and pages in Bob have none: "
     "https://cdn.example.com/a.css, //cdn.example.com/b.js, http://c.example.com/c.png. Put them into the page itself."),
    (dict(page_html=PAGE, url=SITE), "invalid_args", "Send one of url, page_html and page_file."),
    (dict(page_html=PAGE, page_file="a.html"), "invalid_args", None),
    (dict(page_html=PAGE, sha256="x"), "invalid_args", None),
    (dict(page_html="<p>\ud800"), "invalid_args", None),
])
async def test_what_cannot_be_a_page(db, api, agent, kept, pc, fields, code, detail):
    pc["words.html"] = "Just words"
    pc["large.html"] = dict(status="failed", result=receipt(status="failed", reason="File exceeds the 128 KiB whole-file read limit"))
    pc["cut.html"] = dict(status="done", result=receipt(status="done", content="<p>", truncated_for_broker=True))
    before = await tool("create", id="app", name="App", summary="Same")
    for told in (await tool("change", "app", **fields), await tool("create", name="New", **fields)):
        assert not told["done"] and told["error"]["code"] == code
        assert detail in (None, told["error"]["detail"])
    items = (await call(api, "GET", "/library"))["items"]
    assert [(i["id"], i["revision"], i["page"]) for i in items] == [("app", before["revision"], None)]
    assert not list(kept.glob("*/*")) or "sha256" in fields


async def test_a_page_with_files_beside_it_on_the_pc(db, api, agent, kept, pc):
    folder = "C:\\Users\\me\\week\\"
    pc.update({
        folder + "Week.HTML": """<!doctype html><html><head><link rel="stylesheet" href="css/style.css?v=2" media="screen">
<script src="./app.js" defer></script></head><body><img src='css/leaf.svg'><a href="more.html">More</a></body></html>""",
        folder + "css/style.css": "li{background:url( leaf.svg )} /* </style> */",
        folder + "css/leaf.svg": "<svg/>",
        folder + "app.js": "const end = '</script>', open = '<!--'",
    })
    made = await tool("create", id="week", name="Week", page_file=folder + "Week.HTML")
    assert made["done"] and len(pc["asked"]) == len(set(pc["asked"])) == 4
    text = (await preview(db, library_id="week"))[1]
    leaf = "data:image/svg+xml;base64," + base64.b64encode(b"<svg/>").decode()
    assert f'<style media="screen">li{{background:url("{leaf}")}} /* <\\/style> */</style>' in text
    assert f'<img src="{leaf}">' in text and '<a href="more.html">' in text
    # A deferred script runs when the page is there.
    assert text.endswith("<script>const end = '<\\/script>', open = '<\\!--'</script></body></html>")

    pc[folder + "many.html"] = "<p>" + "".join(f"<script src={n}.js></script>" for n in range(9))
    pc.update({f"{folder}{n}.js": f"/* {n} */" for n in range(9)})
    told = await tool("change", "week", page_file=folder + "many.html")
    assert told["error"]["code"] == "page_needs_files" and ": 8.js. Put" in told["error"]["detail"]


@pytest.mark.parametrize("answer", [
    dict(status="parked", end_turn=True, parked=dict(kind="pc_request", id="a"), summary="Read a file on your PC"),
    dict(status="denied", detail="You said no."), dict(status="stopped", detail="Nothing ran."),
    dict(status="failed", error=dict(code="pc_app_closed", detail="Your PC app is closed.")),
])
async def test_the_answer_of_the_pc_comes_back_as_it_is(db, api, agent, kept, pc, answer):
    pc["a.html"] = answer
    pc["b.html"] = '<script src="b.js"></script>'
    pc["b.js"] = answer
    for name in ("a.html", "b.html"):
        assert json.loads(await tool("create", name="New", page_file=name)) == answer
    assert not (await call(api, "GET", "/library"))["items"] and not kept.exists()


async def test_the_words_of_the_pc_app(linked):  # noqa: F811
    """The same with the real queue and a signed answer."""
    from core.tools.pc_tools import pc_result

    async def read(path):
        return pc_result(await linked.ask("pc.read", dict(path=path)))

    async def answered(files):
        for name, content in files:
            row = await waiting(linked, task)
            assert row["args"] == dict(path=name)
            await linked.app.claim(row)
            await linked.app.finish(row, content=content, sha256="a" * 64, bytes=len(content))
        return await task

    await linked.app.check()
    task = asyncio.create_task(pages.from_pc("week/a.html", read))
    done = await answered([("week/a.html", "<p><script src=a.js></script>"), ("week/a.js", "go()")])
    assert done == "<p><script>go()</script>"


@pytest.fixture
async def project(db, api, kept):
    """A Builder project with a page of three files."""
    pool, scope = db
    pid = str(uuid4())
    folder = kept.parent / "projects" / pid
    (folder / "css").mkdir(parents=True)
    register_project_folder(kept.parent, "owner", pid, "projects/" + pid, "Page")
    (folder / "index.html").write_text(
        '<link rel="stylesheet" href="css/a.css"><img src="p.png"><script src="gone.js"></script><script src="https://x.org/a.js">'
        "</script>")
    (folder / "css" / "a.css").write_text("p{color:red}")
    (folder / "p.png").write_bytes(b"\x89PNG")
    await call(api, "POST", "/projects", dict(id=pid, name="Page"), 201)
    await pool.execute("UPDATE conversations SET project_id=$1 WHERE id=$2", UUID(pid), scope.conversation_id)
    await pool.execute(
        """INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,
        kind,mode,summary,detail,payload,expires_at,execution_state,state) VALUES('a',$1,$2,$3,$4,'s','t','file','approve',
        'fs_write','{}','{"args":{"path":"index.html"}}',0,'completed','allowed')""",
        scope.lane, scope.owner, scope.conversation_id, UUID(pid))
    return pid, folder


async def test_a_builder_page_of_several_files_runs(db, api, agent, project):
    pid, folder = project
    await tool("create", id="built", name="Built", project_id=pid)
    chat = dict(conversation_id=str(db[1].conversation_id), path="index.html")
    page, text = await preview(db, library_id="built")
    # What is not there stays as it is, so the rest still works.
    assert text == (pages.STAND_INS + "<style>p{color:red}</style>"
                    '<img src="data:image/png;base64,iVBORw=="><script src="gone.js"></script><script src="https://x.org/a.js"></script>')
    assert page["path"] == "index.html" and page["provenance"]["source"] == "workspace" and page["size"] == len(text)
    assert dict((await preview(db, **chat))[0], saved=page["saved"]) == page
    assert (await preview(db, **dict(chat, path="css/a.css")))[1] == "p{color:red}"
    # The agent's own tool still shows the file itself.
    actor = Authority(db[1].lane, db[1].owner, db[1].owner, {}, "portal")
    raw = await Builder(db[0]).tool(actor, chat["conversation_id"], "preview_file", dict(path="index.html"))
    assert base64.b64decode(raw["bytes_b64"]) == (folder / "index.html").read_bytes()

    # Never larger than a preview may be, and an odd file is shown as it is.
    (folder / "p.png").write_bytes(b"x" * 4 * 1024 * 1024)
    assert "p.png" in (await preview(db, **chat))[1]
    (folder / "index.html").write_bytes(b"\xff\xfe<p>")
    assert (await Builder(db[0]).command(actor, "builder.preview", chat))["bytes_b64"] == base64.b64encode(b"\xff\xfe<p>").decode()

    # The app's own page comes first, and the Builder page again when that file is lost.
    await tool("change", "built", page_html=PAGE)
    assert "Week" in (await preview(db, library_id="built"))[1]
    next(pages.folder(db[1].owner, "built").glob("*.html")).unlink()
    (folder / "index.html").write_text("<p>Built")
    assert (await preview(db, library_id="built"))[1].endswith("<p>Built")


async def test_a_text_made_to_be_slow_is_not():
    started = time.monotonic()
    for piece in ("<a", "\nimport", "\n", "url(", "url(' ", "<!--", "<!---->", "url( ", "\nimport ", "@import ", "https://", "www."):
        for first in ("<p>", "<style>", "<script type=module>", ""):
            text = first + (piece * 131000)[:131000]
            await pages.Fold(pages.alone).page(text)
            pages.ready(text)
            found_address(text[:20000])
            try:
                await pages.whole(text, pages.alone, "page_html")
            except Problem:
                pass
    assert time.monotonic() - started < 20


# ---------------------------------------------------------------- what was typed in a page


async def test_what_was_typed_stays(db, api, agent, kept, execution_app, channel_control, monkeypatch, tmp_path):
    """From the PC app through the broker, the gateway and the signed way to core, and back when the page opens again."""
    execution_app[0]()
    await tool("create", id="week", name="Week", page_html=PAGE)
    revision = (await app(api, "week"))["revision"]
    changes = await db[0].fetchval("SELECT count(*) FROM work_changes")
    assert (await preview(db, library_id="week"))[0]["saved"] == dict(rev=0, store={})
    broker = new_broker(api, monkeypatch, tmp_path)

    async def type_in(**saved):
        return await asyncio.to_thread(broker._handlers["library.change"], dict(id="week", saved=saved))

    # Every name is only a name, also one that Bob reads as a number elsewhere.
    first = {"list": '["แกง", "Soup"]', "limit": "many", "revision": "x", "": "", "half": "\ud83d"[:0] + "😀"}
    size = sum(len((k + v).encode()) for k, v in first.items())
    assert await type_in(set=first) == dict(id="week", saved=dict(rev=1, size=size))
    # Two windows: each sends what it changed and leaves the rest alone.
    assert (await type_in(set={"list": "[]"}, remove=["half", "never there"]))["saved"]["rev"] == 2
    assert (await type_in(set={"other": "1"}))["saved"]["rev"] == 3
    assert (await type_in(set={"other": "1"}))["saved"]["rev"] == (await type_in())["saved"]["rev"] == 3
    store = {"list": "[]", "limit": "many", "revision": "x", "": "", "other": "1"}
    assert (await preview(db, library_id="week"))[0]["saved"] == dict(rev=3, store=store)
    file, = kept.glob("*/saved.json")
    assert file.stat().st_mode & 0o777 == 0o600 and [f.suffix for f in file.parent.iterdir() if f != file] == [".html"]
    # A new page of the same app finds it, and no history and no revision tells of it.
    assert (await app(api, "week"))["revision"] == revision
    assert await db[0].fetchval("SELECT count(*) FROM work_changes") == changes
    await tool("change", "week", page_html=PAGE + "2")
    assert (await preview(db, library_id="week"))[0]["saved"]["store"] == store

    # At once: nothing is lost.
    await asyncio.gather(*(call(api, "PATCH", "/library/week", dict(saved=dict(set={f"k{n}": str(n)}))) for n in range(8)))
    assert (await preview(db, library_id="week"))[0]["saved"]["rev"] == 11

    # Every limit, and nothing of a refused change is kept.
    refusal = sys.modules[type(broker).__module__].BrokerError
    for saved in (dict(set={"big": "ก" * 175000}), dict(set={f"n{n}": "" for n in range(188)}), dict(set={"big": "x" * 1100000})):
        with pytest.raises(refusal) as full:
            await type_in(**saved)
        assert (full.value.code, full.value.detail) == ("saved_too_large", "This app has no room left for more data.")
    assert (await type_in(set={"big": "ก" * 174000}))["saved"]["size"] > 520000
    assert (await type_in(remove=["big"], set={f"n{n}": "" for n in range(187)}))["saved"]["rev"] == 13

    for saved in ("text", None, [], dict(set=[]), dict(set={"a": 1}), dict(remove="a"), dict(remove=[1]), dict(more={})):
        assert (await call(api, "PATCH", "/library/week", dict(saved=saved), 422))["error"]["code"] == "invalid_args"
    both = await call(api, "PATCH", "/library/week", dict(saved=dict(set={}), name="New"), 422)
    assert both["field"] == "saved"
    assert (await call(api, "POST", "/library", dict(id="b", name="B", saved=dict(set={})), 422))["field"] == "saved"
    assert (await call(api, "PATCH", "/library/none", dict(saved=dict(set={})), 404))["error"]["code"] == "not_found"

    # A phone that may only look may not change it.
    token = await phone_token(db[0], db[1], channel_control)
    body = dict(saved=dict(set={"other": "phone"}))
    for device, status in ((1234, 403), (1235, 200)):
        async with api.patch("/library/week", json=body, headers=headers(token, device)) as told:
            assert told.status == status, await told.text()
    assert (await preview(db, library_id="week"))[0]["saved"]["store"]["other"] == "phone"


async def test_where_typed_text_is_sent(db, api, agent, project):
    pid, _ = project
    await tool("create", id="built", name="Built", project_id=pid)
    pages.merge("owner", "built", dict(set={"a": "\ud83d b"}))
    assert (await preview(db, library_id="built"))[0]["saved"] == dict(rev=1, store={"a": "? b"})
    page = await preview(db, conversation_id=str(db[1].conversation_id), path="index.html")
    assert "saved" not in page[0]
    (pages.folder("owner", "built") / "saved.json").write_bytes(b"\xff{")  # A damaged file: the page still opens.
    assert (await preview(db, library_id="built"))[0]["saved"] == dict(rev=0, store={})
    await tool("change", "built", url=SITE)
    assert "saved" not in (await preview(db, library_id="built"))[0]
