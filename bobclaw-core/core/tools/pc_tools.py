"""Every runtime agent can propose PC work; only the native app may grant it."""
import json
import ntpath
import time
from langchain_core.tools import tool
from core.execution.models import Authority, ExecutionError

PC_TOOL_NAMES = ['pc_run','pc_read','pc_search','pc_edit','pc_write','pc_list','pc_open','pc_info','pc_local','pc_task_finish']


def pc_result(value):
    value.setdefault('authorization', {'decision': 'unknown', 'mode': 'unknown', 'channel': None, 'waited_ms': None})
    return json.dumps(value, ensure_ascii=False)


async def invoke(operation,args,key):
    from core.execution.pc_context import current
    from core.execution.chat_records import POOL
    from core.execution.owner import check_epoch
    from core.execution.pc import PC
    from core.tools.ask import _writer
    context=current.get()
    if not context:
        return pc_result({'status':'failed','error':{'code':'pc_context_unavailable'}})
    if context['exp']<=time.time():
        return pc_result({'status':'failed','error':{'code':'pc_turn_window_ended',
            'detail':'This turn has been open longer than its 10-minute PC window. Nothing is wedged. PC work can continue after the user sends a new message.'}})
    if POOL is None:
        return pc_result({'status':'failed','error':{'code':'pc_context_unavailable'}})
    try:
        await check_epoch(Authority(**context['authority']))
        if operation=='pc.task.finish':
            auth=Authority(**context['authority'])
            from core.execution.pc_modes import turn_origin
            task=await PC(POOL).task(auth,context['face_id'],context['conversation_id'],phone=turn_origin(auth))
            await POOL.execute('UPDATE pc_tasks SET ended_at=$2 WHERE id=$1',task['id'],time.time())
            await POOL.execute("UPDATE pc_requests SET state=CASE WHEN state='running' THEN 'unknown' ELSE 'stopped' END WHERE task_id=$1 AND state IN('pending','running')",task['id'])
            return pc_result({'status':'done','task_id':task['id'],'detail':'PC task ended; request a fresh native grant for later work.'})
        return pc_result(await PC(POOL).request(context,operation,args,key,writer=_writer.get()))
    except ExecutionError as e:
        return pc_result({'status':'failed','error':{'code':e.code}})


@tool
async def pc_run(shell:str,argv:list[str],cwd:str,timeout_s:int,request_key:str)->str:
    """Request one Windows script with an explicit powershell or cmd shell and timeout.

    argv is passed TO the chosen shell, never the shell name: PowerShell uses
    ["-Command", "<script>"], cmd uses ["/C", "<command>"]. The app adds
    -NoLogo -NoProfile -NonInteractive itself for PowerShell. One script per call.
    The owner can approve this request once from a decide phone link or the
    Windows app. Only the Windows app executes it. Wait for the native receipt.
    """
    names = {'powershell': {'powershell', 'powershell.exe', 'pwsh', 'pwsh.exe'},
             'cmd': {'cmd', 'cmd.exe'}}
    if argv and ntpath.basename(argv[0]).lower() in names.get(shell, set()):
        argv = argv[1:]
    if not argv:
        return pc_result({'status':'failed','error':{'code':'invalid_pc_command',
            'detail':'argv must contain arguments for the chosen shell, not just its name.'}})
    return await invoke('pc.run',dict(shell=shell,argv=argv,cwd=cwd,timeout_s=timeout_s),request_key)

@tool
async def pc_read(path:str,request_key:str,offset:int|None=None,limit:int|None=None)->str:
    """Request a Windows file read. With offset/limit (1-based lines, limit <= 2000) it returns numbered lines and the next offset; use that for large files."""
    args=dict(path=path)
    args.update({k:v for k,v in (('offset',offset),('limit',limit)) if v is not None})
    return await invoke('pc.read',args,request_key)

@tool
async def pc_search(path:str,pattern:str,request_key:str,glob:str|None=None,mode:str|None=None,literal:bool|None=None,
                    case_insensitive:bool|None=None,context:int|None=None,offset:int|None=None,limit:int|None=None)->str:
    """Search files under a Windows folder (or one file) for a regex; use instead of pc_run to grep.

    mode: content (path:line:text, default), files, or count. glob filters names (e.g. "*.rs", "src/**/*.ts").
    literal: plain text. context: 0-5 lines. offset/limit page the matches (default 200). Skips .git,
    node_modules, target, binaries. Auto mode allows it like reads.
    """
    args=dict(path=path,pattern=pattern)
    args.update({k:v for k,v in (('glob',glob),('mode',mode),('literal',literal),('case_insensitive',case_insensitive),
                                 ('context',context),('offset',offset),('limit',limit)) if v is not None})
    return await invoke('pc.search',args,request_key)

@tool
async def pc_edit(path:str,old:str,new:str,request_key:str,replace_all:bool|None=None)->str:
    """Replace old with new in an existing Windows text file; returns the diff. Prefer it to pc_write for changes.

    old must match once (or set replace_all). Exact match first, then tolerant of line endings,
    trailing spaces and indentation. Keeps the file's line endings. Copy old from a recent pc_read.
    """
    args=dict(path=path,old=old,new=new)
    if replace_all is not None: args['replace_all']=replace_all
    return await invoke('pc.edit',args,request_key)

@tool
async def pc_write(path:str,content:str,request_key:str,preimage_sha256:str|None=None)->str:
    """Request an atomic Windows write. Supply the read receipt's SHA256 to edit; null means create-only. The native Windows app decides and executes."""
    return await invoke('pc.write',dict(path=path,content=content,preimage_sha256=preimage_sha256),request_key)

@tool
async def pc_list(path:str,request_key:str)->str:
    """Request a Windows directory listing; auto mode permits reads/lists within the native task scope."""
    return await invoke('pc.list',dict(path=path),request_key)

@tool
async def pc_open(path:str,request_key:str)->str:
    """Ask the native Windows app to open a file or HTTP(S) URL in its default app."""
    return await invoke('pc.open',dict(path=path),request_key)

@tool
async def pc_info(request_key:str)->str:
    """Request a fixed, read-only summary of this PC collected by the Windows app itself.

    Includes processor, graphics and its memory, system memory, disk space and
    Windows version. Use instead of pc_run for hardware questions. Native
    execution rules still apply. A decide phone link can approve this request
    once. Wait for the native receipt before reporting the summary.
    """
    return await invoke('pc.info',{},request_key)

@tool
async def pc_local(action:str,request_key:str,engine:str|None=None,model:str|None=None,
                   bench:str|None=None,flavour:str|None=None,plugin:str|None=None)->str:
    """Use the local model engines on the owner's Windows PC (BoB's Local tab).

    action:
    - "status": engines (ids, running, what they serve), chat models on disk (id, name,
      size, context, which engine runs them, last test), GPU/RAM, benches and recent results.
      Read it first; use its ids. Read-only.
    - "start" engine [model]: start an engine; llama.cpp needs a chat model (id or name).
    - "stop" engine.
    - "test" engine model: one short request to a served model; reports speed or the error.
    - "bench" engine model bench: run one bench by id (speed, answers, JSON, tool calls).
    - "install" flavour: install the newest llama.cpp build ("cuda-13.5", "cuda-12.4",
      "vulkan" or "cpu"). Always asks the owner at the PC. Runs in the background; read
      the status for progress.
    - "link" [plugin]: without plugin, read which engines the owner's OpenDeck / Stream Deck
      buttons start; with a plugin from that list, link it so it
      shows with the engines and can be started, stopped and used like them.
    model is the served name for test and bench. Wait for the native receipt.
    """
    args={'action':action}
    args.update({k:v for k,v in (('engine',engine),('model',model),('bench',bench),('flavour',flavour),('plugin',plugin)) if v is not None})
    return await invoke('pc.local',args,request_key)

@tool
async def pc_task_finish()->str:
    """End this agent's PC task and its native task grants, retaining receipts."""
    return await invoke('pc.task.finish',{},'finish')

PC_TOOLS=[pc_run,pc_read,pc_search,pc_edit,pc_write,pc_list,pc_open,pc_info,pc_local,pc_task_finish]
