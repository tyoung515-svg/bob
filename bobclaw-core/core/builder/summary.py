"""Factual nonempty Builder fallback, without another model/provider call."""
import json


def assistant_text(content):
    if isinstance(content,str):
        return content if content.strip() else ''
    if isinstance(content,list):
        return ''.join(block.get('text','') for block in content
                       if isinstance(block,dict) and block.get('type') in {'text','output_text'}
                       and isinstance(block.get('text'),str)).strip()
    return ''


UNCERTAIN = 'An earlier step may have made changes.'
FILES = {'fs_write':'change', 'fs_edit':'change', 'fs_delete':'delete', 'fs_move':'move', 'fs_read':'read',
         'preview_file':'preview'}
ACTIONS = {'shell_run':'run a command', 'checkpoint_restore':'go back to an earlier version',
           'workspace_create':'create a workspace', 'workspace_mount':'switch workspaces'}


def receipt(content):
    try:
        result = json.loads(content)
    except (ValueError, TypeError):
        return {}
    return result if isinstance(result, dict) else {}


def filename(path):
    if isinstance(path, str):
        return ''.join(c for c in path.rpartition('/')[2] if c.isprintable())[:60]
    return ''


def outcome(value):
    error = value.get('error')
    if isinstance(error, dict) and error.get('code') == 'approval_expired':
        return 'expired'
    if not value:
        return 'unknown'
    return value.get('status') or ('failed' if error or value.get('exit_code') else 'completed')


def restore_note(value):
    if value.get('restored') is not False:
        return ''
    # A single skipped file also makes restored false, even after successful writes.
    line = ('Only some changes could be undone.' if value.get('applied')
            else 'Nothing could be brought back.')
    return line + ' ' + (value.get('detail') or 'The reason was not recorded.')


def receipt_note(name, content):
    if name == 'memory_save':
        if content.startswith('Saved to long-term memory.') or receipt(content).get('status') == 'completed':
            return 'Saved a memory.'
        return 'Could not confirm that the memory was saved.'
    if name == 'work_change':
        value = receipt(content)
        if value.get('waiting'):
            return value.get('summary') or 'Waiting for you to decide.'
        if value.get('done'):
            kind = value.get('kind')
            prefix = {'task':'In your tasks, I ', 'calendar':'On your calendar, I '}.get(kind)
            text = value.get('summary') or 'The change was saved.'
            return prefix + text[:1].lower() + text[1:] if prefix and text.split(' ', 1)[0] in (
                'Added','Changed','Deleted','Moved','Removed','Restored','Marked','Undid') else text
        return 'Could not confirm the requested change.'
    if name in ('wake_timer_set', 'wake_timer_cancel') and receipt(content).get('timer_id'):
        return 'Set a timer.' if name == 'wake_timer_set' else 'Cancelled a timer.'
    if name in ('look_change', 'look_undo', 'look_save', 'look_use'):
        value = receipt(content)
        if value.get('approval_id'):
            return 'Waiting for you to approve an appearance change.'
        if value.get('revision') is not None:
            return 'Changed the appearance settings.'
    if name == 'create_project' and content.startswith('Created project '):
        return 'Created a project.'
    if name == 'skill_manage' and receipt(content).get('ok'):
        return 'Changed a skill.'
    if name == 'checkpoint_restore':
        return restore_note(receipt(content))
    return ''


def activity(name, content, args=None):
    """Extract step fields from the full receipt before the stream preview is clipped."""
    if name not in FILES and name not in ('shell_run','checkpoint_restore'):
        return {}
    value = receipt(content)
    status = outcome(value)
    fields = {'outcome':status}
    if name == 'checkpoint_restore' and value.get('restored') is False:
        fields['restore_note'] = restore_note(value)[:500]
    if status == 'stopped' and value.get('started') is True:
        fields['outcome'] = 'stopped_after_start'
    if status == 'stopped' and value.get('started') is False:
        fields['outcome'] = 'not_started'
    if name in FILES:
        fields['filename'] = filename(value.get('path') or (args or {}).get('path'))
    if (not value.get('had_card') and status in ('completed','failed','stopped')
            and isinstance(value.get('warning'), str) and value['warning']):
        fields['warning'] = value['warning'][:500]
    return fields


def decision_summary(receipts, status, waiting=False):
    from core.execution.agent_turn import changes_something
    reason = 'You said no' if status == 'denied' else 'The card expired'
    lines = []
    for name, content in receipts[:-1]:
        if not changes_something(name) or name == 'work_prepare':
            continue
        value = receipt(content)
        state = outcome(value)
        if state in ('denied','expired','refused','needs_workspace'):
            continue
        if note := receipt_note(name, content):
            lines.append(note)
        elif state == 'proposed':
            lines.append('Waiting for you to decide.' + ('\n' + value['block'] if value.get('block') else ''))
        elif state == 'completed' and name in FILES:
            verb = {'fs_delete':'Deleted', 'fs_move':'Moved'}.get(name, 'Changed')
            lines.append(verb + ' ' + (filename(value.get('path')) or 'a file') + '.')
        elif name == 'shell_run' and (state == 'completed' or 'exit_code' in value):
            lines.append('Ran a command.' if not value.get('exit_code') else 'Ran a command that ended with an error.')
        elif state == 'completed' and name == 'checkpoint_restore':
            lines.append('Went back to an earlier version.')
        elif state == 'completed' and name in ('workspace_create','workspace_mount'):
            lines.append('Changed the project folder.')
        elif UNCERTAIN not in lines:
            lines.append(UNCERTAIN)
    if not lines and not waiting:  # Another card of this reply may have been answered with yes.
        return reason + ', so nothing was changed.'
    name, content = receipts[-1]
    action = ACTIONS.get(name, 'do the last step')
    if name in FILES:
        action = FILES[name] + ' ' + (filename(receipt(content).get('path')) or 'the file')
    return ' '.join([*lines, f'{reason}, so I did not {action}.'])


def summary(receipts, waiting=False):
    if not receipts:
        return 'The Builder finished without writing a report. No tool results were recorded in this turn.'
    last, content = receipts[-1]
    if last in FILES or last in ACTIONS:
        value = receipt(content)
        status = outcome(value)
        if status in ('denied','expired'):
            return decision_summary(receipts, status, waiting)
        if status == 'stopped' and value.get('detail'):
            return value['detail']
        if status == 'refused' and value.get('message'):
            return value['message']
    lines = []
    for name, content in receipts[-8:]:
        if note := receipt_note(name, content):
            lines.append(note)
            continue
        try:
            value = json.loads(content)
        except (ValueError, TypeError):
            lines.append(name + ': ' + str(content)[:180])
            continue
        if not isinstance(value, dict):
            lines.append(name + ': ' + str(value)[:180])
            continue
        error = value.get('error')
        if isinstance(error, dict) and error.get('code') == 'approval_expired':
            lines.append(name + ': approval expired; this action was not executed by this turn.')
        elif value.get('status') == 'proposed':
            lines.append(name + ': proposed; awaiting Apply.\n' + str(value.get('block') or ''))
        elif value.get('error'):
            lines.append(name + ': ' + str(value['error']))
        elif value.get('end_turn'):
            lines.append(name + ': ' + str(value.get('status','pending')) + '; ' + str(value.get('detail') or ''))
        elif 'exit_code' in value:
            lines.append(name + ': exit code ' + str(value['exit_code']) +
                         ('; output truncated' if value.get('truncated') else ''))
        else:
            lines.append(name + ': ' + str(value.get('status','result recorded')))
    return 'The Builder finished without writing a report.\n' + '\n'.join(lines)
