import { portalMessage } from './portal-protocol';
import { EntryButton, entries } from './look/entries';
import { Fragment, useRef, useEffect, useLayoutEffect, useState } from 'react';
import { looks, useLook } from './look/store';
import { box, word } from './look/resolve';
import type { ComposerProps } from './desktop-props';
import { BuilderModeBar } from './BuilderModeBar';
import { isRateLimited, isTransportFault } from './portal-protocol';
import { pendingReadbackRows } from './transcript-copies';
import { SlashCommandMenu } from './slash-commands';

/**
 * Shown only while the server's stored row for a completed turn is genuinely
 * not in the readback yet (R4-1). One re-read is scheduled so it does not stay
 * on screen after the row lands.
 */
export const PENDING_READBACK_NOTICE =
  'The answer has finished and is shown here while we check that it was saved.';
export const MISSING_READBACK_NOTICE = 'The answer is shown here, but it is still missing from saved history after checking again.';

export function Composer({
  suggestion, sendSuggested, view, collapsed, panel, attentionText, togglePanel, notices, notice, closeNotice, messages, error, unknownOutcome, fault,
  restarting, attachFile, idePath, setAttachFile, menuRows, menuGroups, selectedCommand, pickCommand,
  input, conversation, agentName, commands, setCommandMenu, setInput, composing, conversationVisit,
  typedCommand, enter, sendComposer, face, client, catalog, runScope, link, workspaceBinding,
  offline, effort, modelEntryLabel, libraryStore, canSubmitDraft, renderModelPicker, connectModel, status, pcMode
}: ComposerProps) {
  const {look,mine,narrow,narrowTabs,patch,safe} = useLook();
  const label = (key:string) => word(safe?{}:patch,narrowTabs?'narrow':'wide','composer.'+key,looks.device);
  const area=useRef<HTMLDivElement>(null);
  function closeMenus(target?:EventTarget|null,restore=false) {
    const menus=area.current?.querySelectorAll<HTMLDetailsElement>('.model-menu[open],.composer-more[open]');
    for(const menu of menus ?? []) {
      if(target instanceof window.Node && menu.contains(target))continue;
      menu.open=false;
      if(restore){ menu.querySelector('summary')?.focus();restore=false }
    }
  }
  useEffect(()=>{
    const escape=(e:KeyboardEvent)=>{if(e.key==='Escape')closeMenus(null,true)};
    const outside=(e:PointerEvent)=>closeMenus(e.target);
    document.addEventListener('keydown',escape);
    document.addEventListener('pointerdown',outside);
    return ()=>{document.removeEventListener('keydown',escape);document.removeEventListener('pointerdown',outside)};
  },[]);
  useEffect(()=>closeMenus(),[input,conversationVisit]);
  const field = useRef<HTMLTextAreaElement>(null);
  const [undo, setUndo] = useState('');
  const [ready, setReady] = useState(false);
  const [fits, setFits] = useState(true);
  const send = useRef(sendSuggested);
  send.current = sendSuggested;
  const key = suggestion ? JSON.stringify([runScope,conversation?.id,suggestion.message_id,suggestion.text,suggestion.send]) : '';
  const pending = !!key && undo === key;
  useLayoutEffect(() => {
    setReady(false);
    setUndo('');
    if (!key) return;
    const timer = window.setTimeout(() => setReady(true),700);
    return () => window.clearTimeout(timer);
  }, [key]);
  useLayoutEffect(() => {
    if (!pending || !suggestion) return;
    const timer = window.setTimeout(() => { setUndo(''); send.current(suggestion.text); },3000);
    return () => window.clearTimeout(timer);
  }, [pending,key]);
  function fill(select = false) {
    if (!suggestion) return;
    setUndo('');
    setInput(suggestion.text);
    field.current?.focus();
    requestAnimationFrame(() => field.current?.setSelectionRange(select ? 0 : suggestion.text.length,suggestion.text.length));
  }
  function accept() {
    closeMenus();
    if (!suggestion) { sendComposer(); return; }
    if (!ready || pending) return;
    if (!fits || !suggestion.send) fill();
    else setUndo(key);
  }
  useLayoutEffect(() => {
    const area = field.current;
    if (!area || !suggestion || pending) return;
    // A matching hidden textarea measures wrapping, including long words,
    // without making a suggestion part of the editable value.
    const measure = () => {
      const copy = area.cloneNode() as HTMLTextAreaElement;
      copy.removeAttribute('id');
      const style = getComputedStyle(area);
      copy.style.cssText = 'position:absolute;visibility:hidden;pointer-events:none;min-height:0;height:0;overflow:hidden';
      Object.assign(copy.style,{width:style.width,padding:style.padding,border:style.border,
        font:style.font,lineHeight:style.lineHeight,boxSizing:style.boxSizing,minWidth:'0'});
      copy.value = suggestion.text;
      area.parentElement?.append(copy);
      setFits(copy.scrollHeight <= 2*parseFloat(style.lineHeight)+parseFloat(style.paddingTop)+parseFloat(style.paddingBottom)+1);
      copy.remove();
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(area);
    return () => observer.disconnect();
  },[key,pending]);
  const parts: Record<string, React.ReactNode> = {
    add: view === 'workspace' && idePath && (
          <label className={`attach-chip${attachFile && idePath ? ' on' : ''}`}>
            <input type="checkbox" checked={attachFile} onChange={(event) => setAttachFile(event.target.checked)} />
            {`Include ${idePath.split('/').pop()} (or the selection)`}
          </label>
        ),
    asks: (pcMode || conversation && (face || conversation.face_id) === 'builder') && <>{pcMode}{conversation && (face || conversation.face_id) === 'builder' && <BuilderModeBar key={conversation.id} client={client} catalog={catalog} conversationId={conversation.id} scope={runScope} refreshKey={link} onWorkspace={workspaceBinding} libraryStore={libraryStore} />}</>,
    effort,
    model: <details className="model-menu">
      <summary aria-label={'Choose model, '+modelEntryLabel} title={modelEntryLabel}>{modelEntryLabel}</summary>
      <div>
      {renderModelPicker(true)}
      {!conversation && <small>Open or start a chat to choose a model.</small>}
      {catalog && !catalog.models.some(row => row.available) && <button type="button" onClick={connectModel}>Connect a model</button>}
      </div>
    </details>,
  };
  for (const id of entries(look).keys()) parts[id]=<EntryButton id={id}/>;
  const {shown, behind} = box(look,mine,narrow ? 'narrow' : 'wide');
  const hidden = behind.filter(id => parts[id]);
  const render = (id:string) => <Fragment key={id}>{parts[id]}</Fragment>;
  return (
    <div className="composer-area" data-look="dock" data-id={conversation?.id ?? "new"} ref={area}>
    {view === 'chat' && collapsed.right && !panel && attentionText && <div className="activity-attention" role="status">
      <span>{attentionText}</span>
      <button type="button" aria-controls="activity-panel" onClick={() => togglePanel('right')}>Show</button>
    </div>}
    <div className="composer" data-look="composer" data-id={conversation?.id ?? "new"}>
      {notices}
      {notice && (!offline || !fault?.sent) && (![PENDING_READBACK_NOTICE, MISSING_READBACK_NOTICE].includes(notice) || pendingReadbackRows(messages)) && <div className="row-actions"><p className="notice">{notice}</p><button type="button" onClick={closeNotice}>Close</button></div>}
      {error && !(offline && isTransportFault(error)) && !(unknownOutcome && fault && fault.detail === error.detail) && (
        <div role="alert" className="fault-inline">
          {isRateLimited(error) || error.code === 'turn_scope_changed' ? portalMessage(error) : restarting && !unknownOutcome ? restarting : portalMessage(error)}
          {error.hint && (!restarting || unknownOutcome) && <span className="hint"> {portalMessage(error.hint, '')}</span>}
          {!isRateLimited(error) && error.code!=='turn_scope_changed' && !restarting && <details><summary>Details</summary><code>{error.code}</code></details>}
        </div>
      )}
      <div className="composer-content" data-layout={look.composer.layout[narrow?'narrow':'wide']}>
        <label htmlFor="composer" className="sr-only">
          Message
        </label>
        <div className="composer-box">
          {!!menuRows.length && <SlashCommandMenu groups={menuGroups} selected={selectedCommand?.name} onPick={pickCommand} />}
          <textarea
            ref={field}
            id="composer"
            className={suggestion && !pending ? 'suggestion' : undefined}
            onClick={suggestion && !pending ? () => fill(true) : undefined}
            rows={2}
            value={input}
            disabled={!conversation}
            placeholder={suggestion ? suggestion.text : conversation ? label('placeholder').replaceAll('{agent}',agentName)+'…'+(commands ? ' Type / for commands.' : '') : 'Open or start a chat to write'}
            aria-autocomplete={commands ? 'list' : undefined}
            aria-controls={menuRows.length ? 'slash-commands' : undefined}
            aria-activedescendant={selectedCommand ? `slash-command-${selectedCommand.name}` : undefined}
            onChange={(e) => { setCommandMenu(null); setInput(e.target.value); }}
            onCompositionStart={() => {
              composing.current = true;
            }}
            onCompositionEnd={() => {
              composing.current = false;
            }}
            onKeyDown={(event) => {
              if (event.shiftKey || event.nativeEvent.isComposing || composing.current || event.keyCode === 229) return;
              if (suggestion && !pending) {
                if (event.key === 'Tab') { event.preventDefault(); fill(); return; }
                if (event.key === 'Enter') {
                  event.preventDefault();
                  if (!event.repeat && look.composer.accept.wide === 'enter') accept();
                  return;
                }
              }
              if (menuRows.length) {
                if (event.key === 'Escape') {
                  event.preventDefault();
                  setCommandMenu({ visit: conversationVisit, text: input, selected: null });
                  return;
                }
                if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                  event.preventDefault();
                  const index = selectedCommand ? menuRows.indexOf(selectedCommand) : (event.key === 'ArrowDown' ? -1 : 0);
                  const next = (index + (event.key === 'ArrowDown' ? 1 : -1) + menuRows.length) % menuRows.length;
                  setCommandMenu({ visit: conversationVisit, text: input, selected: menuRows[next].name });
                  return;
                }
                if (event.key === 'Tab' || (event.key === 'Enter' && selectedCommand)) {
                  event.preventDefault();
                  if (!event.repeat) pickCommand(selectedCommand ?? typedCommand ?? menuRows[0]);
                  return;
                }
              }
              if (event.key === 'Enter' && (enter === 'send' || event.ctrlKey || event.metaKey)) {
                event.preventDefault();
                if (!event.repeat) {closeMenus();sendComposer()}
              }
            }}
          />
        </div>
        <div className="composer-actions">
          {shown.map(render)}
          {!!hidden.length && <details className="composer-more"><summary title="More message options" aria-label="More message options">More</summary>
            <div>{hidden.map(render)}</div></details>}
          <p role="status" aria-live="polite" className="status sr-only">{offline || status === 'Ready' ? '' : status}</p>
          <small title={enter==='send'?'Shift+Enter starts a new line':'Enter starts a new line'}>
            {pending ? 'Sending in 3 s' : suggestion ? (suggestion.send && fits && look.composer.accept.wide === 'enter' ? 'Suggested · Enter sends it, Tab edits it' : 'Suggested · Tab edits it') : enter==='send'?'Enter sends':'Ctrl+Enter sends'}
          </small>
          <div className="composer-send">
            {pending ? <button type="button" onClick={() => fill()}>Undo</button> :
              <button type="button" className={suggestion ? 'suggestion-send' : 'primary'}
                disabled={suggestion ? !ready : !canSubmitDraft} onClick={accept}>{label('send')}</button>}
          </div>
        </div>
      </div>
    </div>
    </div>
  );
}
