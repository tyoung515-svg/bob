"""Shared conversation preference wording and choice parsing."""

EFFORT_UNSUPPORTED = 'This model has no reasoning effort setting.'


def agent_name(face):
    return 'Assistant' if face == 'assistant' else face


def model_pin(choice):
    return {key: choice[key] for key in ('backend', 'model')}


def model_choice(choices, selection):
    if selection.isdecimal() and len(selection) <= 6 and 1 <= int(selection) <= len(choices):
        return choices[int(selection) - 1]
    key = selection.casefold()
    matches = [choice for choice in choices if key in
               (choice['model'].casefold(), choice['label'].casefold(),
                (choice['backend'] + '/' + choice['model']).casefold())]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise CardChoice('That name appears under more than one provider. Choose its number.')
    raise CardChoice('That model is not in the catalog. Open the model menu for the current choices.')


def effort_choice(choices, selection):
    selection = selection.casefold()
    if selection == 'default':
        return None
    if selection in choices:
        return selection
    if selection.isdecimal() and len(selection) <= 6 and 1 <= int(selection) <= len(choices):
        return choices[int(selection) - 1]
    raise CardChoice('Choose default or one of: ' + ', '.join(choices) + '.')


def model_summary(value):
    selection = value['effective']
    if not selection['backend']:
        return 'No model is set up for this agent.'
    source = {'conversation': 'pinned here', 'agent': 'set for this agent', 'default': 'the default'}[selection['source']]
    if selection['reason']:
        return f"{selection['label']} is {source} but cannot answer right now. {selection['reason']}"
    return f"{selection['label']} will answer next ({source})."


def effort_summary(value):
    effort = value['effort']['value']
    effective = value['effective']
    if effective.get('backend') in {'openai_codex', 'codex_code'} and effective.get('model'):
        model = effective['model']
        if effort:
            return f'Reasoning effort for the next turn with {model} is {effort} (pinned here).'
        return f'The next turn will use {model} with its default reasoning effort.'
    return f'Reasoning effort for the next turn is {effort} (pinned here).' if effort else (
        'The next turn will use the model’s default reasoning effort.')


class CardChoice(ValueError):
    pass
