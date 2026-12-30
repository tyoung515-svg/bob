import { recordText } from './portal-protocol';
import type { PermissionDisplay } from './portal-protocol';
import { DiffBlock, isDiff, visible } from './DiffBlock';

// Callers pass only records fetched from the server, never model-authored cards.
export function permissionDisplay(value: unknown): PermissionDisplay | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const display = (value as { display?: Partial<PermissionDisplay> }).display;
  return display && typeof display.title === 'string' && typeof display.scope === 'string' &&
    Array.isArray(display.lines) && display.lines.every(line => typeof line === 'string')
    ? display as PermissionDisplay : null;
}

export function PermissionSummary({ value, fallback = 'Review the requested action.', collapseAction, fullRecord = false, hideScope = false }: { value: unknown; fallback?: string; collapseAction?: 'Show command' | 'Show change'; fullRecord?: boolean; hideScope?: boolean }) {
  const display = permissionDisplay(value);
  const detail = value && typeof value === 'object' ? (value as { detail?: { command?: string; diff?: string } }).detail : null;
  // The server's own words name the command, but only the file and the number of lines of a change.
  const change = isDiff(detail?.diff) ? detail!.diff! : null;
  const source = collapseAction && !change && (collapseAction === 'Show change' ? detail?.diff : detail?.command);
  const action = <><p>{display?.title ?? fallback}</p>{display?.lines.map((line, i) => <p key={i}>{line}</p>)}
    {change && <DiffBlock diff={visible(change).replace(/^--- .*\n\+\+\+ .*\n/, '')} />}{source && !display && <pre>{source}</pre>}</>;
  return <>
    {collapseAction ? <details><summary>{collapseAction}</summary>{action}</details> : action}
    {display && !hideScope && <p>{display.scope}</p>}
    {fullRecord ? <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{recordText(value)}</pre> : <details><summary>Details</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{recordText(value)}</pre></details>}
  </>;
}
