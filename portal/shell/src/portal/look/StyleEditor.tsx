import { useState, useSyncExternalStore } from 'react';
import { catalog, type Patch } from './resolve';
import { looks, useLook } from './store';
import { Protected } from './Protected';
import { compileStyles } from './styles';

const examples: Record<string,string> = {
  rail:'gap: 8px', tab:'font-weight: bold', list:'padding: 10px', agent:'border-radius: 12px',
  thread:'line-height: 1.6', message:'padding: 12px', composer:'border: 1px solid currentColor',
  inspector:'font-size: 110%', 'side-chat':'padding: 8px', tile:'border-radius: 20px',
  page:'gap: 16px', window:'padding: 4px', markup:'border-width: 2px',
  board:'gap: 12px', 'day-map':'min-height: 80px', dock:'padding: 6px',
};

export function StyleEditor({edit}:{edit:(css:string)=>Patch}) {
  const {look, cssError, trying, safe, future} = useLook();
  const unsaved = useSyncExternalStore(looks.subscribeDraft,looks.getDraft);
  const draft = unsaved ?? look.css;
  const [error,report] = useState<string>();
  function attempt() {
    const {error} = compileStyles(draft);
    report(error);
    if (!error) looks.tryStyles(draft,edit(draft));
  }
  return <details className="set-card style-editor">
    <summary>{catalog.groups.expert} · {catalog.settings.css.label}{unsaved !== undefined && ' · Unsaved styles on this PC'}</summary>
    <p>{catalog.settings.css.help}</p>
    <label>Custom CSS
      <textarea rows={8} spellCheck={false} autoCapitalize="off" value={draft} disabled={trying || safe || future}
        placeholder={'[data-look="message"] { padding: 12px; }'}
        onChange={e=>{looks.setDraft(e.target.value); report(undefined);}}/>
    </label>
    {(error || cssError) && <p role="alert">{error || cssError}</p>}
    <div className="look-row">
      <button type="button" disabled={trying || safe || future} onClick={attempt}>Try</button>
      {unsaved !== undefined && <Protected label="Discard" context={<p>Discard unsaved styles on this PC?</p>}><button type="button" disabled={trying} onClick={()=>{looks.setDraft(); report(undefined);}}>Discard</button></Protected>}
      <p>Choose Keep or Undo during the 15-second preview.</p>
    </div>
    <details><summary>Style examples</summary>
      <p>Use a name to style a group. Add a second selector for one item.</p>
      <pre>{catalog.hooks.map(hook=>'[data-look="'+hook+'"] { '+(examples[hook] ?? 'padding: 12px')+'; }').join('\n')}</pre>
      <code>{'[data-look="tab"][data-id="settings"] { font-weight: bold; }'}</code>
    </details>
  </details>;
}
