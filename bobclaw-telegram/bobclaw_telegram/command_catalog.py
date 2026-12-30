"""Command metadata shared by the gateway and both phone transports."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Command:
    name: str
    usage: str
    description: str
    group: str = 'Chatting'
    takes_argument: str = 'none'
    aliases: tuple[str, ...] = ()
    app: str | None = None
    phone: str | None = 'service'
    phone_help: tuple[tuple[str, str], ...] = ()
    phone_usage: str | None = None
    phone_argument: str | None = None
    requires_conversation: bool = False

    def route(self, surface):
        return getattr(self, surface)

    def listing(self, surface):
        route = self.route(surface)
        item = dict(name=self.name, aliases=self.aliases, usage=self.usage_for(surface),
                    description=self.description, group=self.group, takes_argument=self.argument_for(surface),
                    runs_on='service' if route == 'service' else 'surface')
        if route != 'service':
            item['action'] = route
        return item

    def usage_for(self, surface):
        return (self.phone_usage or self.usage) if surface == 'phone' else self.usage

    def argument_for(self, surface):
        return (self.phone_argument or self.takes_argument) if surface == 'phone' else self.takes_argument


CATALOG = (
    Command('new', '/new', 'start a conversation', app='new_conversation', phone='new_conversation'),
    Command('stop', '/stop', 'stop the current reply', app='stop', phone='stop',
            phone_help=(('/stop id', 'stop a run'),), phone_usage='/stop [id]',
            phone_argument='optional'),
    Command('agent', '/agent [id]', 'choose an agent', takes_argument='optional',
            aliases=('agents',), app='service', phone='agent'),
    Command('model', '/model [number, name, or default]', 'show or choose the model for this conversation',
            takes_argument='optional', app='service', phone='model', requires_conversation=True),
    Command('effort', '/effort [number, level, or default]', 'show or choose reasoning effort for this conversation',
            takes_argument='optional', aliases=('reasoning',), app='service', phone='effort',
            requires_conversation=True),
    Command('wake', '/wake [stop | resume | cancel <n>]', 'show waking and its timers',
            takes_argument='optional', phone='wake',
            phone_help=(('/wake stop', 'pause automatic turns here'),
                        ('/wake resume', 'resume automatic turns here'),
                        ('/wake cancel <n>', 'cancel the timer numbered n in the last list'))),
    Command('help', '/help [command]', 'show these commands', takes_argument='optional',
            aliases=('commands',), app='service'),
    Command('title', '/title [text]', 'show or set the title of this conversation',
            takes_argument='optional', app='service', requires_conversation=True),
    Command('retry', '/retry', 'send your last message again', app='service', requires_conversation=True),
    Command('pc', '/pc [ask|auto|yolo|off|on]', 'show or set how agents work on your PC', 'Deciding', 'optional', app='service',
            phone_usage='/pc [approve|auto|yolo [folder] | off]', phone_argument='optional',
            requires_conversation=True),
    Command('approve', '/approve [id]', 'approve a card', 'Deciding', 'optional', phone='approve'),
    Command('reject', '/reject [id]', 'reject a card', 'Deciding', 'optional', ('deny',), phone='reject'),
    Command('answer', '/answer [id] words', 'answer a question', 'Deciding', 'required', phone='answer'),
    Command('start', '/start [id]', 'start a shown workflow', 'Deciding', 'optional', phone='start'),
    Command('resolve', '/resolve id choice guidance', 'record a failure decision', 'Deciding', 'required',
            phone='resolve'),
    Command('status', '/status', 'show running and waiting work', 'Runs', phone='status'),
    Command('runs', '/runs', 'show running and waiting work', 'Runs', phone='runs'),
    Command('pause', '/pause id', 'pause a run', 'Runs', 'required', phone='pause'),
    Command('resume', '/resume id', 'resume a run', 'Runs', 'required', phone='resume'),
    Command('message', '/message id words', 'guide a run', 'Runs', 'required', phone='message'),
    Command('sessions', '/sessions [number]', 'list or open recent conversations', 'Runs', 'optional',
            ('conversations',), app='service'),
    Command('usage', '/usage', 'show turn and token counts for this conversation', 'Bob', app='service',
            requires_conversation=True),
    Command('version', '/version', 'show the build, host, and Windows app connection', 'Bob', app='service'),
    Command('platforms', '/platforms', 'show phone links and the Windows app connection', 'Bob', app='service'),
)

BY_NAME = {name: command for command in CATALOG for name in (command.name, *command.aliases)}


def help_text(surface):
    lines = []
    for group in ('Chatting', 'Deciding', 'Runs', 'Bob'):
        entries = [c for c in CATALOG if c.group == group and c.route(surface)]
        if not entries:
            continue
        lines.append(group)
        for command in entries:
            usage = command.usage
            if surface == 'phone' and group == 'Chatting':
                usage = usage.split()[0]
            lines.append(f'{usage} — {command.description}')
            if surface == 'phone' and command.name != 'stop':
                lines.extend(f'{usage} — {detail}' for usage, detail in command.phone_help)
            if surface == 'phone' and command.name == 'pause':
                stop = BY_NAME['stop']
                lines.extend(f'{usage} — {detail}' for usage, detail in stop.phone_help)
        if surface == 'phone' and group == 'Runs':
            lines.append('For a team run, put team before its id.')
    return '\n'.join(lines)
