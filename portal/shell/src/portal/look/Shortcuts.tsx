import { useEffect, useRef, useState } from 'react';
import { catalog, clean, type Look, type Patch } from './resolve';
import { entries } from './entries';
import { useLook } from './store';

const modifiers = ['Ctrl', 'Alt', 'Shift', 'Meta'];
const editing = new Set(['Ctrl+A','Ctrl+C','Ctrl+V','Ctrl+X','Ctrl+Y','Ctrl+Z','Ctrl+Shift+Z']);
const reserved = 'Ctrl+Alt+0';
function normalize(value: string) {
  const parts = value.split('+'),
    key = parts.pop()!;
  return [...modifiers.filter((m) => parts.includes(m)), key.length === 1 ? key.toUpperCase() : key].join('+');
}
function chord(e: KeyboardEvent) {
  let key = e.key.replace(/^Arrow/, '').replace(/^ $/, 'Space');
  const other = key.length === 1 && key > '~';
  if (other && /^Key[A-Z]$/.test(e.code)) key = e.code.slice(3);
  if ((other || e.shiftKey) && /^Digit/.test(e.code)) key = e.code.slice(5);
  if (other || e.shiftKey)
    key =
      (
        {
          Comma: ',',
          Period: '.',
          Slash: '/',
          Semicolon: ';',
          Quote: "'",
          BracketLeft: '[',
          BracketRight: ']',
          Backslash: '\\',
          Backquote: '`',
          Equal: '=',
          Minus: '-',
        } as Patch
      )[e.code] ?? key;
  return normalize(
    [e.ctrlKey && 'Ctrl', e.altKey && 'Alt', e.shiftKey && 'Shift', e.metaKey && 'Meta', key].filter(Boolean).join('+'),
  );
}
export function shortcuts(look: Look) {
  const keys = look.wide.keys as Patch;
  const rows = [
    ...catalog.commands.map((id) => ({ id, name: (catalog.labels.commands as Patch)[id] as string })),
    ...Array.from(entries(look).values()),
  ].map(({ id, name }) => ({ id, name, key: normalize(typeof keys[id] === 'string' ? keys[id] : '') }));
  return rows.map((row) => ({
    ...row,
    collision: row.key && rows.find((other) => row.id !== other.id && other.key === row.key)?.name,
  }));
}

export function KeyEditor({ set }: { set: (path: string, value: unknown, label: string) => void }) {
  const { look } = useLook();
  const [problem, report] = useState('');
  return (
    <details className="key-editor">
      <summary>{catalog.settings['wide.keys.*'].label}</summary>
      <p>
        Focus a shortcut and press the keys you want. Delete clears it. {reserved} always opens the recommended look.
      </p>
      {problem && <p role="alert">{problem}</p>}
      {shortcuts(look).map(({ id, name, key, collision }) => (
        <div className="look-row" key={id}>
          <label>
            {name}
            <input
              aria-label={name + ' shortcut'}
              placeholder="No shortcut"
              value={key}
              readOnly
              data-panel-shortcuts="off"
              onKeyDown={(e) => {
                if (
                  ['Control', 'Shift', 'Meta', 'Alt', 'AltGraph'].includes(e.key) ||
                  (!e.ctrlKey && !e.altKey && !e.metaKey && ['Tab', 'Escape'].includes(e.key))
                )
                  return;
                e.preventDefault();
                e.stopPropagation();
                const value = ['Delete', 'Backspace'].includes(e.key) ? '' : chord(e.nativeEvent);
                if (clean({ wide: { keys: { palette: value } } }).problems.length)
                  return report('Include Ctrl, Alt or Meta, or choose a function key.');
                report('');
                set('wide.keys', { [id]: value }, 'Keyboard shortcuts');
              }}
            />
          </label>
          {editing.has(key) && <small>While you type, {key} keeps its usual job.</small>}
          {key === 'Alt+F4' && <small>Windows uses Alt+F4 to close the window.</small>}
          {collision && (
            <span role="alert">
              {key} is also set for {collision}. Choose another shortcut.
            </span>
          )}
          <button onClick={() => set('wide.keys', { [id]: null }, 'Keyboard shortcuts')}>Reset</button>
        </div>
      ))}
    </details>
  );
}

export function Commands({ run }: { run: (id: string) => void }) {
  const { look } = useLook();
  const [open, show] = useState(false);
  const [term, search] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const rows = shortcuts(look);
  function invoke(id: string) {
    if (id === 'palette') {
      search('');
      show(true);
    } else {
      dialog.current?.close();
      const field = document.activeElement;
      if (field instanceof window.HTMLElement && field.closest('.tile-editor')) field.blur();
      run(id);
    }
  }
  useEffect(() => {
    if (open) dialog.current?.showModal();
  }, [open]);
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        e.defaultPrevented ||
        e.repeat ||
        e.isComposing ||
        open ||
        (e.target instanceof window.Element &&
          e.target.closest('.monaco-editor,.xterm,[contenteditable="true"],[data-panel-shortcuts="off"],dialog'))
      )
        return;
      const value = chord(e);
      if (editing.has(value) && e.target instanceof window.Element && e.target.closest('input,textarea')) return;
      const row = rows.find((r) => r.key === value);
      if (!row || !value || value === reserved) return;
      e.preventDefault();
      e.stopPropagation();
      if (!row.collision) invoke(row.id);
    }
    window.addEventListener('keydown', key, true);
    return () => window.removeEventListener('keydown', key, true);
  });
  return open ? (
    <dialog ref={dialog} className="command-search" aria-label="Search and commands" onClose={() => show(false)}>
      <div className="look-row">
        <input
          type="search"
          aria-label="Search commands"
          placeholder="Search commands"
          autoFocus
          value={term}
          onChange={(e) => search(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') dialog.current?.querySelector<HTMLButtonElement>('[data-command]')?.click();
          }}
        />
        <button onClick={() => dialog.current?.close()}>Close</button>
      </div>
      {rows
        .filter((row) => row.id !== 'palette' && row.name.toLowerCase().includes(term.toLowerCase()))
        .map((row) => (
          <button key={row.id} data-command={row.id} onClick={() => invoke(row.id)}>
            {row.name}
            <kbd>{row.key}</kbd>
          </button>
        ))}
    </dialog>
  ) : null;
}
