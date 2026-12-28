import { useContext, useState } from 'react';
import { catalog, word, type Patch } from './resolve';
import { joinEntries, looks, useLook } from './store';
import { entries, line, madeBy, Navigation, rememberPair } from './entries';
import { LookIcon } from './LookIcon';
import { KeyEditor } from './Shortcuts';

type Face = { id: string; name: string };
type SetField = (path: string, value: unknown, label: string) => void;

export function PageOptions({ faces, set }: { faces: Face[]; set: SetField }) {
  const { look, owner, future, safe, patch, narrowTabs } = useLook();
  const go = useContext(Navigation);
  const [draft, edit] = useState<{ page: boolean; item: Patch; typed?: boolean }>();
  const all = entries(look, true);
  const available = entries(look);
  const page = draft?.page;
  const item = draft?.item;
  const field = page ? 'title' : 'label';
  function update(patch: Patch) {
    if (draft)
      edit({ ...draft, item: { ...item, ...patch }, typed: 'text' in patch || draft.typed });
  }
  const [past, remember] = useState<{key:'pages'|'actions'; before:Patch[]; after:Patch[]}[]>([]);
  function change(page: boolean, id: string, value?: Patch) {
    const key = page ? 'pages' : 'actions';
    const rows = look[key] as Patch[];
    const next = rows.flatMap((row) => (row.id === id ? (value ? [value] : []) : [row]));
    if (value && !rows.some((row) => row.id === id)) next.push(value);
    remember([...past,{key,before:rows,after:next}]);
    set(key, next, page ? 'Pages' : 'Buttons');
    edit(undefined);
  }
  function save() {
    if (!draft || !item) return;
    const prior = all.get((page ? 'page:' : 'action:') + item.id)?.item;
    const next = { ...prior, ...item, [field]: line(item[field]).trim() };
    if (page) next.tiles = prior?.tiles ?? [];
    else if (item.open) {
      delete next.agent;
      delete next.text;
      delete next.send;
    } else {
      delete next.open;
      if (draft.typed) void rememberPair(owner, item.agent, item.text);
    }
    change(draft.page, item.id, next);
    if (page && !prior) go('page:'+item.id);
  }
  const name = page ? 'page' : 'button';
  return (
    <section className="set-card page-options">
      <h3>Pages and buttons</h3>
      <p className="subtle">Find new pages and buttons under More. Choose where else they appear in Layout.</p>
      <div className="page-tools">
        <button
          disabled={safe || future}
          onClick={() => edit({ page: true, item: { id: crypto.randomUUID(), icon: 'book', tiles: [] } })}
        >
          Add page
        </button>
        <button
          disabled={safe || future}
          onClick={() =>
            edit({ page: false, item: { id: crypto.randomUUID(), icon: 'bolt', agent: faces[0]?.id, send: false } })
          }
        >
          Add button
        </button>
        {!!past.length && <button onClick={() => {
          const {key,before,after} = past[past.length-1];
          set(key,joinEntries(after,before,look[key]),key==='pages'?'Pages':'Buttons');
          remember(past.slice(0,-1));
          edit(undefined);
        }}>Undo</button>}
      </div>
      {item && (
        <form
          className="set-card"
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <div className="look-grid">
            <label>
              {page ? 'Page name' : 'Button name'}
              <input
                autoFocus
                required
                value={typeof item[field] === 'string' ? item[field] : ''}
                onChange={(e) => update({ [field]: e.target.value })}
              />
            </label>
            <label>
              Icon
              <select value={line(item.icon)} onChange={(e) => update({ icon: e.target.value })}>
                {catalog.icons.map((id) => (
                  <option key={id} value={id}>
                    {id[0].toUpperCase() + id.slice(1)}
                  </option>
                ))}
              </select>
            </label>
            {!page && (
              <>
                <label>
                  What it does
                  <select
                    value={item.open ? 'open' : 'message'}
                    onChange={(e) =>
                      update({ open: e.target.value === 'open' ? 'home' : '', agent: item.agent || faces[0]?.id })
                    }
                  >
                    <option value="message">Write a message</option>
                    <option value="open">Open a screen</option>
                  </select>
                </label>
                {item.open ? (
                  <label>
                    Open
                    <select value={line(item.open)} onChange={(e) => update({ open: e.target.value })}>
                      {catalog.tabs
                        .filter((t) => t.scope.includes('wide'))
                        .map((t) => (
                          <option key={t.id} value={t.id}>
                            {wordFor(t.id)}
                          </option>
                        ))}
                      {Array.from(available.values())
                        .filter((e) => e.id.startsWith('page:'))
                        .map((e) => (
                          <option key={e.id} value={e.id}>
                            {e.name}
                          </option>
                        ))}
                      {line(item.open).startsWith('conversation:') && <option value={item.open}>This chat</option>}
                    </select>
                  </label>
                ) : (
                  <label>
                    Send to
                    <select required value={line(item.agent)} onChange={(e) => update({ agent: e.target.value })}>
                      <option value="">Choose an agent</option>
                      {faces.map((f) => (
                        <option key={f.id} value={f.id}>
                          {f.name}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </>
            )}
          </div>
          {!page && !item.open && (
            <>
              <label>
                Message text
                <textarea
                  required
                  value={typeof item.text === 'string' ? item.text : ''}
                  onChange={(e) => update({ text: e.target.value })}
                />
              </label>
              <label className="look-check">
                <input
                  type="checkbox"
                  checked={item.send === true}
                  onChange={(e) => update({ send: e.target.checked })}
                />
                Send on press
              </label>
              <small>New messages open as drafts until you send them or type them here on this device.</small>
            </>
          )}
          <div className="page-tools">
            <button
              className="primary"
              disabled={
                !line(item[field]) ||
                (!page && !item.open && (!line(item.text) || !faces.some((f) => f.id === item.agent)))
              }
            >
              Save {name}
            </button>
            <button type="button" onClick={() => edit(undefined)}>
              Cancel
            </button>
          </div>
        </form>
      )}
      {Array.from(all.values()).map(({ id, item, icon, name }) => {
        const page = id.startsWith('page:');
        return (
          <div key={id} className="look-row">
            <div>
              <strong>
                <LookIcon name={icon} /> {name}
              </strong>{' '}
              {madeBy(item, faces)}
            </div>
            <div className="page-tools">
              <label className="look-check">
                <input
                  type="checkbox"
                  checked={item.hidden !== true}
                  aria-label={'Show ' + name}
                  onChange={(e) => change(page, item.id, { ...item, hidden: !e.target.checked })}
                />
                Show
              </label>
              {page && item.hidden !== true && <button onClick={() => go(id)}>Open</button>}
              <button onClick={() => edit({ page, item })}>Edit</button>
              <button onClick={() => change(page, item.id)}>Remove</button>
            </div>
          </div>
        );
      })}
      <KeyEditor set={set} />
    </section>
  );
  function wordFor(id: string) {
    return word(safe ? {} : patch, narrowTabs ? 'narrow' : 'wide', 'tab.' + id, looks.device);
  }
}
