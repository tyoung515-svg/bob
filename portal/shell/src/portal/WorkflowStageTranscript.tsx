import { useMemo, useState, type ReactNode } from 'react';
import type { Message } from './portal-protocol';
import { messageMetadata } from './transcript-copies';

// Keep pagination and reconciliation on the original rows. Group only what is
// drawn, so a page boundary or a tool row never consumes a message.
export function workflowStageRows(rows: Message[]): Message[] {
  const result: Message[] = [];
  for (let i = 0; i < rows.length; i++) {
    const first = rows[i];
    const meta = messageMetadata(first);
    if (first.role !== 'assistant' || meta.kind !== 'workflow_stage' || typeof meta.request_id !== 'string' || !meta.request_id) {
      result.push(first);
      continue;
    }
    const parts = [first.content];
    while (i + 1 < rows.length) {
      const next = rows[i + 1], nextMeta = messageMetadata(next);
      if (next.role !== 'assistant' || nextMeta.kind !== 'workflow_stage' || nextMeta.request_id !== meta.request_id) break;
      parts.push(next.content);
      i++;
    }
    result.push(parts.length === 1 ? first : { ...first, content: parts.join('') });
  }
  return result;
}

const previewLength = 12_000;
function TranscriptDetails({ label, text, filename }: { label: string; text: string; filename: string }) {
  const [open, setOpen] = useState(false);
  function download() {
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <details className="workflow-stage-details" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{label}</summary>
    {open && <><pre>{text.slice(0, previewLength)}</pre>{text.length > previewLength &&
      <p>Showing the first {previewLength.toLocaleString()} characters. <button type="button" className="link" onClick={download}>Download the full text</button></p>}</>}
  </details>;
}

export function WorkflowStageInput({ content }: { content: string }) {
  const marker = /(?:^|\r?\n)Input evidence:\r?\n/.exec(content);
  if (!marker) return <p className="content">{content}</p>;
  const evidence = content.slice(marker.index + marker[0].length);
  return <><p className="content">{content.slice(0, marker.index).trimEnd()}</p>
    <TranscriptDetails label={`Input evidence · ${evidence.length.toLocaleString()} characters`} text={evidence} filename="stage-input-evidence.json" />
  </>;
}

const verdicts: Record<string, string> = { pass: 'Passed', changes: 'Needs changes', blocked: 'Blocked' };
function stageAnswer(content: string) {
  try {
    const value = JSON.parse(content);
    if (typeof value?.verdict === 'string' && Object.prototype.hasOwnProperty.call(verdicts, value.verdict) && typeof value.summary === 'string' &&
      Array.isArray(value.findings) && value.findings.every((finding: unknown) => typeof finding === 'string' ||
        !!finding && typeof finding === 'object' && 'detail' in finding && typeof finding.detail === 'string')) {
      return { verdict: verdicts[value.verdict], summary: value.summary as string,
        findings: (value.findings as (string | { detail: string })[]).map(f => typeof f === 'string' ? f : f.detail),
        question: typeof value.question === 'string' ? value.question : '' };
    }
    if (Array.isArray(value?.units) && value.units.length && value.units.every((u: { title?: unknown; brief?: unknown } | null) =>
      typeof u?.title === 'string' && typeof u.brief === 'string')) return { units: value.units as { title: string; brief: string }[] };
  } catch { /* An incomplete or unstructured answer stays as text. */ }
  return null;
}

export function WorkflowStageAnswer({ content, children }: { content: string; children: ReactNode }) {
  const answer = useMemo(() => stageAnswer(content), [content]);
  if (!answer) return <>{children}</>;
  return <>
    {answer.units ? <ol aria-label="Planned units">{answer.units.map((unit, i) => <li key={i}><details>
      <summary>{unit.title}</summary><p className="content">{unit.brief}</p>
    </details></li>)}</ol> : <>
      <p><strong>{answer.verdict}</strong></p><p className="content">{answer.summary}</p>
      {answer.findings.length > 0 && <ul aria-label="Review findings">{answer.findings.map((finding, i) => <li key={i}>{finding}</li>)}</ul>}
      {answer.question && <p className="content">{answer.question}</p>}
    </>}
    <TranscriptDetails label="Show the raw answer" text={content} filename="stage-answer.json" />
  </>;
}
