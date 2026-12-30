import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { DiffBlock, visible } from './DiffBlock';
import { chatTime } from './local-time';
import { useLook } from './look/store';
import { fileName, folderOf, pcRecord, undoHere, useChanges, wayBack, type Before, type ChangedFile, type Changes, type FileLines, type ReplyRecord, type Said } from './changes';
import type { Receipt } from './PcAccess';
import { portalMessage } from './portal-protocol';

const WHAT = { changed: 'Changed', new: 'New', deleted: 'Deleted', moved: 'Moved' };
const many = (n: number, one: string, more = one + 's') => `${n} ${n === 1 ? one : more}`;

/** Buttons that come and go. The keyboard stays with them when the pressed one is gone. */
function Acts({ label, children }: { label: string; children: ReactNode }) {
  const box = useRef<HTMLSpanElement>(null), here = useRef(false);
  useEffect(() => { if (here.current && (!document.activeElement || document.activeElement === document.body)) box.current?.querySelector('button')?.focus(); });
  return <span ref={box} className="change-acts" role="group" aria-label={label} onFocus={() => { here.current = true; }} onBlur={() => { here.current = false; }}>{children}</span>;
}
function Told({ said }: { said?: Said }) {
  return said ? <p className={'change-said' + (said.bad ? ' warn' : '')} role={said.bad ? 'alert' : 'status'}>{visible(said.text)}</p> : null;
}

/** Undo and "Bring it back" of a reply or of one of its files, on the server or on this PC. */
function useWay({ store, run, outcomes, undo }: Changes, record: ReplyRecord, file?: ChangedFile) {
  const [here, setHere] = useState<{ busy?: boolean; said?: Said }>({});
  const about = record.id + (file ? '-' + file.n : '');
  useEffect(() => setHere({}), [about]);
  if (record.here) {
    const files = file ? [file] : record.files;
    return { busy: here.busy ? 'undo' : '', said: here.said, back: undefined, undo: !wayBack(files, outcomes).length ? undefined : async () => {
      if (here.busy) return;
      setHere({ busy: true }); setHere({ said: await undoHere(record.files.filter(row => files.some(f => f.steps?.some(step => row.steps?.includes(step)))), outcomes, undo) });
    } };
  }
  const press = (key: string | null, may: boolean) => key && may ? () => void store.press(key + (file ? '-' + file.n : ''), about, run) : undefined;
  return { said: store.said.get(about), busy: store.busy.endsWith(about) ? store.busy.split('-')[0] : '',
    undo: press(record.undo, !file || file.state === 'changed' || file.state === 'stays'), back: press(record.back, !file || file.state === 'undone') };
}
function WayButtons({ way, undo = 'Undo', back = 'Bring it back' }: { way: ReturnType<typeof useWay>; undo?: string; back?: string }) {
  return <>{way.undo && <button type="button" aria-disabled={!!way.busy} onClick={() => void way.undo?.()}>{way.busy === 'undo' ? 'Taking back…' : undo}</button>}
    {way.back && <button type="button" aria-disabled={!!way.busy} onClick={way.back}>{way.busy === 'back' ? 'Bringing back…' : back}</button>}</>;
}
function Numbers({ of: { added, removed } }: { of: { added: number | null; removed: number | null } }) {
  return !added && !removed ? null : <span className="change-numbers"><span className="add">+{added ?? 0}</span> <span className="del">−{removed ?? 0}</span><span className="sr-only"> lines</span></span>;
}

function ChangeLine({ record, changes, steps }: { record: ReplyRecord; changes: Changes; steps?: string[] }) {
  const way = useWay(changes, record);
  return <div className={'change-line' + (record.running ? ' running' : '')}>
    <p><span>{visible(record.line)}</span> {record.state !== 'too_old' && <Numbers of={record} />}</p>
    {record.pressing && <p className="subtle" role="status">{visible(record.why_not)}</p>}
    <Acts label={record.line}>
      {record.state !== 'too_old' && <button type="button" onClick={() => changes.see(steps ? { steps } : { reply: record.id })}>See changes</button>}
      <WayButtons way={way} />
    </Acts>
    <Told said={way.said} />
  </div>;
}
/** Under a reply: what it changed. The steps on this PC have their line beside them. */
export function ReplyChanges({ reply }: { reply: unknown }) {
  const changes = useChanges();
  if (!changes || typeof reply !== 'string') return null;
  return <>{changes.store.replies(reply).filter(row => row.where === 'server' || !row.files.some(file => file.step && changes.outcomes[file.step]))
    .map(row => <ChangeLine key={row.id} record={row} changes={changes} />)}</>;
}
/** Whether the record has this reply, so that nothing else has to name its files. */
export function useTold(reply: unknown) {
  const changes = useChanges();
  return typeof reply === 'string' && !!changes?.store.replies(reply).length;
}
export function PcChanges({ steps, changes }: { steps: [string, Receipt][]; changes: Changes }) {
  const record = pcRecord(steps);
  return record && <ChangeLine record={record} changes={changes} steps={steps.map(([id]) => id)} />;
}

function Lines({ lines, file }: { lines?: FileLines | string; file: ChangedFile }) {
  if (lines === undefined) return <p className="subtle" role="status">Reading the lines…</p>;
  if (typeof lines === 'string') return <p role="alert">{lines}</p>;
  const { before, after, diff, cut, text } = lines;
  return <>
    {(before || after) && <div className="change-pictures">{([['Before', before], ['After', after]] as const).map(([name, side]) => side &&
      <figure key={name}><figcaption>{name}</figcaption><img src={`data:${side.mime};base64,${side.data}`} alt={`${fileName(file.path)}, ${name.toLowerCase()}`} /></figure>)}</div>}
    {diff && <DiffBlock diff={diff} />}
    {cut && <p className="subtle">This is only the beginning. The change is longer.</p>}
    {text && text !== file.text && <p>{visible(text)}</p>}
    {!before && !after && !diff && !text && !file.text && <p className="subtle">{file.what === 'moved' ? 'The file is the same, only its place is new.' : 'There are no lines to show for this file.'}</p>}
  </>;
}
function FileChange({ record, file, changes }: { record: ReplyRecord; file: ChangedFile; changes: Changes }) {
  const { store } = changes, way = useWay(changes, record, file), folder = folderOf(file.path);
  useEffect(() => { if (!record.here && file.state !== 'not_kept') void store.readLines(record.id, file.n); }, [store, store.fresh, record.id, record.here, file.n, file.state]);
  const together = file.steps?.length === 1 ? record.files.filter(row => row.step === file.step).length : 1, alone = record.files.length === 1 && !record.more;
  const lines = record.here ? { diff: file.diff ?? '', cut: !!file.cut, text: '' } : file.state === 'not_kept' ? { diff: '', cut: false, text: '' } : store.lines(record.id, file.n);
  return <section className="change-file" aria-label={fileName(file.path)}>
    <header><h3>{visible(fileName(file.path))}</h3> {folder && <code>{visible(folder)}</code>}
      {!alone && <Acts label={fileName(file.path)}><WayButtons way={way} undo={together > 1 ? `Undo these ${together}` : 'Undo this file'} back="Bring this file back" /></Acts>}</header>
    {!alone && <Told said={way.said} />}
    {file.from && <p>{file.what === 'new' ? 'Copied from' : 'Was'} <code>{visible(file.from)}</code></p>}
    {together > 1 && way.undo && <p className="subtle">{WHAT[file.what]} together with {many(together - 1, 'other file')}. They can only go back together.</p>}
    {file.text && <p>{visible(file.text)}</p>}
    <Lines lines={lines} file={file} />
  </section>;
}

function ReplyView({ record, changes }: { record: ReplyRecord; changes: Changes }) {
  const { store } = changes, [chosen, choose] = useState<number>(), way = useWay(changes, record), list = useRef<HTMLUListElement>(null);
  useEffect(() => { if (!record.here) void store.check(record.id); }, [store, store.fresh, record.id, record.here]);
  useEffect(() => choose(undefined), [record.id]);
  const file = record.files.find(row => row.n === chosen) ?? record.files[0], asked = changes.asked(record.reply);
  function step(e: KeyboardEvent) {
    const by = { ArrowDown: 1, ArrowUp: -1 }[e.key], all = [...list.current?.querySelectorAll('button') ?? []], to = by && all[all.indexOf(e.target as HTMLButtonElement) + by];
    if (by) e.preventDefault();
    if (to) { to.focus(); to.click(); }
  }
  return <>
    <header className="change-head">
      <h2>{visible(record.line)}</h2>
      <p className="subtle"><When at={record.at} /> <Numbers of={record} />{asked && <span className="change-asked">“{visible(asked)}”</span>}</p>
      <Acts label="The whole reply"><WayButtons way={way} undo={record.count > 1 ? 'Undo all' : 'Undo'} back={record.count > 1 ? 'Bring all back' : 'Bring it back'} /></Acts>
      <Told said={way.said} />
      {!way.undo && !way.back && record.why_not && <p>{visible(record.why_not)}</p>}
      {record.notes.map(note => <p key={note} className="subtle">{visible(note)}</p>)}
    </header>
    {record.files.length > 0 && <ul className="change-files" aria-label="Files" ref={list} onKeyDown={step}>{record.files.map(row => <li key={row.n}>
      <button type="button" aria-current={row === file ? 'true' : undefined} className={row.state} title={row.path} onClick={() => choose(row.n)}>
        <span className="what">{WHAT[row.what]}</span> <span className="name">{visible(fileName(row.path))}</span> <small>{visible(folderOf(row.path))}</small> <em>{row.state === 'undone' ? 'taken back' : row.state === 'stays' ? 'stays' : row.by === 'command' ? 'by a command' : ''}</em> <Numbers of={row} /></button></li>)}
    </ul>}
    {record.more > 0 && <p className="subtle change-more">And {many(record.more, 'more file')}. Undo all takes them back too.</p>}
    {file && <FileChange key={record.id + file.n} record={record} file={file} changes={changes} />}
  </>;
}
function When({ at }: { at: number }) {
  const { look } = useLook(), date = new Date(at * 1000);
  if (!at || !Number.isFinite(+date)) return null;
  const day = date.toDateString() === new Date().toDateString() ? '' : date.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' }) + ' ';
  return <time dateTime={date.toISOString()}>{day}{chatTime(date.toISOString(), look.thread.clock)}</time>;
}

/** Back to the time before one reply, over every reply since. */
function GoBack({ record, changes, close }: { record: ReplyRecord; changes: Changes; close: () => void }) {
  const { store, run } = changes, [before, setBefore] = useState<Before | null>(null), [problem, setProblem] = useState(''), box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.focus();
    if (record.before) store.before(record.before).then(setBefore, e => setProblem(portalMessage(e)));
  }, [record.before]);
  const later = store.since(record).filter(row => row.id !== record.id && row.state !== 'undone').length;
  const press = (act: () => Promise<void>) => () => { if (!store.busy) void act().then(close); };
  return <div className="change-go" role="group" aria-label="Go back" tabIndex={-1} ref={box}>
    <p>Bob takes this reply back{later > 0 && ` and the ${later === 1 ? 'one' : later} after it`}, the newest first.</p>
    {before ? before.lines.map(line => <p key={line}>{visible(line)}</p>) : <p>What somebody else changed since stays as it is. You can bring each reply back again.</p>}
    {problem && <p role="alert">{problem}</p>}
    <span className="change-acts">
      {before && <button type="button" className={before.others ? 'caution' : 'primary'} aria-disabled={!!store.busy} onClick={press(() => store.press(record.before!, 'versions', run))}>{store.busy === record.before ? 'Going back…' : 'Go back'}</button>}
      {(!before || before.others) && <button type="button" className="primary" aria-disabled={!!store.busy} onClick={press(() => store.takeBack(record, run))}>{store.busy === 'keep ' + record.id ? 'Going back…' : 'Go back, keep my files'}</button>}
      <button type="button" onClick={close}>Cancel</button>
    </span>
  </div>;
}
function Versions({ changes, see }: { changes: Changes; see: (id: string) => void }) {
  const { store } = changes, [open, setOpen] = useState(''), trigger = useRef<HTMLButtonElement | null>(null);
  const all = store.list?.replies ?? [], files = new Set(all.flatMap(row => row.files.map(file => file.path))).size, more = all.some(row => row.more) || !!store.list?.more;
  const close = () => { setOpen(''); trigger.current?.focus(); };
  if (!all.length) return <p className="subtle">There are no versions in this chat yet. What Bob changes on this PC has its own Undo under the reply.</p>;
  return <>
    <p className="subtle">{many(all.length, 'reply', 'replies')} changed {more && 'at least '}{many(files, 'file')} in this chat. The newest is on top.</p>
    <Told said={store.said.get('versions')} />
    {all.some(row => row.running) && <p className="subtle">You can go back as soon as Bob is done with his reply.</p>}
    <ol className="change-versions">{all.map(row => {
      const may = row.where === 'server' && !row.running && row.undo !== null && !all.some(other => other.running), asked = changes.asked(row.reply);
      return <li key={row.id} className={row.state}>
        <div className="change-what"><div><When at={row.at} /> <strong>{asked ? visible(asked) : visible(row.line)}</strong></div>
          <p><span>{asked && visible(row.line)}</span> {row.state !== 'too_old' && <Numbers of={row} />}</p></div>
        <span className="change-acts" role="group" aria-label={row.line}>
          {row.state !== 'too_old' && <button type="button" onClick={() => see(row.id)}>See changes</button>}
          {may && <button type="button" aria-expanded={open === row.id} onClick={e => { trigger.current = e.currentTarget; setOpen(open === row.id ? '' : row.id); }}>Go back to before this</button>}
        </span>
        {open === row.id && <GoBack record={row} changes={changes} close={close} />}
      </li>; })}</ol>
    {!!store.list?.more && <p className="subtle">Older replies are not listed.</p>}
    {all.some(row => row.where === 'pc') && <p className="subtle">For folders on a PC there is an Undo for each reply, but no going back over several.</p>}
  </>;
}

/** Beside the chat: the files of one reply and their lines, or every reply that changed something. */
export function ChangesPane({ conversation, reply, steps, turn }: { conversation: string; reply?: string; steps?: string[]; /** Asked for once more. */ turn: number }) {
  const changes = useChanges(), wanted = !!(reply || steps), [tab, setTab] = useState<'reply' | 'versions'>(wanted ? 'reply' : 'versions'), [seen, setSeen] = useState(reply);
  useEffect(() => { setSeen(reply); setTab(wanted ? 'reply' : 'versions'); }, [reply, steps, turn]);
  if (!changes || changes.store.conversation !== conversation) return null;
  const { store, outcomes } = changes, found = seen ? store.reply(seen) : undefined;
  const at = (seen ? [...new Set(found?.files.flatMap(file => file.step ?? []))] : steps ?? []).filter(id => outcomes[id]);
  const record = at.length ? pcRecord(at.map(id => [id, outcomes[id]]), found) ?? found : found ?? (wanted ? undefined : store.list?.replies[0]);
  return <div className="changes">
    <div className="seg" role="group" aria-label="What to show">
      <button type="button" aria-pressed={tab === 'reply'} onClick={() => setTab('reply')}>One reply</button>
      <button type="button" aria-pressed={tab === 'versions'} onClick={() => setTab('versions')}>All versions</button></div>
    {store.error && <p className="change-said warn" role="status">{store.error}</p>}
    {tab === 'versions' ? <Versions changes={changes} see={id => { setSeen(id); setTab('reply'); }} />
      : record ? <ReplyView record={record} changes={changes} /> : <p className="subtle">Nothing is kept about this reply.</p>}
  </div>;
}
