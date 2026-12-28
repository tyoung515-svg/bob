"""Black-box checks on the disposable bob AVD. Run with iroh 2.0 and the debug APK installed."""
import asyncio
from pathlib import Path
import re
import shlex
import time
import uuid
import xml.etree.ElementTree as ET

from fake_door import Door, CHAT, OTHER, now, waiting

ADB = ("adb", "-P", "5038", "-s", "emulator-5580")
APP = "app.bob.companion"
SHOTS = Path("captures/a2-fix")


async def adb(*args):
    proc = await asyncio.create_subprocess_exec(*ADB, *args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)
    data, _ = await proc.communicate()
    assert proc.returncode == 0
    return data


async def shell(cmd):
    return (await adb("shell", cmd)).decode()


async def shot(name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    (SHOTS / (name + ".png")).write_bytes(await adb("exec-out", "screencap", "-p"))


async def until(predicate, timeout=15):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "door condition timed out"
        await asyncio.sleep(.15)


async def tree():
    data = await shell("uiautomator dump /data/local/tmp/a2fix.xml >/dev/null && cat /data/local/tmp/a2fix.xml")
    return list(ET.fromstring(data).iter("node"))


async def find(label, timeout=12):
    end = time.monotonic() + timeout
    while True:
        for node in await tree():
            if label in (node.get("text"), node.get("content-desc")):
                return node
        if time.monotonic() >= end:
            await shot("failed")
            raise AssertionError("missing " + label)


async def click(label):
    node = await find(label)
    x, y, r, b = map(int, re.findall(r"\d+", node.get("bounds")))
    await shell(f"input tap {(x+r)//2} {(y+b)//2}")


async def start():
    await shell("am start -n " + APP + "/.MainActivity")


async def invite(url):
    await shell("am start -a android.intent.action.VIEW -d " + shlex.quote(url) + " " + APP)


async def restart():
    await shell("am force-stop " + APP)
    await start()


async def send(text):
    await click("Message Assistant")
    await shell("input text " + text)
    await click("Send")


async def pairing(door):
    assert (await shell("getprop ro.kernel.qemu")).strip() == "1"
    await shell("pm clear " + APP)
    await shell("pm grant " + APP + " android.permission.POST_NOTIFICATIONS")
    url = await door.start()
    door.fail.add("/faces")
    await invite(url)
    await until(lambda: door.peers)
    await find("Check your number")
    await shot("01-number")
    assert APP in await shell("dumpsys window | grep mHoldScreenWindow")
    assert "isForeground=true" in await shell("dumpsys activity services " + APP)
    await shell("input keyevent HOME")
    await asyncio.sleep(2)
    await restart()
    await find("Check your number")
    await shell("input keyevent HOME")
    await asyncio.sleep(31)
    door.decision.set_result(True)
    await until(lambda: "/channel/waiting" in door.calls)
    assert len(door.peers) == 1
    assert door.sockets
    print("PASS pairing across kill and background allow, isolated faces failure", flush=True)
    await start()
    door.fail.clear()
    await door.emit(type="waiting_changed")
    await click("Dismiss")
    await click("Assistant")
    await find("Message Assistant")
    await shot("02-thread")


async def setup(door):
    assert (await shell("getprop ro.kernel.qemu")).strip() == "1"
    await shell("pm clear " + APP)
    await shell("pm grant " + APP + " android.permission.POST_NOTIFICATIONS")
    url = await door.start()
    await invite(url)
    await until(lambda: door.peers)
    door.decision.set_result(True)
    await until(lambda: door.sockets)
    await click("Assistant")
    return url


async def texts():
    return [node.get("text") for node in await tree()]


async def notes():
    return [s for s in (await shell("dumpsys notification")).splitlines()
            if "NotificationRecord(" in s and "pkg=" + APP in s and "id=2147483647 " not in s]


async def delivery(door):
    door.mode = "slow-reply"
    await send("First")
    await until(lambda: len(door.requests) == 1)
    await door.emit(type="waiting_changed")
    await asyncio.sleep(.5)
    assert (await texts()).count("First") == 1
    await shot("03-thinking")
    await shell("input text Second")
    await click("Send")
    await find("Runs next")
    await shot("04-next")
    await until(lambda: door.queued.get(CHAT), 25)
    assert not door.replaced
    print("PASS single bubble and follow-up queued", flush=True)
    door.mode = "normal"
    await click("Stop")
    await until(lambda: len([m for m in door.messages if m["role"] == "user"]) == 2)
    await until(lambda: not door.chats[0]["running"])
    await shell("input keyevent BACK")
    await click("Activity · 2 steps")
    assert any("Searched the web · 300 ms" in label for label in await texts())
    assert not any("channel=answer" in s for s in await notes())
    await shot("05-tools")
    print("PASS steps, stop only current, open reply quiet", flush=True)
    await refusals(door)


async def refusals(door):
    for mode in ("concurrency_limit", "turn_storage_unavailable"):
        door.mode = mode
        n = len(door.writes)
        await send("Retry" + str(n))
        await until(lambda: len(door.writes) > n)
        door.mode = "normal"
        await until(lambda: len(door.writes) > n + 1)
        assert door.writes[n]["request_id"] == door.writes[n+1]["request_id"]
        await until(lambda: not door.chats[0]["running"])
        print("PASS", mode, flush=True)
    door.mode = "core-down"
    await send("Saved")
    await find("Bob couldn’t finish the reply.")
    rows = await texts()
    assert rows.count("Saved") == 1 and "Waiting to send" not in rows
    await click("Dismiss")
    door.mode = "archived"
    await send("Refused")
    await asyncio.sleep(.6)
    assert (await texts()).count("Refused") == 1
    await shot("06-refused")
    door.mode = "normal"
    await click("Send")
    await until(lambda: any(m["content"] == "Refused" for m in door.messages))
    assert all(w["when_busy"] == "queue" for w in door.writes)
    print("PASS saved error, permanent refusal and resend", flush=True)


async def recovery(door):
    door.mode = "drop-send"
    await send("Bill")
    await until(lambda: door.writes)
    door.append(door.chats[0],"user","Thanks","desktop")
    await shell("input keyevent HOME")
    await until(lambda: not door.chats[0]["running"])
    await asyncio.sleep(1)
    assert len(door.writes) == 1
    assert any("channel=answer" in s for s in await notes()), await notes()
    await start()
    await find("Bill")
    assert "Connect to Bob and try again." not in await texts()
    await shot("07-reconnected")
    print("PASS drop before first word, PC continued, reply notification", flush=True)
    door.mode = "off"
    for c in list(door.connections):
        c.close(403,b"Cannot check phone access")
    await asyncio.sleep(2)
    await send("Outbox")
    await find("Waiting to send")
    await restart()
    door.mode = "normal"
    await until(lambda: any(m["content"] == "Outbox" for m in door.messages), 40)
    await until(lambda: not door.chats[0]["running"])
    assert len(door.writes) == 2
    print("PASS unknown 403 and offline kill, delivered once", flush=True)
    door.legacy = True
    for c in list(door.connections):
        c.close(1,b"Phone removed")
    await asyncio.sleep(3)
    await click("Assistant")
    door.mode = "slow-reply"
    await send("Old")
    await shell("input text Later")
    await click("Send")
    await find("Runs next")
    assert len(door.writes) == 3
    door.mode = "normal"
    await click("Stop")
    await until(lambda: len(door.writes) == 4)
    assert not door.replaced
    print("PASS non-403 reconnect, legacy serialization", flush=True)
    await shell("input text Unsaved")
    await asyncio.sleep(.5)
    for c in list(door.connections):
        c.close(403,b"Phone removed")
    await find("Connect to your Bob")
    await find("Unsaved")
    await shot("08-removed")
    await restart()
    await find("Unsaved")
    print("PASS confirmed removal, retained note", flush=True)


async def silence(door):
    door.mode = "silent"
    await send("Silent")
    await until(lambda: door.writes)
    await find("No update for 1 min", 70)
    assert "/conversations/" + CHAT in door.calls
    await shot("09-stale")
    await click("Check again")
    await until(lambda: door.calls.count("/conversations/" + CHAT) >= 2)
    await click("Stop")
    await asyncio.sleep(.5)
    assert "Check again" not in await texts()
    print("PASS 60 second check and stop", flush=True)


async def replacement(door):
    new = Door()
    url = await new.start()
    try:
        await invite(url)
        await find("Connect with this new link?")
        await shot("10-replace")
        await click("Cancel")
        assert not new.peers and door.sockets
        await invite(url)
        await click("Connect")
        await until(lambda: new.peers)
        new.decision.set_result(True)
        await until(lambda: new.sockets)
        await click("More")
        await click("Settings")
        await find("Disconnect this phone")
        await shot("11-settings")
        await click("Disconnect this phone")
        await find("Connect to your Bob")
        print("PASS cancel, replace and settings disconnect", flush=True)
    finally:
        await new.ep.close()


async def damage(door):
    await shell("am force-stop " + APP)
    await shell("run-as " + APP + " sh -c 'echo broken > no_backup/link'")
    await start()
    await find("This phone couldn’t read its saved connection. Please connect again.")
    await shot("12-damaged")
    print("PASS unreadable link", flush=True)


async def damage_outbox(door):
    await shell("am force-stop " + APP)
    await shell("run-as " + APP + " sh -c 'echo broken > no_backup/outbox'")
    await start()
    await find("This phone couldn’t read its saved connection. Please connect again.")
    print("PASS unreadable outbox", flush=True)


async def parallel(door):
    door.mode = "hold"
    await send("Long")
    await until(lambda: door.turns.get(CHAT))
    await shell("input keyevent BACK")
    await click("Go back")
    await click("Builder")
    door.mode = "normal"
    await click("Message Builder")
    await shell("input text Short")
    await click("Send")
    await until(lambda: door.turns.get(OTHER))
    assert not door.turns[CHAT].done()
    await click("Stop")
    await until(lambda: door.turns[OTHER].done())
    assert not door.turns[CHAT].done()
    await shell("input keyevent BACK")
    await click("Go back")
    await click("Assistant")
    assert any(t.strip() == "I found" for t in await texts())
    await shot("13-parallel")
    print("PASS independent chats, stop scoped to Builder", flush=True)


async def title(door):
    await click("Field notes")
    await click("New session")
    await find("New conversation")
    await send("Walk")
    await until(lambda: door.chats[0]["title"] == "Walk",20)
    await shell("input keyevent BACK")
    await click("Go back")
    await click("Assistant")
    await find("Walk")
    assert "Field notes" not in await texts()
    await shot("14-title")
    print("PASS title and newest first", flush=True)


async def pages(door):
    for i in range(199):
        door.chats.append(dict(id=str(uuid.uuid4()), title=f"Archive{i}", face_id="builder",
                               running=False, updated_at=now(), last_message_preview="A **short** note"))
    door.append(door.chats[0], "system", '{"events":[{"event_id":"hidden"}]}', "wake")
    await door.emit(type="waiting_changed")
    await asyncio.sleep(1)
    assert not any("event_id" in label for label in await texts())
    await click("Go back")
    await click("Search agents and sessions")
    await shell("input text Archive198")
    await until(lambda: any("offset=200" in call for call in door.calls))
    await find("A short note")
    labels = await texts()
    assert "B" in labels and any("unread" in s for s in labels)
    await shot("15-paging")
    await click("Builder")
    await find("Archive198")
    print("PASS wake hidden, markdown, search to 201st conversation", flush=True)


async def alerts(door):
    def count(rows):
        return len([s for s in rows if "channel=needs" in s])
    await find("Message Assistant")
    assert count(await notes()) == 3
    row = door.change({"notify":{"quiet":{"from":"00:00","to":"23:59"}}}, "Quiet", True)
    await door.emit(type="look_changed", **row)
    await click("Keep")
    door.items.append(waiting()[0] | {"id":"quiet"})
    await door.emit(type="waiting_changed")
    await asyncio.sleep(.8)
    assert count(await notes()) == 3
    await restart()
    await until(lambda: door.sockets)
    await door.emit(type="look_changed", **row)
    await asyncio.sleep(2)
    assert "Keep" not in await texts()
    row = door.change({}, "Normal")
    await door.emit(type="look_changed", **row)
    await asyncio.sleep(1)
    assert count(await notes()) == 4
    print("PASS Keep replay and quiet hours", flush=True)
    await shell("input keyevent HOME")
    await asyncio.sleep(1)
    previous = {s.split(": pkg=")[0] for s in await notes() if "channel=needs" in s}
    door.items = door.items[1:]
    before = len(door.calls)
    await shell("run-as " + APP + " kill -9 $(pidof " + APP + ")")
    await until(lambda: len(door.calls) > before and door.calls[before:].count("/channel/waiting"), 30)
    await asyncio.sleep(1)
    assert count(await notes()) == 3
    current = {s.split(": pkg=")[0] for s in await notes() if "channel=needs" in s}
    assert len(current) == 3 and current < previous
    print("PASS service restart reconciles active cards", flush=True)


async def idle(door):
    await asyncio.sleep(1)
    def reads():
        return sum(path.startswith("/conversations?") for path in door.calls)
    async def stamp():
        return await shell("run-as " + APP + " stat -c %Y no_backup/snapshot")
    before, modified = reads(), await stamp()
    await asyncio.sleep(32)
    assert reads() == before + 1
    assert await stamp() == modified
    await shell("input keyevent HOME")
    await asyncio.sleep(32)
    assert reads() == before + 1
    print("PASS one idle poll, no rewrite, no background poll", flush=True)


async def occupied(door):
    door.mode = "delayed-error"
    await send("Rejected")
    await shell("input text Draft")
    await find("Not sent")
    assert "Draft" in await texts()
    await shot("16-try-again")
    door.mode = "normal"
    await click("Try again")
    await until(lambda: len(door.writes) == 2)
    assert door.writes[0]["request_id"] == door.writes[1]["request_id"]
    print("PASS refused while drafting, retry same ID", flush=True)


async def older(door):
    for _ in range(6):
        await shell("input swipe 500 480 500 1800 130")
        await asyncio.sleep(.4)
    await click("Earlier messages")
    await until(lambda: any("before=" in path for path in door.calls))
    await shell("input swipe 500 480 500 1800 160")
    await find("Field note 1")
    door.append(door.chats[0],"assistant","New desktop note","other")
    await door.emit(type="waiting_changed")
    await asyncio.sleep(1)
    await find("Field note 1")
    await shot("17-older")
    print("PASS earlier messages retained across new desktop message", flush=True)


async def wake(door):
    door.mode = "hold"
    req = dict(conversation_id=CHAT, request_id="wake", content="wake")
    await door.begin(req, door.chats[0])
    door.messages[-1].update(role="system",content='{"events":[]}',metadata='{"kind":"wake_note"}')
    await door.emit(type="waiting_changed")
    await find("Stop")
    await send("Oven")
    await find("Runs next")
    await shot("18-wake")
    assert not door.replaced
    door.mode = "normal"
    await click("Stop")
    await until(lambda: any(row["content"] == "Oven" for row in door.messages))
    print("PASS queued during an autonomous reply", flush=True)


async def main():
    import sys
    failures = []
    for case in sys.argv[1:] or ["pairing", "delivery", "recovery", "silence", "replacement", "damage", "damage_outbox",
                                "parallel", "title", "pages", "alerts", "idle", "occupied", "older", "wake"]:
        door = Door()
        try:
            if case == "pairing":
                await pairing(door)
            else:
                await setup(door)
                await globals()[case](door)
        except Exception:
            import traceback
            traceback.print_exc()
            await shot("failed-" + case)
            failures.append(case)
        finally:
            await shell("am force-stop " + APP)
            if hasattr(door, "ep"):
                await door.ep.close()
    assert not failures, failures


if __name__ == "__main__":
    asyncio.run(main())
