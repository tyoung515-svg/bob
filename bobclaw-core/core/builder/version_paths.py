"""Builder version paths and file identity, shared with the isolated writer."""
import re
import stat

from core.execution.models import ExecutionError
from core.execution.workspaces import CREDENTIAL_NAMES, leave_out_kind
from core.portal_resources import ResourceError


_CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')


def parts(path):
    """Literal Linux dirfd names. No URL decoding or Windows separators."""
    if not isinstance(path, str) or _CONTROL.search(path):
        raise ResourceError('invalid_path')
    try:
        size = len(path.encode())
    except UnicodeError:
        raise ResourceError('invalid_path') from None
    names = tuple(path.split('/'))
    if size > 2048 or len(names) > 32 or any(n in ('', '.', '..') for n in names):
        raise ResourceError('invalid_path')
    for name in names:
        lower = name.casefold()
        if (name.startswith('.') or lower in CREDENTIAL_NAMES or lower in {'node_modules', '__pycache__', 'venv'}
                or lower.endswith(('.pem', '.key', '.env', '.p12', '.pfx'))):
            raise ExecutionError('scope_denied', 403)
    return names


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns]


def checked_file(info, device):
    if not stat.S_ISREG(info.st_mode) or leave_out_kind('', info, device):
        raise ExecutionError('builder_preimage_changed', 409)


def mode(info):
    return 0o755 if info.st_mode & 0o111 else 0o644


def legacy_blob(frozen, sha):
    import base64
    import hashlib
    import zlib
    data = base64.b64decode(frozen['blobs'][sha], validate=True)
    if frozen.get('encoding') == 'zlib-base64':
        decoder = zlib.decompressobj()
        data = decoder.decompress(data, 4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024 or decoder.unconsumed_tail or not decoder.eof:
            raise ExecutionError('checkpoint_blob_too_large', 413)
    if hashlib.sha256(data).hexdigest() != sha:
        raise ExecutionError('checkpoint_digest_conflict', 409)
    return data


def staging_name(name):
    import re
    return bool(re.fullmatch(r'\.bob-restore-[a-f0-9]{64}', name))
