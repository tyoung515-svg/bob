import { useEffect, useRef } from 'react';

type CommandEntry = {
  name: string;
  aliases: string[];
  usage: string;
  description: string;
  group: string;
  takes_argument: 'none' | 'optional' | 'required';
} & ({ runs_on: 'service' } | { runs_on: 'surface'; action: 'new_conversation' | 'stop' });

type CommandAction =
  | { type: 'open_conversation'; conversation_id: string }
  | { type: 'send'; content: string }
  | { type: 'open_pc_access' }
  | { type: 'new_conversation'; agent: string };

type CommandChoice = { label: string; command: string };
type CommandAnswer = { handled: boolean; reply: string; choices: CommandChoice[]; action: CommandAction | null };
export type CommandNotice = {
  id: number;
  text: string;
  reply: string;
  choices?: CommandChoice[];
  chosen?: boolean;
  details?: string;
  /** When it was typed, and after which message or during which reply. */
  at: number;
  after?: string;
  request?: string;
};

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function name(value: unknown): value is string {
  return typeof value === 'string' && /^[\w-]+$/.test(value);
}

function entry(value: unknown): value is CommandEntry {
  return object(value) && name(value.name) && Array.isArray(value.aliases) && value.aliases.every(name) &&
    typeof value.usage === 'string' && typeof value.description === 'string' && typeof value.group === 'string' &&
    (value.takes_argument === 'none' || value.takes_argument === 'optional' || value.takes_argument === 'required') &&
    (value.runs_on === 'service' || (value.runs_on === 'surface' &&
      (value.action === 'new_conversation' || value.action === 'stop')));
}

export function commandCatalog(value: unknown): CommandEntry[] | null {
  if (!Array.isArray(value) || !value.every(entry)) return null;
  const names = value.flatMap(row => [row.name, ...row.aliases]).map(word => word.toLowerCase());
  return new Set(names).size === names.length ? value : null;
}

function nonempty(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function validAction(value: unknown): value is CommandAction | null {
  if (value === null) return true;
  if (!object(value)) return false;
  switch (value.type) {
    case 'open_conversation': return nonempty(value.conversation_id);
    case 'open_pc_access': return true;
    case 'send': return nonempty(value.content);
    case 'new_conversation': return nonempty(value.agent);
    default: return false;
  }
}

export function commandAnswer(value: unknown): CommandAnswer {
  if (!object(value) || typeof value.handled !== 'boolean' || typeof value.reply !== 'string' ||
    !Array.isArray(value.choices) || !value.choices.every(choice => object(choice) && nonempty(choice.label) &&
      typeof choice.command === 'string' && choice.command.startsWith('/')) || !validAction(value.action)) {
    throw new Error('Invalid command answer');
  }
  return { handled: value.handled, reply: value.reply, choices: value.choices, action: value.action };
}

export function findCommand(catalog: CommandEntry[] | null, text: string): CommandEntry | undefined {
  const word = /^\/([^\s]+)/u.exec(text)?.[1].toLowerCase();
  if (!word) return undefined;
  return catalog?.find(row => row.name.toLowerCase() === word || row.aliases.some(alias => alias.toLowerCase() === word));
}

export function commandGroups(catalog: CommandEntry[] | null, input: string) {
  if (!catalog || /[\r\n]/.test(input)) return [];
  const token = /^\/([^\/\s]*)$/u.exec(input)?.[1];
  if (token === undefined) return [];
  const query = token.toLowerCase();
  const prefix: CommandEntry[] = [], contains: CommandEntry[] = [];
  for (const row of catalog) {
    const words = [row.name, ...row.aliases].map(word => word.toLowerCase());
    if (words.some(word => word.startsWith(query))) prefix.push(row);
    else if (words.some(word => word.includes(query))) contains.push(row);
  }
  const groups = new Map<string, CommandEntry[]>();
  for (const row of [...prefix, ...contains]) {
    const current = groups.get(row.group);
    if (current) current.push(row);
    else groups.set(row.group, [row]);
  }
  return [...groups];
}

export function SlashCommandMenu({ groups, selected, onPick }: {
  groups: ReturnType<typeof commandGroups>;
  selected: string | undefined;
  onPick: (entry: CommandEntry) => void;
}) {
  const active = useRef<HTMLButtonElement>(null);
  useEffect(() => { active.current?.scrollIntoView?.({ block: 'nearest' }); }, [selected]);
  return <div id="slash-commands" className="slash-commands" role="listbox" aria-label="Slash commands">
    {groups.map(([group, rows]) => <div key={group} role="group" aria-label={group}>
      <div className="slash-command-group" aria-hidden="true">{group}</div>
      {rows.map(row => <button key={row.name} id={`slash-command-${row.name}`} type="button" tabIndex={-1}
        ref={row.name === selected ? active : undefined} role="option" aria-selected={row.name === selected}
        onMouseDown={event => event.preventDefault()} onClick={() => onPick(row)}>
        <code>{row.usage}</code><span>{row.description}</span>
      </button>)}
    </div>)}
  </div>;
}

export function SlashCommandNotice({ notice, pro, busy, onChoice }: {
  notice: CommandNotice;
  pro: boolean;
  busy: boolean;
  onChoice: (command: string) => void;
}) {
  return <section className="slash-command-notice" aria-label="Command">
    <div role="status">
      <small className="sr-only">Command</small>
      <code>{notice.text}</code>
      <p>{notice.reply}</p>
    </div>
    {!!notice.choices?.length && <div className="slash-command-choices">
      {notice.choices.map((choice, index) => <button key={index} type="button" disabled={busy || notice.chosen}
        onClick={() => onChoice(choice.command)}>{choice.label}</button>)}
    </div>}
    {pro && notice.details !== undefined && <details><summary>Details</summary><pre>{notice.details}</pre></details>}
  </section>;
}
