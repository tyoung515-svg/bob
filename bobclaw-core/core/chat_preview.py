"""Short chat excerpts. Leave the original message and its cards intact."""
import json
import re


_BLOCK = re.compile(r'```bob-([\w-]+)[^\n]*\n?(.*?)(?:\n```|\Z)', re.DOTALL)


def words(content):
    if not content or '```bob-' not in content:
        return content
    text = ' '.join(_BLOCK.sub(' ', content).split())
    if text:
        return text
    block = _BLOCK.search(content)
    if block and block[1] == 'builder-approval':
        try:
            card = json.loads(block[2])
            title = card.get('display', {}).get('title') or card.get('about', {}).get('title')
            if isinstance(title, str) and title:
                return 'Waiting for you: ' + title
        except (ValueError, AttributeError, RecursionError):
            pass
        return 'Waiting for you'
    return 'Open the chat for details.'


def preview(content):
    return words(content)[:120] if content else content
