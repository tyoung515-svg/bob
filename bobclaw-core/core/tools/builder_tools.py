"""Typed model tools. Conversation, turn, project and mode are server selected."""
from typing import Annotated
from langchain_core.tools import tool
from pydantic import BeforeValidator
from core.builder.service import invoke
from .arguments import as_list, careful


@tool
async def fs_list(path: str = '', offset: int = 0) -> str:
    """List files inside the conversation project workspace."""
    return await invoke('fs_list',dict(path=path,**({'offset':offset} if offset else {})))


@tool
async def fs_read(path: str, line: int | None = None, lines: int | None = None,
                  offset: int = 0, max_bytes: int = 65536) -> str:
    """Read a project file. line (1-based) + lines (max 2000) give numbered lines N|text and next_line. Without them a long file comes as an outline."""
    if line is not None or lines is not None:
        return await invoke('fs_read',dict(path=path,line=line or 1,lines=lines or 400))
    return await invoke('fs_read',dict(path=path,**(dict(offset=offset,max_bytes=max_bytes) if offset or max_bytes!=65536 else {})))


@tool
async def fs_search(pattern: str, glob: str = '*') -> str:
    """Search project files by regular expression and filename glob. Gives the files with counts, then lines."""
    return await invoke('fs_search',dict(pattern=pattern,glob=glob))


@tool
async def fs_write(path: str, content: str) -> str:
    """Write a text file in the project. Read an existing file first."""
    return await invoke('fs_write',dict(path=path,content=content))


@tool
async def fs_edit(path: str, old: str = '', new: str = '', replace_all: bool = False,
                  edits: Annotated[list[dict], BeforeValidator(as_list)] = []) -> str:
    """Replace one unique piece of a project file, or all with replace_all. Several at once, all or none: edits=[{old, new}]. Names new code errors."""
    return await invoke('fs_edit',dict(path=path,**({'edits':edits} if edits else {}),**({'old':old,'new':new} if old or new or not edits else {}),
                                       **({'replace_all':True} if replace_all else {})))


@tool
async def fs_move(path: str, to: str) -> str:
    """Move or rename a project file or folder. Never overwrites; going back undoes it."""
    return await invoke('fs_move',dict(path=path,to=to))


@tool
async def fs_delete(path: str) -> str:
    """Delete a project file."""
    return await invoke('fs_delete',dict(path=path))


@tool
async def shell_run(command: str, cwd: str = '', timeout_s: int = 120, network: bool = False) -> str:
    """Run a command in the isolated worker, up to 600 seconds.

    Look in memory, project files and the BoB Library before you fetch something.
    A new network domain returns an approval card for the owner; see network_log.
    """
    return await invoke('shell_run',dict(command=command,cwd=cwd,timeout_s=timeout_s,network=network))


@tool
async def preview_file(path: str) -> str:
    """Return the text of a project file, up to 5 MB. It runs nothing and shows the person nothing.

    To show a page and hear its errors use pc_window with page project:<path>.
    """
    return await invoke('preview_file',dict(path=path))


@tool
async def checkpoint_list() -> str:
    """List what your last replies changed, and the versions saved before each turn's first change."""
    return await invoke('checkpoint_list',{})


@tool
async def checkpoint_restore(checkpoint_id: str, keep: bool = False) -> str:
    """Undo to an automatic project checkpoint, subject to server approval mode.

    keep=true leaves files alone that you did not surely make.
    """
    return await invoke('checkpoint_restore',dict(checkpoint_id=checkpoint_id,**({'keep':True} if keep else {})))


@tool
async def workspace_create(name: str, purpose: str = '') -> str:
    """Ask to create a new project and move this chat into it. Do not ask the user to make folders.

    For an existing project use workspace_mount. No host paths.
    """
    return await invoke('workspace_create',dict(name=name,purpose=purpose))


@tool
async def workspace_mount(project_id: str) -> str:
    """Ask to move this chat into an existing project, by its exact ID.

    A project without a folder yet gets an empty one: never create a second of the same name.
    """
    return await invoke('workspace_mount',dict(project_id=project_id))


@tool
async def task_finish(report: str) -> str:
    """End the task and its approvals. Call only when the whole task is done, not at the end of a turn.

    report is your final reply, in plain words (at most 6000 characters): what was
    built, where, what you checked and how, and what remains unverified.
    """
    return await invoke('task_finish',dict(report=report))


def _old_and_new(given):
    if not given.get('edits') and not {'old','new'} <= set(given):
        raise ValueError('fs_edit needs old and new, or edits. To delete text pass new="".')


BUILDER_TOOLS = [task_finish,workspace_create,workspace_mount,fs_list,fs_read,fs_search,fs_write,fs_edit,fs_delete,shell_run,
                 preview_file,checkpoint_list,checkpoint_restore,fs_move]
for _tool in BUILDER_TOOLS:
    careful(_tool,_old_and_new if _tool is fs_edit else None)
