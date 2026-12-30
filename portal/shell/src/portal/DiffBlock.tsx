/** Marks that turn the direction of a text around could make it read differently from what is written. */
export const visible = (text: string) => text.replace(/[\u202a-\u202e\u2066-\u2069]/g, mark => '\\u{' + mark.charCodeAt(0).toString(16) + '}');
export const isDiff = (preview?: string | null) => !!preview && /^@@/m.test(preview);
/** A unified diff with added and removed lines marked by colour as well as by +/-. */
export function DiffBlock({ diff }: { diff: string }) {
  // The number of each line: in the file as it is now, for a removed one in the file as it was.
  // Each place says how long it is, so that a removed "-- note" is a line and no heading.
  let was = 0, now = 0, counts = false, old = 0, fresh = 0;
  const rows = diff.replace(/\n$/, '').split('\n').map(text => {
    const start = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(text);
    if (start) { was = Number(start[1]); now = Number(start[3]); old = Number(start[2] ?? 1); fresh = Number(start[4] ?? 1); counts = true; }
    const inside = !start && (old > 0 || fresh > 0);
    const kind = text.startsWith('@@') && !inside ? 'hunk' : !inside && /^(\+\+\+|---)/.test(text) ? 'file' : text.startsWith('+') ? 'add' : text.startsWith('-') ? 'del' : 'ctx';
    const note = text.startsWith('\\');
    if (!counts || kind === 'hunk' || kind === 'file' || note) { counts &&= !!start || note; return { text, kind, n: undefined }; }
    if (kind !== 'add') old--;
    if (kind !== 'del') fresh--;
    if (kind === 'del') return { text, kind, n: was++ };
    if (kind === 'ctx') was++;
    return { text, kind, n: now++ };
  });
  const added = rows.filter(row => row.kind === 'add').length, removed = rows.filter(row => row.kind === 'del').length;
  return <div className="pc-diff-wrap">
    {(added > 0 || removed > 0) && <p className="pc-diff-count">{added} {added === 1 ? 'line' : 'lines'} added · {removed} {removed === 1 ? 'line' : 'lines'} removed</p>}
    <pre className="pc-diff" aria-label="The change">{rows.map((row, i) => <span key={i} className={row.kind} data-n={row.n}>{row.text + '\n'}</span>)}</pre>
  </div>;
}
