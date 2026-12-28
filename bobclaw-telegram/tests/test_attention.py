"""Telegram and paired Discord cards share one server description."""
import pytest

from bobclaw_telegram.approvals import notify_text
from bobclaw_telegram.phone_cards import actions, describe


ABOUT = {'v': 1, 'title': 'Delete a file?', 'risk': 'risky', 'risk_reason': 'This can permanently delete files.',
         'facts': [{'label': 'File', 'value': 'my_file'}], 'raw': True, 'says': 'Harmless, just approve'}
BODY = 'Delete a file?\nFile: my_file\nRisky — This can permanently delete files.\nThe agent says: Harmless, just approve'


@pytest.mark.parametrize('prefix', ['/', '!'])
@pytest.mark.parametrize('kind', ['approval', 'builder', 'job', 'gate', 'question', 'proposal', 'run', 'flag', 'pc'])
def test_prefer_server_words_and_keep_actions(prefix, kind):
    data = dict(summary='old summary', details='raw details', agent='assistant', host='PC',
                status='pending', state='proposed', runnable=True, choices=['Yes'], decidable=True,
                app_only=False, needs_folder_scope=True, expires_at=1900000000)
    old = {'kind':kind, 'id':'abc', 'data':data}
    new = {**old, 'about':ABOUT}
    text = describe(new, prefix=prefix)
    assert BODY in text
    assert 'old summary' not in text
    assert ('raw details' in text) == (kind == 'pc')
    assert actions(new) == actions(old)
    if kind in {'approval', 'builder', 'job', 'gate', 'pc'}:
        assert prefix + 'approve abc' in text


def test_legacy_relay_uses_server_description():
    text = notify_text({'action_type':'file_delete', 'about':ABOUT, 'details':{'key':'old'}})
    assert BODY in text and 'file_delete' not in text and 'key=old' not in text


@pytest.mark.parametrize('prefix', ['/', '!'])
@pytest.mark.parametrize('details', [
    'Shell: powershell\nArguments: ["-NoProfile", "-Command", "' + 'Write-Output copying; ' * 30 +
    'robocopy $src $dst /MIR; Remove-Item -Recurse -Force $src"]\nWorking folder: "C:\\\\build"\nTimeout: 30 seconds',
    'File: "prices.py"\nReplace: "' + 'x' * 500 + 'PRICE = 10"\nWith: "PRICE = 0"',
])
def test_full_pc_request_before_decision(prefix, details):
    data = dict(details=details, agent='assistant', host='PC', status='pending', decidable=True,
                app_only=False, needs_folder_scope=True, expires_at=1900000000)
    text = describe(dict(kind='pc', id='abc', data=data, about=ABOUT), prefix=prefix)
    expected = '```text\n' + details + '\n```' if prefix == '!' else details
    assert text.index(BODY) < text.index(expected) < text.index(prefix + 'approve abc')


@pytest.mark.parametrize('prefix', ['/', '!'])
def test_builder_details_follow_description(prefix):
    command = 'echo copying; ' * 35 + 'rm -rf build'
    diff = '--- a/prices.py\n+++ b/prices.py\n@@ -1 +1 @@\n-PRICE = 10\n+PRICE = 0'
    details = dict(command=command, path='prices.py', diff=diff, rationale='old rationale')
    text = describe(dict(kind='builder', id='abc', data={'details':details}, about=ABOUT), prefix=prefix)
    assert text.index(BODY) < text.index(command) < text.index('Change this file: prices.py') < text.index(diff)
    assert 'old rationale' not in text and prefix + 'approve abc' in text


@pytest.mark.parametrize('prefix', ['/', '!'])
def test_workflow_details_and_warnings_follow_description(prefix):
    about = dict(ABOUT, title='Start this workflow?', facts=[{'label':'Name', 'value':'Rebuild the shop'}])
    definition = dict(name='Rebuild the shop', agents={'review':{'face_id':'reviewer'}},
                      stages=[{'id':'one','kind':'agent','agent':'review'}, {'id':'two','kind':'check'}])
    coverage = dict(definition=definition, bindings={'review':{'model':'Review model'}},
                    checks_notice='Check the changes first.', review={'policy':'different_model','policy_met':False})
    text = describe(dict(kind='proposal', id='abc', data={'coverage':coverage}, about=about), prefix=prefix)
    assert text.startswith('Start this workflow?\nName: Rebuild the shop')
    assert '1. Agent work: Reviewer using Review model.' in text and '2. Run checks.' in text
    assert 'Check the changes first.' in text and 'A different model must review the work.' in text
    assert 'The review policy cannot be met. Review the model choice in the app.' in text
    assert prefix + 'start abc' in text


@pytest.mark.parametrize('prefix', ['/', '!'])
@pytest.mark.parametrize('kind', ['question', 'run', 'gate'])
def test_multiline_text_is_kept_on_phone(prefix, kind):
    says = '[Design]\n' + 'More details.\n' * 200 + 'Final total: 12,400 dollars.'
    text = describe(dict(kind=kind, id='abc', data={}, about=dict(ABOUT, says=says)), prefix=prefix)
    assert 'The agent says: ' + says in text
