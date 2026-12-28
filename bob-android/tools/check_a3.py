"""Disposable AVD only. No production data, no external relay."""
import asyncio
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from check_door import adb, shell, APP, invite, start, restart, until, notes
from fake_door import Door, CHAT, OTHER, now

SHOTS = Path("captures/a3")
prefix = ""
seen = {}


async def picture(name, delay=.55):
    await asyncio.sleep(delay)
    (SHOTS / (prefix + name + ".png")).write_bytes(await adb("exec-out", "screencap", "-p"))
    print("SHOT",prefix+name,flush=True)


async def tap(x,y,delay=.32):
    await shell(f"input tap {x} {y}")
    await asyncio.sleep(delay)


async def back():
    await shell("input keyevent BACK")
    await asyncio.sleep(.48)


async def tree(name=""):
    for _ in range(3):
        data=await shell("uiautomator dump /data/local/tmp/a3.xml >/dev/null && cat /data/local/tmp/a3.xml")
        if data.startswith("<?xml"):
            break
    root=ET.fromstring(data)
    found={}
    for n in root.iter("node"):
        x,y,r,b=map(int,re.findall(r"\d+",n.get("bounds")))
        label=n.get("text") or n.get("content-desc")
        if label:
            found[label]=((x+r)//2,(y+b)//2)
        if n.get("clickable")=="true" and n.get("enabled")=="true" and n.get("package")==APP:
            labels=" ".join(c.get("text") or c.get("content-desc") for c in n.iter("node")).strip()
            if min(r-x,b-y)<88 or not labels:
                print("CHECK touch or label",name,n.get("bounds"),labels[:60],flush=True)
    if name:
        (SHOTS/(prefix+name+".xml")).write_text(data)
    return found


async def click(word, nodes=None):
    nodes = nodes or await tree()
    key = next((k for k in nodes if k==word),None) or next((k for k in nodes if word in k),None)
    if not key:
        raise AssertionError((word,list(nodes)[:30]))
    await tap(*nodes[key])


async def theme(mode,scale):
    await shell(f"cmd uimode night {'yes' if mode=='dark' else 'no'}; settings put system font_scale {scale}")
    await asyncio.sleep(.9)


async def pairing_screens(name):
    for mode in ("light","dark"):
        for scale in ("1.0","1.5","2.0","1.15"):
            await theme(mode,scale)
            await picture(f"{mode}-{scale}-{name}")


async def setup(d,large=False,legacy=False):
    assert (await shell("getprop ro.kernel.qemu")).strip()=="1"
    await shell(f"pm clear {APP}; pm grant {APP} android.permission.POST_NOTIFICATIONS; wm size 824x1830; wm density 320; "
                "settings put system accelerometer_rotation 0; settings put system user_rotation 0; "
                "settings put secure show_ime_with_hard_keyboard 1; input keyevent 82")
    await theme("dark","1.15")
    d.design(large)
    d.started=time.monotonic()
    d.legacy=legacy
    url=await d.start()
    await start()
    await picture("pair",1.2)
    if "pairing" in sys.argv:
        await pairing_screens("pair")
    await invite(url)
    await until(lambda:d.peers)
    await picture("pair-number")
    if "pairing" in sys.argv:
        await pairing_screens("pair-number")
    d.decision.set_result(True)
    await until(lambda:"/channel/waiting" in d.calls)
    await asyncio.sleep(.9)


async def pairing(d):
    await until(lambda:any(p.startswith("/conversations") for p in d.calls))
    assert "Chats" in await tree()
    print("PASS pairing with theme and size changes",flush=True)


async def matrix(d,mode,scale):
    global prefix
    prefix=mode+"-"+scale+"-"
    await theme(mode,scale)
    for reply in d.live.values():
        reply["updated_at"]=now()
    await restart()
    await asyncio.sleep(1.6)
    await click("3 chats")
    await picture("02-chats")
    groups=await tree("02-chats")
    await tap(684,100)
    await picture("25-new-chat")
    await back()
    await click("Recipe box",groups)
    await picture("04-working")
    await back()
    if scale=="2.0":
        await click("3 chats")
        groups=await tree()
    await click("Scout",groups)
    await asyncio.sleep(.4)
    thread=await tree("03-thread")
    if any("5 steps" in t for t in thread):
        await click("5 steps",thread)
    await picture("03-thread")
    await click("Fjord",thread)
    await picture("09-model")
    await back()
    await back()
    await tap(625,1680)
    await picture("22-needs")
    requests=await tree("22-needs")
    await click("Check and run",requests)
    await picture("command")
    await back()
    await tap(775,90)
    menu=await tree("menu")
    for title in ("Settings","Memory","Running"):
        await click(title,menu)
        await picture(title.lower())
        await back()
        if title!="Running":
            await tap(775,90)
    await tap(210,1670)
    await tap(590,96)
    await picture("search")
    await back()
    print("PASS matrix",mode,scale,flush=True)


async def main():
    d=Door()
    try:
        await setup(d,"perf" in sys.argv or "startup" in sys.argv,"legacy" in sys.argv)
        for what in sys.argv[1:]:
            if ":" in what:
                await matrix(d,*what.split(":"))
            else:
                await globals()[what](d)
    except Exception:
        await picture(sys.argv[1]+"-failed")
        raise
    finally:
        await d.ep.close()

async def timed_start(d):
    await shell(f"am force-stop {APP}")
    # Server is deliberately slow: the first frame can only use the saved list.
    d.mode="slow"
    result=await shell(f"am start -W -n {APP}/.MainActivity")
    await picture("cache",.27)
    print("CACHE", result, flush=True)
    (SHOTS/"startup.txt").write_text(result)
    d.mode="normal"
    await restart()
    await asyncio.sleep(2.6)


async def measure(label,gesture,count):
    await shell(f"dumpsys gfxinfo {APP} reset >/dev/null")
    await shell(f"for i in $(seq 1 {count}); do input swipe {gesture}; sleep .25; done")
    await asyncio.sleep(.8)
    gfx=await shell(f"dumpsys gfxinfo {APP}")
    (SHOTS/(label+".txt")).write_text(gfx)
    print(label,[l for l in gfx.splitlines() if "frames" in l.lower() or "percentile" in l][:7],flush=True)
    await picture(label)


async def perf(d):
    assert len(d.chats)==300 and len([m for m in d.messages if m["conversation_id"]==CHAT])==1000
    await until(lambda:any("offset=200" in path for path in d.calls))
    await timed_start(d)
    await click("294 chats")
    assert any("Travel notes" in k for k in await tree())
    await measure("list300","470 1410 470 314 190",11)
    await restart()
    await asyncio.sleep(1.8)
    await click("Scout")
    await until(lambda:any(CHAT+"/preferences" in path for path in d.calls))
    await measure("chat1000","420 270 420 1390 135",32)
    pages=len(set(p for p in d.calls if CHAT+"/messages" in p))
    print("PAGES",pages,flush=True)
    assert pages==19


async def open_chat(cid):
    await shell(f"am start -a open --es route conversation:{cid} -n {APP}/.MainActivity")
    await asyncio.sleep(1.65)


async def kill_open(d,cid):
    await shell(f"am force-stop {APP}")
    await open_chat(cid)
    await asyncio.sleep(1.15)


async def type_message(text):
    await click("Write the next message")
    await shell("input text "+text)
    await asyncio.sleep(.35)
    await click("Send")


async def live(d):
    await open_chat(CHAT)
    await asyncio.sleep(.5)
    await shell("input keyevent ENTER")
    await picture("undo",.3)
    assert not d.writes
    await tap(743,90)
    await asyncio.sleep(2.9)
    assert not d.writes, "Undo sent a message"
    await click("Send")
    await asyncio.sleep(.7)
    await kill_open(d,CHAT)
    assert not d.writes
    await asyncio.sleep(1)
    d.mode="reconnect"
    n=len(d.follows)
    await shell("input keyevent ENTER")
    await asyncio.sleep(2)
    assert not d.writes
    await until(lambda:d.writes,5)
    assert d.writes[0]["content"]=="Put the planter build on Tuesday."
    await until(lambda:len(d.follows)>n,12)
    await picture("rejoined")
    await until(lambda:CHAT not in d.live)
    await asyncio.sleep(1)
    t=await tree("replied")
    assert sum("I found three chapters." in k for k in t)==1 and "Stop" not in t
    assert len(d.writes)==1
    print("PASS Enter, Undo, kill before 3s, reconnect, unique reply",flush=True)
    await picture("replied")
    await shell("input text Newdraft")
    await picture("keyboard")
    await kill_open(d,CHAT)
    assert any("Newdraft" in k for k in await tree())
    d.mode="hold"
    await click("Send")
    await until(lambda:CHAT in d.live)
    await asyncio.sleep(2)
    await kill_open(d,CHAT)
    await picture("kill-running")
    await type_message("Next")
    await until(lambda:d.queued.get(CHAT))
    await kill_open(d,CHAT)
    t=await tree("queue")
    assert "Next" in t and "Runs next" in t
    await click("Edit",t)
    await picture("edit")
    await click("Next")
    await shell("input keyevent MOVE_END; input text Edited; input keyevent BACK")
    await asyncio.sleep(.6)
    await click("Save")
    await until(lambda:"Edited" in d.queued[CHAT][0]["content"])
    await kill_open(d,CHAT)
    await click("Remove")
    await until(lambda:not d.queued[CHAT])
    await kill_open(d,CHAT)
    assert "Remove" not in await tree()
    await type_message("Priority")
    await until(lambda:d.queued.get(CHAT))
    await kill_open(d,CHAT)
    x,y=(await tree())["Priority"]
    await shell(f"input swipe {x} {y} {x} {y} 850")
    await picture("now")
    await click("Stop and send this")
    await until(lambda:any(m["content"]=="Priority" for m in d.messages))
    await kill_open(d,CHAT)
    await click("Stop")
    await until(lambda:CHAT not in d.live)
    await kill_open(d,CHAT)
    assert "Stop" not in await tree()
    assert len([m for m in d.messages if m["content"]=="Priority"])==1
    assert not d.replaced
    print("PASS draft, queue, edit, remove, Send now, Stop across kills",flush=True)


async def legacy(d):
    await open_chat(CHAT)
    await asyncio.sleep(1.4)
    d.mode="slow-reply"
    await shell("input text First")
    await click("Send")
    await until(lambda:d.writes)
    await type_message("Second")
    assert len(d.writes)==1 and "when_busy" not in d.writes[0]
    assert "Runs next" in await tree()
    d.mode="normal"
    await click("Stop")
    await until(lambda:len(d.writes)==2)
    assert not d.replaced and all("when_busy" not in r for r in d.writes)
    print("PASS legacy local queue",flush=True)


async def actions(d):
    await open_chat(CHAT)
    await click("Fjord Flash")
    await click("High")
    await until(lambda:d.preferences[CHAT]["effort"]["value"]=="high")
    await click("Cedar 8B")
    await kill_open(d,CHAT)
    await click("Cedar 8B")
    assert not any("Effort" in label for label in await tree())
    await click("Automatic")
    await until(lambda:d.preferences[CHAT]["effective"]["source"]=="default")
    await back()
    await click("5 steps")
    await click("Found 11")
    await picture("steps")
    await back()
    await tap(288,115)
    await picture("agent-chats")
    await back()
    await tap(775,99)
    await picture("chat-menu")
    await click("Rename")
    await picture("rename")
    await click("Balcony planters")
    await shell("input keyevent MOVE_END; input text New; input keyevent BACK")
    await asyncio.sleep(.6)
    await click("Save")
    await until(lambda:any(c["title"].endswith("New") for c in d.chats))
    await kill_open(d,CHAT)
    await tap(775,99)
    await click("Pin")
    await kill_open(d,CHAT)
    await tap(775,99)
    assert "Unpin" in await tree()
    await click("Archive")
    await restart()
    await asyncio.sleep(1.7)
    await click("Archived")
    await picture("archive")
    await click("Scout")
    await tap(775,99)
    await click("Unarchive")
    print("PASS model, steps, agent chats, rename, pin, archive",flush=True)
    await shell(f"am start -a android.intent.action.SEND -t text/plain --es android.intent.extra.TEXT ShareTest -n {APP}/.MainActivity")
    await picture("share")
    await click("Assistant")
    await asyncio.sleep(.7)
    await picture("shared-draft")
    assert "ShareTest" in await tree() and not d.writes
    await shell("settings put system user_rotation 1")
    await picture("landscape",1.5)
    await shell("settings put system user_rotation 0")
    await asyncio.sleep(1)
    assert "ShareTest" in await tree()
    print("PASS share and rotation",flush=True)


async def decisions(d):
    assert len(await notes())>=3
    await tap(630,1670)
    await click("Check and run")
    assert not d.actions and len(d.items)==3
    await click("Run this command")
    await until(lambda:len(d.items)==2)
    await tap(150,482,.1)
    assert len(d.items)==2
    await restart()
    await asyncio.sleep(1.9)
    await tap(620,1660)
    await click("Tuesday")
    await click("Send")
    await until(lambda:len(d.items)==1)
    await restart()
    await asyncio.sleep(1.8)
    await tap(621,1670)
    await click("Ask first")
    await picture("ask")
    await click("Your question")
    await shell("input text Why; input keyevent BACK")
    await asyncio.sleep(.5)
    await click("Deny and ask")
    await until(lambda:len(d.items)==0 and d.writes)
    assert d.writes[0]["content"]=="Why"
    await picture("decided")
    print("PASS review, answer, Ask first, restart, notification count",flush=True)


async def extra(d):
    await open_chat(CHAT)
    await click("Put the planter")
    await picture("suggestion-edit")
    assert not d.writes
    await shell("input keyevent MOVE_END; input text Please; input keyevent BACK")
    await asyncio.sleep(.6)
    d.mode="ignore-once"
    await click("Send")
    await until(lambda:len(d.writes)==2,13)
    assert d.writes[0]==d.writes[1] and "Please" in d.writes[0]["content"]
    await back()
    await until(lambda:CHAT not in d.live)
    await asyncio.sleep(1)
    await shell("cmd statusbar expand-notifications")
    await picture("notifications",1)
    await tap(731,490,.7)
    await picture("notifications-open")
    await click("Scout")
    assert "Scout" in await tree()
    print("PASS tap suggestion, edit, same request after 10s, reply notification",flush=True)
    await shell("cmd statusbar expand-notifications")
    await asyncio.sleep(.9)
    await picture("notification-card")
    if "Check and run" not in await tree() and any("4" == key for key in await tree()):
        await tap(731,490,.7)
    await click("Delete files")
    assert "Check and run" in await tree()
    await click("Check and run")
    d.items.pop(0)
    await click("Run this command")
    await picture("changed")
    assert not any("exports/decide" in p for p in d.calls)
    print("PASS notification to card, answered elsewhere", flush=True)


async def stale(d):
    recipe=next(k for k in d.live)
    await open_chat(recipe)
    await asyncio.sleep(max(0,62-(time.monotonic()-d.started)))
    await picture("stale")
    t=await tree()
    assert "No update for 1 min" in t
    n=len(d.follows)
    await click("Check again",t)
    await until(lambda:len(d.follows)>n)
    print("PASS 60 seconds without an update, follow again",flush=True)


async def offline(d):
    await open_chat(CHAT)
    d.mode="slow"
    await kill_open(d,CHAT)
    await picture("offline")
    await shell("input text Offline")
    await click("Send")
    await picture("waiting")
    assert not d.writes
    d.mode="normal"
    await kill_open(d,CHAT)
    await until(lambda:d.writes)
    assert d.writes[0]["content"]=="Offline"
    await until(lambda:CHAT not in d.live)
    assert len(d.writes)==1
    print("PASS offline send survives kill",flush=True)


async def sample(d):
    await shell(f"pm clear {APP}")
    for mode in ("light","dark"):
        await theme(mode,"1.15")
        await restart()
        await picture(mode+"-pair",1.7)
        await click("Try with sample data")
        await picture(mode+"-sample")
        assert "Sample" in await tree()
    print("PASS sample",flush=True)




async def interrupt(d,label,cid=None):
    # Kill after the server applies the change and before the client gets a reply.
    applied, release=asyncio.Event(),asyncio.Event()
    d.pause_response=(applied,release)
    await click(label)
    await asyncio.wait_for(applied.wait(),4)
    await shell(f"am force-stop {APP}")
    release.set()
    d.pause_response=None
    if cid:
        await open_chat(cid)
    else:
        await start()
    await asyncio.sleep(1.65)
    print("INTERRUPTED",label,flush=True)


async def interrupted(d):
    await tap(630,1670)
    await click("Check and run")
    await interrupt(d,"Run this command")
    assert len(d.items)==2
    await tap(630,1670)
    await click("Tuesday")
    await interrupt(d,"Send")
    assert len(d.items)==1
    await tap(630,1670)
    await interrupt(d,"Deny")
    assert not d.items
    await open_chat(CHAT)
    await click("Fjord")
    await interrupt(d,"High",CHAT)
    assert d.preferences[CHAT]["effort"]["value"]=="high"
    await click("Fjord")
    await interrupt(d,"Cedar 8B",CHAT)
    assert "Cedar 8B" in await tree()
    await tap(779,98)
    await click("Rename")
    await click("Balcony planters")
    await shell("input keyevent MOVE_END; input text Marker; input keyevent BACK")
    await asyncio.sleep(.5)
    await interrupt(d,"Save",CHAT)
    assert any(c["title"].endswith("Marker") for c in d.chats)
    await tap(779,98)
    await interrupt(d,"Delete")
    assert all(c["id"]!=CHAT for c in d.chats)
    recipe=next(k for k in d.live)
    await stale(d)
    await click("Edit")
    await click("Always start")
    await shell("input keyevent MOVE_END; input text Edited; input keyevent BACK")
    await asyncio.sleep(.6)
    await interrupt(d,"Save",recipe)
    assert any("Edited" in label for label in await tree())
    await interrupt(d,"Remove",recipe)
    assert not d.queued[recipe] and "Remove" not in await tree()
    await type_message("Priority")
    await until(lambda:d.queued.get(recipe))
    await kill_open(d,recipe)
    x,y=(await tree())["Priority"]
    await shell(f"input swipe {x} {y} {x} {y} 850")
    await interrupt(d,"Stop and send this",recipe)
    assert len([m for m in d.messages if m["content"]=="Priority"])==1
    print("PASS interrupted writes",flush=True)


async def states(d):
    # Operate on the actual row bounds even if the connection banner is visible.
    x,y=next(pt for text,pt in (await tree()).items() if "Scout" in text)
    await shell(f"input swipe 100 {y} 650 {y} 250")
    await asyncio.sleep(.5)
    await click("Scout")
    await tap(780,96)
    assert "Unpin" in await tree()
    await back()
    await back()
    x,y=next(pt for text,pt in (await tree()).items() if "Scout" in text)
    await shell(f"input swipe 680 {y} 122 {y} 250")
    await restart()
    await asyncio.sleep(2.4)
    await click("Archived")
    await click("Scout")
    await tap(780,96)
    await click("Unarchive")
    await asyncio.sleep(.6)
    await click("All")
    await tap(593,94)
    await click("Search chats")
    await shell("input text NoSuchChat")
    assert "No matches" in await tree()
    await picture("no-matches")
    await back()
    await back()
    d.fail.add("/conversations")
    await restart()
    await asyncio.sleep(2.7)
    await picture("failed-load")
    d.fail.clear()
    await click("Try again")
    await asyncio.sleep(.6)
    assert not any("Could not load" in word for word in await tree())
    await tap(682,98)
    await click("None")
    await picture("project-picker")
    await click("Recipe box")
    await click("Builder")
    assert len(d.chats)==7
    await shell("input text First")
    await click("Send")
    await until(lambda:len(d.chats)==8)
    assert d.chats[0]["project_id"]
    print("PASS both swipes, search, load failure and retry, new project chat",flush=True)


async def startup(d):
    await until(lambda:any("offset=200" in path for path in d.calls))
    await asyncio.sleep(1.5)
    d.mode="slow"
    trials=[]
    for n in range(5):
        await shell(f"am force-stop {APP}")
        result=await shell(f"am start -W -n {APP}/.MainActivity")
        assert "COLD" in result
        trials.append(result)
        await picture("cache-"+str(n+1),.35)
        await asyncio.sleep(.8)
    (SHOTS/"launches.txt").write_text("\n".join(trials))
    print("COLD", [int(re.search("TotalTime: ([0-9]+)",t)[1]) for t in trials],flush=True)


if __name__ == "__main__":
    asyncio.run(main())
