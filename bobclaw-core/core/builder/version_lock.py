"""Serialize Builder capture through dispatch without tying up a pool connection."""
import asyncio
from contextlib import asynccontextmanager
import os
from weakref import WeakValueDictionary

from core.execution.models import ExecutionError
from core.portal_resources import ResourceError
from core.worker.contract import WorkerUnavailable
from .versions import Versions

_locks = WeakValueDictionary()


@asynccontextmanager
async def project_lock(lane, owner, project, *, wait=True):
    key = (lane, owner, str(project))
    lock = _locks.setdefault(key, asyncio.Lock())
    if not wait and lock.locked():
        raise ExecutionError('history_busy',409)
    async with lock:
        handle = None
        if os.name == 'posix':
            import fcntl
            try:
                directory = Versions.project(*key).directory
                handle = directory.with_name('.'+directory.name+'.lock').open('a+b')
            except (OSError, ResourceError, ExecutionError, WorkerUnavailable, KeyError):
                # No version storage. Dispatch still takes the database project fence.
                if not wait:
                    raise
        try:
            if handle:
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if not wait:
                            raise ExecutionError('history_busy',409) from None
                        await asyncio.sleep(.1)
            yield
        finally:
            if handle:
                handle.close()
