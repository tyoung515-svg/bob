"""Bound the earlier-stage evidence repeated in a workflow prompt."""
from .models import canonical, digest

TOOL_RECEIPT_CHARS = 8192
CHECK_RECEIPT_CHARS = 4096


def without_envelopes(value):
    if isinstance(value, dict):
        return {k: without_envelopes(v) for k, v in value.items() if k != 'envelope'}
    if isinstance(value, list):
        return [without_envelopes(v) for v in value]
    return value


def _small_fields(result, fields):
    return {k: v[:240] if isinstance(v, str) else v for k in fields
            if (v := result.get(k)) is not None and isinstance(v, (str, bool, int, float))}


def _bounded_receipts(rows, limit, location, *, tools):
    if not rows:
        return []
    marker = {'omitted_receipts':len(rows), 'full_receipts':location}
    room = limit - len(canonical(marker)) - 1
    result = []
    used = 2
    for row in rows:
        value = row.get('result', {}) if tools else row
        approval = value.get('approval') or {}
        detail = approval.get('detail') or {}
        entry = _small_fields(value, ('path', 'target', 'cwd', 'status', 'state', 'exit_code',
                                      'passed', 'check_id', 'cleanup', 'approval_id'))
        if tools:
            entry['tool'] = row['tool']
            if not (entry.get('status') or entry.get('state')):
                entry['status'] = 'failed' if value.get('error') else 'observed'
        target = value.get('path') or value.get('target') or detail.get('path') or row.get('target')
        if isinstance(target, str):
            entry['target'] = target[:240]
        entry['digest'] = digest(row)
        entry['result'] = without_envelopes(value)
        size = len(canonical(entry)) + 1
        if size > 1024 or used + size > room:
            del entry['result']
            entry['body_omitted'] = True
            size = len(canonical(entry)) + 1
        if used + size > room:
            break
        result.append(entry)
        used += size
    if len(result) < len(rows) or any(row.get('body_omitted') for row in result):
        result.append({**marker,'omitted_receipts':len(rows)-len(result)})
    return result


def prior_receipt(stage, faces, run_id):
    location = {'run_id': run_id, 'stage_key': stage['key'],
                'conversation_id': stage.get('conversation_id'),
                'artifact_id': stage.get('receipt_artifact_id')}
    output = without_envelopes(stage['output'])
    checks = _bounded_receipts(stage.get('checks',output.get('checks',[])), CHECK_RECEIPT_CHARS,
                               {**location,'artifact_id':stage.get('check_artifact_id')}, tools=False)
    if 'checks' in output:
        output['checks'] = checks
    return {'key': stage['key'], 'unit_id': stage.get('unit_id'),
            'face': stage.get('face') or faces.get(stage.get('agent_alias'), {}).get('face_id'),
            'state': stage['state'], 'actual_models': without_envelopes(stage.get('actual_models', [])),
            'output': output, 'checks': checks,
            'receipts': _bounded_receipts(stage.get('receipts', []), TOOL_RECEIPT_CHARS, location, tools=True)}


def stored_envelope(envelope):
    # The conversation's user message preserves the exact input. Keeping the
    # repeated prior answers here would make even flat workflow state quadratic.
    return {k: v for k, v in envelope.items() if k != 'prior_receipts'}


def compact_stage_envelopes(record):
    for stage in record['run']['stages']:
        if 'prior_receipts' in (stage.get('envelope') or {}):
            stage['envelope'] = stored_envelope(stage['envelope'])
    return record
