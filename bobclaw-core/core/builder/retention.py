"""Daily off-path collection. Skip busy projects and isolate failures."""
import asyncio
import logging
import re
import shutil
import time

from core.execution.models import ExecutionError, digest
from .version_lock import project_lock
from .versions import Versions

DAY = 86400
log = logging.getLogger(__name__)


def collect(store, retained, deleted, patience=15, steps=None):
    if not store.directory.is_dir():
        return
    with store.exclusive(timeout=0):
        if deleted:
            shutil.rmtree(store.directory)
            return
        for path in store.directory.glob('damaged-*'):
            if path.is_dir() and time.time()-path.stat().st_mtime >= 7*DAY:
                shutil.rmtree(path)
        if not store.repo.exists():
            return
        store.clean_temporary()
        refs = store.git('for-each-ref', '--format=%(objectname) %(refname)',
                         'refs/heads/record-*', timeout=5).stdout.splitlines()
        commands = []
        for line in refs:
            oid, ref = line.split()
            if oid.decode() not in retained:
                commands.append(b'delete ' + ref + b' ' + oid + b'\n')
        if steps is not None:
            for line in store.git('for-each-ref', '--format=%(objectname) %(refname)', 'refs/changes/', timeout=5).stdout.splitlines():
                oid, ref = line.split()
                if ref.decode().rpartition('/')[2] not in steps:
                    commands.append(b'delete ' + ref + b' ' + oid + b'\n')
        if commands:
            store.git('update-ref', '--stdin', data=b''.join(commands), timeout=5)
        # An import can finish before its database insert. Do not use a
        # pruned commit as the next capture's cache or mistake it for damage.
        try:
            cached = store.journal().get('version')
        except (OSError,ValueError,AttributeError):
            cached = None
        if cached not in retained:
            (store.directory/'state.json').unlink(missing_ok=True)
        (store.directory/'import.jsonl').unlink(missing_ok=True)
        try:
            store.git('-c', 'gc.autoDetach=false', '-c', 'core.bigFileThreshold=1m',
                      'gc', '--prune=now', '--quiet', timeout=patience, process_group=True)
        finally:
            store.clean_temporary()


async def kept_steps(pool, store, scope):
    """The steps whose changes are still kept, 30 days and at least the last 20 replies, and the copies of history they name."""
    from .changes import KEPT_DAYS, KEPT_REPLIES, indexes
    from core.execution.store import decoded
    rows = await pool.fetch('''WITH steps AS (SELECT id,created_at,payload->'change' AS change,
                conversation_id::text||coalesce(payload->>'reply',turn_id) AS reply FROM builder_approvals
            WHERE lane=$1 AND owner=$2 AND project_id=$3 AND payload ? 'change'),
        newest AS (SELECT reply FROM steps GROUP BY reply ORDER BY max(created_at) DESC LIMIT $5)
        SELECT id,change FROM steps WHERE created_at>now()-make_interval(days=>$4) OR reply IN (SELECT reply FROM newest)''',
        *scope, KEPT_DAYS, KEPT_REPLIES)
    with_git = [change for r in rows if (change := decoded(r['change'])).get('git')]
    found = await asyncio.to_thread(indexes, store, with_git)
    return {r['id'] for r in rows}, {copy for index in found.values() for pair in index.get('git', {}).values() for copy in pair[:2]}


async def clean_project(pool, lane, owner, project):
    scope = (lane, owner, project)
    store = Versions.project(*scope)
    async with project_lock(*scope, wait=False):
        # Archiving is one click. Its versions wait as long as other old ones.
        deleted = not await pool.fetchval('''SELECT EXISTS(SELECT 1 FROM projects
            WHERE id=$1 AND user_id=$2 AND (NOT is_archived OR updated_at > now()-interval '30 days'))''', project, owner)
        marker = store.directory/'last-cleanup'
        if not deleted and marker.exists() and time.time()-marker.stat().st_mtime < DAY:
            return
        # Commit expiry first. A crash can leave spare objects, never a listed
        # version whose bytes were already pruned. No connection held for GC.
        if deleted:
            await pool.execute('''DELETE FROM builder_checkpoints
                WHERE lane=$1 AND owner=$2 AND project_id=$3''', *scope)
        else:
            await pool.execute('''DELETE FROM builder_checkpoints WHERE id IN (
                SELECT id FROM (SELECT id,created_at FROM builder_checkpoints
                    WHERE lane=$1 AND owner=$2 AND project_id=$3
                    ORDER BY created_at DESC,id DESC OFFSET 20) older
                WHERE created_at < now()-interval '30 days')''', *scope)
        steps, copies = await kept_steps(pool, store, scope)
        kept = await pool.fetch('''SELECT snapshot->>'version' FROM builder_checkpoints
            WHERE lane=$1 AND owner=$2 AND project_id=$3''', *scope)
        # A big store needs minutes. Take them only while nobody works in the project.
        busy = await pool.fetchval('''SELECT EXISTS(SELECT 1 FROM builder_approvals WHERE lane=$1 AND owner=$2
            AND project_id=$3 AND created_at > now()-interval '30 minutes')''', *scope)
        await asyncio.to_thread(collect, store, {r[0] for r in kept}, deleted, 15 if busy else 300, steps)
        from .private_copies import Private
        private = Private.project(*scope)
        if private.directory.is_dir():
            await asyncio.to_thread(shutil.rmtree, private.directory) if deleted else await asyncio.to_thread(private.tidy, copies)
        if not deleted and store.directory.is_dir():
            marker.touch()


async def sweep(pool, lane):
    # Enumerate the lane's private store *before* the database. A project
    # created after the query cannot be mistaken for an orphan in this pass.
    parent = Versions.protected('builder-versions','inventory').directory.parent
    disk = {p.name for p in parent.iterdir() if re.fullmatch('[0-9a-f]{64}',p.name)
            and not p.is_symlink() and p.is_dir()}
    rows = await pool.fetch('SELECT DISTINCT owner,project_id FROM builder_checkpoints WHERE lane=$1',lane)
    projects = {(owner, project) for owner, project in rows}
    for owner, project in await pool.fetch('SELECT user_id,id FROM projects'):
        key = digest([lane,owner,str(project)])
        if key in disk:
            projects.add((owner,project))
    for owner, project in projects:
        disk.discard(digest([lane,owner,str(project)]))
        try:
            await clean_project(pool, lane, owner, project)
        except Exception as exc:
            if not isinstance(exc, ExecutionError) or exc.code != 'history_busy':
                log.exception('Could not clean Builder history for project %s', project)
    for key in disk:
        try:
            store = Versions.protected('builder-versions', key)
            # Nothing in this database knows it. Wait, in case the database is the one that is wrong.
            if time.time() - store.directory.stat().st_mtime >= 7*DAY:
                await asyncio.to_thread(collect, store, set(), True)
                from .private_copies import Private
                private = Private.protected('builder-private', key).directory
                if private.is_dir():
                    await asyncio.to_thread(shutil.rmtree, private)
        except Exception:
            log.exception('Could not remove orphaned Builder history %s', key)


async def daily(pool, lane):
    while True:
        try:
            await sweep(pool, lane)
        except Exception:
            log.exception('Builder history cleanup failed')
        await asyncio.sleep(DAY)
