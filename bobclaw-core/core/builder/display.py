"""Human descriptions derived only from authoritative server records."""
from .policy import MODES, YOLO_NOTICE, command_segments, program


def file_size(size):
    if size >= 1024**3:
        return f'{size / 1024**3:.3g} GB'
    if size >= 1024**2:
        return f'{size / 1024**2:.3g} MB'
    return f'{size/1024:.3g} KB' if size >= 1024 else f'{size} bytes'


def missing_lines(summary):
    from .versions import listed
    names = summary.get('cannot_restore', [])
    unknown = summary.get('cannot_check', [])
    missing = [name for name in names if name not in unknown]
    unsure = summary.get('cannot_check_count', len(unknown))
    lost = summary.get('cannot_restore_count', len(names)) - unsure
    lines = []
    if missing:
        lines.append('Cannot come back: ' + listed(missing, total=max(lost, len(missing))))
    if unknown:
        lines.append('Cannot check: ' + listed(unknown, total=max(unsure, len(unknown))))
    return lines


def restore_lines(summary):
    from .versions import listed
    lines = missing_lines(summary)
    if summary.get('foreign_count'):
        lines.append('Not made in that reply, but they change or go away too: '
                     + listed(summary['foreign'], 8, total=summary['foreign_count']))
    if summary.get('other_changes'):
        lines.append('This also takes back changes from ' + listed(summary['other_changes']) + '.')
    for group, count in summary.get('counts', {}).items():
        if not count:
            continue
        names = summary['names'][group]
        verb = {'change': ('file changes', 'files change'), 'appear': ('file comes back', 'files come back'),
                'disappear': ('new file goes away', 'new files go away')}[group][count != 1]
        more = f' and {count-len(names)} more' if count > len(names) else ''
        lines.append(f"{count} {verb}: {', '.join(names)}{more}")
    if summary.get('not_restored'):
        lines.append('Not brought back: ' + listed(f'{p} ({why})' for p,why in summary['not_restored'].items()))
    if summary.get('staying'):
        lines.append('These stay as they are: ' + listed(summary['staying']['names'], 8, total=summary['staying']['count']) + '.')
    if summary.get('kept'):
        lines.append('These new items stay: ' + summary['kept'])
    if summary.get('moved'):
        lines.append('Keep ' + listed(f'{path} as {dest}' for path, dest in summary['moved'].items()))
    return lines or ['Nothing to change, the files are already like this.']


COMMITS = 'Commits of this reply: with your yes, more git add and git commit in this reply do not ask again.'


def approval_display(row, detail):
    workspace = detail.get('workspace_label') or 'this workspace'
    kind = row['kind']
    if kind == 'workspace':
        name = detail.get('name', detail.get('root_label', 'workspace'))
        title = (f'Create and switch to workspace “{name}” (empty folder in your lane)'
                 if detail.get('action') == 'create' else f'Switch to workspace “{name}”')
        lines = [f"The mode of this chat stays {(row.get('mode') or 'approve').title()}. Existing files are kept."]
        if detail.get('new_folder'):
            lines.append('This project has no folder yet. Bob makes an empty one.')
        scope = ('Allow once covers only this workspace change. Allow for task also covers writes, edits and bounded '
                 'checks in the new workspace for up to two hours. Deletes, restores and network still ask.')
    elif kind == 'network':
        title = f"Allow network access to {detail.get('domain', '')}"
        lines = [f"Method: {detail.get('method') or 'not visible (HTTPS CONNECT)'}",
                 'Network requests can send data to this host.']
        scope = 'Session allowance covers this host and method context only.'
    elif kind == 'command':
        title = f"Run: {detail.get('command', '')}"
        lines = [f"Working directory: {detail.get('cwd') or '.'} in {workspace}",
                 'Network: ' + ('requested; new hosts still need approval.' if detail.get('network') else 'no network permission added by this approval.')]
        if detail.get('asks'):
            lines.insert(0, detail['asks'])
        if detail.get('commits'):
            lines.insert(0, COMMITS)
        notice = detail.get('no_backup') and (detail.get('version_notice') or 'There is no way back for this one.')
        if notice and notice not in (detail.get('copy_warning') or ''):
            lines.append(notice)
        segments = command_segments(detail.get('command'))
        programs = [program(w) for w, _ in segments] if segments else []
        if detail.get('exact_only_reason') or not programs or not all(programs):
            scope = detail.get('exact_only_reason') or 'Unsupported shell syntax; session approval covers only this exact command.'
        else:
            names = ', '.join(dict.fromkeys(' '.join(p) for p in programs))
            scope = f'Allow {names} in {workspace} for this session, with the same working directory and network context. Every command segment must be covered.'
    else:
        operation = detail.get('operation', kind)
        verb = 'Delete' if operation == 'fs_delete' else 'Move' if operation == 'fs_move' else 'Write' if kind == 'write' else 'Edit'
        diff = detail.get('diff', '').splitlines()
        added = sum(line.startswith('+') and not line.startswith('+++') for line in diff)
        removed = sum(line.startswith('-') and not line.startswith('---') for line in diff)
        title = f"{verb} {detail.get('path', 'workspace files')}"
        if operation == 'fs_move':
            title += f" to {detail.get('to')}"
        if operation == 'fs_delete' and 'size' in detail:
            title += ' (' + file_size(detail['size']) + ')'
        if added or removed:
            title += f' (+{added}/−{removed} lines)'
        lines = [f'Workspace: {workspace}']
        if operation == 'checkpoint_restore':
            title = 'Restore this version'
            summary = detail.get('restore')
            if summary:
                lines.extend(restore_lines(summary))
            scope = 'This approval covers only this restore.'
        else:
            label = 'deletions' if operation == 'fs_delete' else 'edits'
            scope = ('This deletion requires its own approval.' if operation=='fs_delete' else
                     f'Allow writes, edits and bounded checks in {workspace} for this task. Protected paths are excluded; deletes, restores and network still ask.')
    if detail.get('copy_warning'):
        lines.insert(0, detail['copy_warning'])
    if kind!='workspace':
        scope += ' Ends when the task finishes, you stop, workspace or mode changes, you log out, or two hours after the last step.'
    return {'title': title, 'lines': lines, 'scope': scope}


def mode_display(current, requested=None, *, new_chats=False):
    if requested is not None and requested not in (('approve', 'auto') if new_chats else MODES):
        from core.execution.models import ExecutionError
        raise ExecutionError('invalid_builder_mode')
    if new_chats:
        names = {'approve': 'Ask first', 'auto': 'Auto'}
        return {'title': f'New chats start in: {names[requested or current]}',
                'lines': ['Bob changes files and runs commands inside the project without asking. Every reply has an Undo.']
                         if requested == 'auto' else [],
                'scope': 'New chats with the Builder. The chats you have keep their mode.'}
    title = (f'Change Builder mode: {current.title()} → {requested.title()}'
             if requested else f'Change Builder mode (current: {current.title()})')
    lines = [YOLO_NOTICE] if requested == 'yolo' else []
    scope = ('Until this session ends or two hours, whichever comes first; then reverts to Auto.'
             if requested == 'yolo' else 'This conversation and its current workspace.')
    return {'title': title, 'lines': lines, 'scope': scope}
