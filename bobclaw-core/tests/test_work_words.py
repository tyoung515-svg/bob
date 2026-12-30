"""Calendar, task and board proposals as the owner reads them: days, times and changes in words."""
import json
import re

import pytest

from core.execution.attention import describe, readable
from core.work import words

HOME = 'Pacific/Auckland'
ITEM = dict(start='2027-01-02T08:15:00+13:00', zone=HOME, minutes=180, repeat='none', every=1, until=None)


def proposal(**more):
    return {**dict(kind='calendar', action='change', id='0f6b', revision=41, change_id=None, fields={}, note='You asked.',
                   summary='Change Lake trip.', author=dict(kind='agent', name='Planner', face_id='planner'),
                   zone=HOME, day='2026-12-29', clock=None, item=ITEM), **more}


def card(**more):
    about = describe('approval', dict(action_type='work_change', details=proposal(**more)))
    return {f['label']: f['value'] for f in about['facts']}


def test_the_reported_card():
    changes = dict(start=['2027-01-02T08:30:00+13:00', '2027-01-02T08:15:00+13:00'], minutes=[165, 180])
    want = {'What': 'Change Lake trip', 'When': 'Saturday 2 January, 8:15 (was 8:30)', 'Length': '3 hours (was 2 h 45 min)'}
    assert card(summary='Change Lake trip for Saturday 2 January, 8:15.', changes=changes) == want
    # A proposal that was already waiting before the update has none of the extra fields.
    old = proposal(summary='Change Lake trip for 2027-01-02 at 08:15.', changes=changes)
    for key in ('zone', 'day', 'clock', 'item'):
        old.pop(key)
    about = describe('approval', dict(action_type='work_change', details=old))
    assert {f['label']: f['value'] for f in about['facts']} == {
        **want, 'When': 'Saturday 2 January 2027, 8:15 (was 8:30)'}


@pytest.mark.parametrize('old, new, text', [
    ('2027-01-02T08:15:00+13:00', '2027-01-03T08:15:00+13:00', 'Sunday 3 January, 8:15 (was Saturday 2 January)'),
    ('2027-01-02T08:15:00+13:00', '2027-01-03T20:00:00+13:00', 'Sunday 3 January, 20:00 (was Saturday 2 January, 8:15)'),
    ('2027-01-02', '2027-01-02T08:15:00+13:00', 'Saturday 2 January, 8:15 (was all day)'),
    ('2027-01-02T08:15:00+13:00', '2027-01-02', 'Saturday 2 January, all day (was 8:15)'),
    ('2027-01-02', '2027-01-04', 'Monday 4 January, all day (was Saturday 2 January)'),
    # Stored elsewhere, read at home: 22:00 in Lisbon is the next morning.
    ('2027-01-01T18:00:00+00:00', '2027-01-01T22:00:00+00:00', 'Saturday 2 January, 11:00 (was 7:00)'),
    ('2027-01-02T08:15:00+13:00', '2028-01-02T08:15:00+13:00', 'Sunday 2 January 2028, 8:15 (was Saturday 2 January)'),
])
def test_when(old, new, text):
    assert card(changes=dict(start=[old, new]), item={**ITEM, 'start': new})['When'] == text


def waiting_before(summary, action='change', **changes):
    """A request made before 2026-12-29: no zone, no day, no item."""
    old = proposal(summary=summary, action=action, changes=changes)
    for key in ('zone', 'day', 'clock', 'item'):
        old.pop(key)
    return {f['label']: f['value'] for f in describe('approval', dict(action_type='work_change', details=old))['facts']}


def test_an_older_request_says_where_a_foreign_time_is():
    # The summary was the only place that named Lisbon. For an owner in Jakarta this is Tuesday, 6:45.
    for new in ('2027-01-04T23:45:00+00:00', '2027-01-05T06:45:00+07:00'):
        assert waiting_before('Change Call for 2027-01-04 at 23:45 (Europe/Lisbon).', start=['2027-01-04T22:30:00+00:00', new]) == {
            'What': 'Change Call', 'When': 'Monday 4 January 2027, 23:45 Lisbon time (was 22:30)'}
    # Stored with another offset than the owner's: the summary had the owner's own time.
    assert waiting_before('Change Call for 2027-01-05 at 06:45.', start=['2027-01-04T22:30:00+00:00', '2027-01-04T23:45:00+00:00'])[
        'When'] == 'Tuesday 5 January 2027, 6:45 (was 5:30)'
    assert waiting_before('Add Call for 2027-01-04 at 10:00 (Europe/Lisbon).', 'create', start=[None, '2027-01-04T10:00:00+00:00'],
                          zone=[None, 'Europe/Lisbon'])['When'] == 'Monday 4 January 2027, 10:00 Lisbon time'
    assert waiting_before('Change Yoga.', every=[1, 2])['Repeats'] == 'every 2nd time (was every time)'
    assert waiting_before('Change Yoga.', repeat=['none', 'weekly'])['Repeats'] == 'weekly (was does not repeat)'
    assert waiting_before('Change Trip for 2027-01-04.', start=['2027-01-03', '2027-01-04'])['When'] == (
        'Monday 4 January 2027, all day (was Sunday 3 January 2027)')


@pytest.mark.parametrize('old, new, text', [
    ('2027-01-04T22:30:00+00:00', '2027-01-04T23:45:00+00:00', 'Monday 4 January, 23:45 Lisbon time (was 22:30)'),
    ('2027-01-04', '2027-01-04T23:45:00+00:00', 'Monday 4 January, 23:45 Lisbon time (was all day)'),
    ('2027-01-04T22:30:00+00:00', '2027-01-04', 'Monday 4 January, all day (was 22:30 Lisbon time)'),
])
def test_a_time_has_a_place_when_nobody_knows_where_the_owner_is(old, new, text):
    item = {**ITEM, 'start': new, 'zone': 'Europe/Lisbon'}
    assert card(zone=None, summary='Change Call for Monday 4 January, 23:45.', changes=dict(start=[old, new]), item=item) == {
        'What': 'Change Call', 'When': text}


def test_a_new_entry_names_the_place_once_and_a_task_its_offset():
    item = {**ITEM, 'start': '2027-01-04T10:00:00+00:00', 'zone': 'Europe/Lisbon'}
    assert card(zone=None, action='create', summary='Add Call for Monday 4 January, 10:00.', item=item,
                changes=dict(start=[None, item['start']], zone=[None, 'Europe/Lisbon'])) == {
        'What': 'Add Call', 'When': 'Monday 4 January, 10:00 Lisbon time'}
    for due, text in (('2027-01-08T10:00:00+07:00', '10:00 UTC+7'), ('2027-01-08T10:00:00Z', '10:00 UTC'),
                      ('2027-01-08T10:00:00-03:30', '10:00 UTC-3:30')):
        assert card(kind='task', zone=None, summary='Change Basil.', item=None, changes=dict(due=[None, due]))['Due'] == (
            f'Friday 8 January, {text} (was no due date)')


def test_twelve_hour_clock_where_the_owner_chose_it():
    assert card(clock='12', changes=dict(start=['2027-01-02T00:05:00+13:00', '2027-01-02T20:15:00+13:00']))['When'] == (
        'Saturday 2 January, 8:15 PM (was 12:05 AM)')


@pytest.mark.parametrize('minutes, text', [(1, '1 minute'), (45, '45 minutes'), (60, '1 hour'), (165, '2 h 45 min'),
                                           (1440, '1 day'), (1500, '1 day 1 h'), (10080, '7 days')])
def test_length(minutes, text):
    assert words.length(minutes) == text


@pytest.mark.parametrize('changes, text', [
    (dict(repeat=['none', 'weekly']), 'every Saturday (was does not repeat)'),
    (dict(repeat=['none', 'weekly'], every=[1, 2]), 'every 2 weeks on Saturday (was does not repeat)'),
    (dict(repeat=['daily', 'weekdays']), 'Monday to Friday (was every day)'),
    (dict(repeat=['weekly', 'monthly']), 'every month on the 2nd (was every Saturday)'),
    (dict(repeat=['none', 'monthly'], every=[1, 12]), 'every year on 2 January (was does not repeat)'),
    (dict(repeat=['daily', 'daily'], until=[None, '2027-01-31']), 'every day, until Sunday 31 January (was every day)'),
    (dict(repeat=['daily', 'none']), 'does not repeat (was every day)'),
])
def test_repeats(changes, text):
    item = {**ITEM, **{k: v[1] for k, v in changes.items()}}
    assert card(changes=changes, item=item)['Repeats'] == text


@pytest.mark.parametrize('new, text', [
    (dict(repeat='weekdays'), 'Monday to Friday in New York'),
    (dict(repeat='weekdays', until='2027-01-29'), 'Monday to Friday in New York, until Friday 29 January'),
    (dict(repeat='weekly'), 'every week'),
    (dict(repeat='daily', until='2027-01-29'), 'every day, until Friday 29 January in New York'),
])
def test_days_that_are_other_days_for_the_owner_say_where(new, text):
    # 20:00 in New York is the next morning in Jakarta, so the owner has it from Tuesday to Saturday.
    item = {**ITEM, 'start': '2027-01-04T20:00:00-05:00', 'zone': 'America/New_York', **new}
    changes = dict(start=[None, item['start']], zone=[None, item['zone']], **{k: [None, v] for k, v in new.items()})
    shown = card(action='create', zone='Asia/Jakarta', summary='Add Call.', changes=changes, item=item)
    assert shown['Repeats'] == text and shown['When'] == 'Tuesday 5 January, 8:00'
    # In the morning there it is the same day here, and the plain words are right.
    item['start'] = '2027-01-04T10:00:00-05:00'
    same = card(action='create', zone='Asia/Jakarta', summary='Add Call.', item=item, changes={**changes, 'start': [None, item['start']]})
    assert 'New York' not in same['Repeats']


@pytest.mark.parametrize('old, new, remind, text', [
    ('2027-01-02', '2027-01-02T15:00:00+13:00', -540, '9 hours after the start (was 9:00 on the day)'),
    ('2027-01-02T15:00:00+13:00', '2027-01-02', 0, '0:00 on the day (was at the start)'),
    ('2027-01-02', '2027-01-03', -540, None), ('2027-01-02', '2027-01-02T15:00:00+13:00', None, None),
])
def test_a_reminder_that_changes_its_meaning_is_on_the_card(old, new, remind, text):
    item = {**ITEM, 'start': new, 'remind': remind}
    assert card(changes=dict(start=[old, new]), item=item).get('Reminder') == text


@pytest.mark.parametrize('minutes, whole, text', [
    (None, False, 'no reminder'), (0, False, 'at the start'), (10, False, '10 minutes before'), (1440, False, '1 day before'),
    (-540, False, '9 hours after the start'), (-540, True, '9:00 on the day'), (360, True, '18:00 the day before'),
    (2 * 1440 - 540, True, '9:00 2 days before'), (0, True, '0:00 on the day'),
])
def test_reminder(minutes, whole, text):
    assert words.reminder(minutes, whole) == text


def test_new_entry_says_only_what_it_has():
    changes = dict(title=['', 'Swim'], start=[None, ITEM['start']], zone=[None, HOME], minutes=[0, 45], remind=[None, 10])
    assert card(action='create', summary='Add Swim for Saturday 2 January, 8:15.', changes=changes) == {
        'What': 'Add Swim', 'When': 'Saturday 2 January, 8:15', 'Length': '45 minutes', 'Reminder': '10 minutes before'}
    abroad = dict(changes, start=[None, '2027-01-04T10:00:00+00:00'], zone=[None, 'Europe/Lisbon'])
    shown = card(action='create', summary='Add Swim for Monday 4 January, 10:00 (Lisbon time).', changes=abroad)
    assert shown['When'] == 'Monday 4 January, 23:00' and shown['Time zone'] == 'Lisbon, where it is 10:00 then'


def test_deleting_says_which_day_and_that_all_of_them_go():
    assert card(action='delete', summary='Delete Swim.', changes={}, item={**ITEM, 'repeat': 'weekly'}) == {
        'What': 'Delete Swim', 'When': 'Saturday 2 January, 8:15', 'Repeats': 'every Saturday'}
    assert card(action='undo', summary='Restore Swim.', changes={}) == {'What': 'Restore Swim', 'When': 'Saturday 2 January, 8:15'}


def test_tasks_and_board():
    assert card(kind='task', summary='Change Basil, due Friday 8 January.', item=None,
                changes=dict(due=[None, '2027-01-08'], project_id=['Garden', None])) == {
        'What': 'Change Basil', 'Due': 'Friday 8 January (was no due date)', 'Project': 'no project (was Garden)'}
    assert card(kind='task', summary='Mark Basil as done.', item=None, changes=dict(done=[False, True])) == {
        'What': 'Mark Basil as done', 'Done': 'yes (was no)'}
    assert card(kind='task', summary='Move Basil.', item=None, changes=dict(before_id=['Eggs', None]))['Place'] == (
        'at the end (was above Eggs)')
    assert card(kind='project', action='move', summary='Move Kitchen to Review.', item=None,
                changes=dict(place=['Planned, at the end', 'Review, above Garden']))['Place'] == (
        'Review, above Garden (was Planned, at the end)')


@pytest.mark.parametrize('summary, left', [
    ('Added Tea for two.', 'Added Tea for two.'), ('Added Tea for Monday.', 'Added Tea for Monday.'),
    ('Added Tea for two for Monday 4 January, 8:15 PM.', 'Added Tea for two.'),
    ('Changed Call for Monday 4 January 2028, 10:00 (Lisbon time).', 'Changed Call.'),
    ('Changed Call for 2027-01-04 at 10:00 (Europe/Lisbon).', 'Changed Call.'),
    ('Added Basil, due 2027-01-04.', 'Added Basil.'), ('Changed Party for Monday 4 January.', 'Changed Party.'),
])
def test_the_day_is_said_once(summary, left):
    assert words.without_when(summary) == left


def test_details_are_a_whole_readable_list():
    notes = 'First line\n' + 'x' * 900 + ' end'
    changes = {'start': ['2027-01-02T08:30:00+13:00', ITEM['start']], 'remind': [None, 10], 'notes': ['', notes],
               'agent.task': [None, 'Bring towels'], 'agent.max_calls': [None, 50]}
    shown = readable('work_change', proposal(changes=changes))
    assert shown == {'What': 'Change Lake trip', 'Task': 'Bring towels (was no task)', 'Limit': 'at most 50 steps (was no limit)',
                     'When': 'Saturday 2 January, 8:15 (was 8:30)', 'Reminder': '10 minutes before (was no reminder)',
                     'Notes': notes + ' (was no notes)', 'Asked by': 'Planner'}
    text = json.dumps(shown)
    for raw in ('0f6b', '41', 'planner', 'T08', '+13:00', 'remind"', 'minutes"', 'agent.', 'revision'):
        assert raw not in text
    # Everything the card has to shorten is whole in the details.
    assert '(shortened)' in card(changes=changes)['Notes'] and '(shortened)' not in text


def test_line_breaks_in_a_note_are_not_codes_on_the_card():
    note = 'Line one: towels.\r\nWhen: Monday 4 January, 9:00\n\n- keys'
    assert card(changes=dict(notes=['', note]))['Notes'] == 'Line one: towels. / When: Monday 4 January, 9:00 / - keys (was no notes)'
    assert readable('work_change', proposal(changes=dict(notes=['', note])))['Notes'] == note.replace('\r', '') + ' (was no notes)'
    request = describe('approval', dict(action_type='task_approval', details=dict(task='Send this:\nHello')))
    assert request['facts'] == [{'label': 'Request', 'value': 'Send this: / Hello'}]


def test_an_agents_new_entry_says_what_and_when_first():
    item = {**ITEM, 'repeat': 'weekly', 'minutes': 0}
    details = proposal(action='create', summary='Add Evening summary for Saturday 2 January, 8:15.', item=item, changes={
        'agent.task': [None, 'Write the summary.'], 'agent.team': [None, 'balance-budget'], 'agent.max_calls': [None, 20],
        'title': ['', 'Evening summary'], 'who': ['person', 'agent'], 'start': [None, ITEM['start']], 'zone': [None, HOME],
        'repeat': ['none', 'weekly']})
    facts = describe('approval', dict(action_type='work_change', details=details))['facts']
    assert [(f['label'], f['value']) for f in facts] == [
        ('What', 'Add Evening summary'), ('When', 'Saturday 2 January, 8:15'), ('Task', 'Write the summary.'),
        ('Team', 'Balance budget'), ('Limit', 'at most 20 steps'), ('Details', 'Repeats: every Saturday · For: an agent')]
    assert list(readable('work_change', details))[:2] == ['What', 'When']


def test_look_details_name_the_settings():
    patch = dict(accent='#7b3fe4', thread=dict(clock='12'), tabs=[dict(id='chat', label='Chats'), 'today'], css=None,
                 devices={'pc-0f6b41': dict(look=dict(type=dict(size=120)))}, agentOrder=['builder'], motion=False)
    shown = readable('look_change', dict(patch=patch, base_revision=7, note='', agent='builder'))
    shown.pop('Changes')
    assert shown == {'Accent': '#7b3fe4', 'Thread, clock': '12', 'Tabs': 'Chats, today', 'Custom styles': "back to Bob's own",
                     'On one device, type, size': '120', 'Agent order': 'builder', 'Motion': 'off'}


def test_what_cannot_be_read_and_other_approvals_stay_as_stored():
    broken = dict(kind='calendar', changes=dict(start=['x', 'y']), summary='Change X.')
    assert readable('work_change', broken) is broken
    other = dict(task='Send it', face_id='researcher', command='rm x')
    assert readable('task_approval', dict(other, thread_id='0f6b:41')) == other
    assert readable('task_approval', None) is None
    assert describe('approval', dict(action_type='work_change', details=broken))['title'] == 'Review this request.'


def test_no_card_shows_an_iso_time_or_a_field_name():
    every = {'title': ['A', 'B'], 'who': ['person', 'agent'], 'start': [ITEM['start'], '2027-03-02T09:00:00+13:00'],
             'zone': [HOME, 'Asia/Tokyo'], 'minutes': [0, 90], 'repeat': ['none', 'monthly'], 'every': [1, 2],
             'until': [None, '2027-12-31'], 'remind': [0, 30], 'due': ['2027-01-02T10:00:00+13:00', None],
             'done': [True, False], 'before_id': [None, 'C'], 'project_id': [None, 'P'], 'conversation_id': [None, 'Q'],
             'agent.workflow': [None, 'W']}
    for key in every:
        text = json.dumps([card(changes={key: every[key]}), readable('work_change', proposal(changes={key: every[key]}))])
        assert not re.search(r'\d{4}-\d\d|T\d\d:|[+]\d\d:\d\d|_|\bNone\b|agent\.', text), text
    text = json.dumps(card(changes=every))
    assert not re.search(r'\d{4}-\d\d|T\d\d:|_|\bNone\b', text), text
