import { useLayoutEffect, useReducer, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import {
  MarkupError, MarkupModel, clampPoint, colors, drawMark, limits, sketchSize, toDisplay, toPixel,
  type Base, type Crop, type Ink, type Point, type Tool,
} from "./model";
import { compositePng, hitTest, paint } from "./paint";
import "./markup.css";

export type MarkupResult = {
  annotation: string; // Canonical UTF-8 JSON when encoded, no envelope.
  compositePng: Blob;
  crops: readonly Crop[];
};

export type MarkupCanvasProps = {
  // Pass the normalized base binding even for Sketch. Omit the bitmap for white.
  base: Pick<Base, "attachment_id" | "sha256"> & { source_mime?: string; bitmap?: ImageBitmap };
  onDone: (result: MarkupResult) => void;
  onCancel: () => void;
};

const shortcuts = { box: "B", pin: "I", pen: "P", arrow: "A", line: "L", ellipse: "O", text: "T", eraser: "E" };
const tools = Object.keys(shortcuts) as Tool[];
const swatches = ["Red", "Amber", "Green", "Blue", "Black", "White"];
type Gesture = { pointer: number | null; tool: Exclude<Tool, "eraser">; samples: Point[]; ink: Ink };
type Editor = { anchor: Point; id?: number; value: string; crop: boolean };

export function MarkupCanvas(props: MarkupCanvasProps) {
  const { attachment_id, sha256, bitmap } = props.base;
  const { width, height } = bitmap ?? sketchSize;
  return <Session key={[attachment_id, sha256, width, height, !!bitmap].join("/")} {...props} />;
}

function Session({ base, onDone, onCancel }: MarkupCanvasProps) {
  const { bitmap, attachment_id, sha256 } = base;
  const { width, height } = bitmap ?? sketchSize;
  const [model] = useState(() => new MarkupModel({ attachment_id, sha256, width, height }));
  const [, refresh] = useReducer(n => n + 1, 0);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [tool, setTool] = useState<Tool>("box");
  const [ink, setInk] = useState<Ink>({ color: colors[0], stroke: 4 });
  const [cursor, setCursor] = useState<Point>([Math.floor(width / 2), Math.floor(height / 2)]);
  const [keyboard, setKeyboard] = useState(false);
  // Several pointer moves can arrive before React paints the next frame.
  // Keep their samples in order even if rendering is batched.
  const pending = useRef<Gesture>();
  const [gesture, renderGesture] = useState<Gesture>();
  function setGesture(next?: Gesture) {
    pending.current = next;
    renderGesture(next);
  }
  const [editor, setEditor] = useState<Editor>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const entries = model.entries;
  const selected = entries.find(entry => entry.id === editor?.id)?.mark;
  const locked = !!editor || busy || !!gesture;

  useLayoutEffect(() => {
    try {
      const ctx = canvas.current?.getContext("2d");
      if (!ctx) throw new MarkupError("Canvas is unavailable.");
      const marks = entries.map(entry => entry.mark);
      if (gesture) marks.push(drawMark(gesture.tool, gesture.samples, gesture.ink));
      paint(ctx, bitmap, marks);
      setFailed(false);
    } catch {
      setFailed(true);
    }
  }, [bitmap, entries, gesture]);

  function change(action: () => void) {
    setError("");
    try {
      action();
      refresh();
    } catch (e) {
      setError(e instanceof MarkupError ? e.message : "Could not apply this edit.");
    }
  }

  function focusCanvas() { canvas.current?.focus({ preventScroll: true }); }

  function openComment(id: number) {
    const mark = entries.find(entry => entry.id === id)?.mark;
    if (mark?.type !== "box" && mark?.type !== "pin") return;
    const anchor: Point = mark.type === "pin" ? mark.points[0] : [mark.rect.x, mark.rect.y];
    setEditor({ anchor, id, value: mark.comment, crop: model.crops.some(c => c.markId === id) });
  }

  function closeEditor() {
    setEditor(undefined);
    setError("");
    focusCanvas();
  }

  function saveEditor(remove = false) {
    if (!editor) return;
    change(() => {
      if (editor.id === undefined) model.add("text", [editor.anchor], ink, editor.value);
      else model.edit(editor.id, remove ? "" : editor.value, editor.crop);
      closeEditor();
    });
  }

  function begin(point: Point, pointer: number | null) {
    setCursor(point);
    setKeyboard(pointer === null);
    setError("");
    if (tool === "eraser") {
      const target = canvas.current!;
      const radius = 5 * width / target.getBoundingClientRect().width;
      const index = hitTest(target.getContext("2d")!, entries.map(entry => entry.mark), point, radius);
      if (index >= 0) change(() => model.erase(entries[index].id));
      else setError("Touch a mark to erase it.");
    } else if (tool === "text") {
      setEditor({ anchor: point, value: "", crop: false });
    } else if (tool === "pin") {
      change(() => {
        const id = model.add("pin", [point], ink);
        setEditor({ anchor: point, id, value: "", crop: false });
      });
    } else {
      setGesture({ tool, pointer, samples: [point], ink });
    }
  }

  function extend(point: Point, finish: boolean) {
    const current = pending.current;
    if (!current) return;
    const { tool, samples, ink } = current;
    const next = tool === "pen" ? [...samples, point] : [samples[0], point];
    setCursor(point);
    if (next.length > limits.points) {
      setGesture(undefined);
      setError("Use at most 20,000 points. The stroke was not added.");
    } else if (!finish) {
      setGesture({ ...current, samples: next });
    } else {
      setGesture(undefined);
      change(() => {
        const id = model.add(tool, next, ink);
        if (tool === "box") setEditor({ anchor: point, id, value: "", crop: false });
      });
    }
  }

  function pixel(e: PointerEvent<HTMLCanvasElement>) {
    return toPixel([e.clientX, e.clientY], e.currentTarget.getBoundingClientRect(), model.base);
  }

  function onKey(e: KeyboardEvent<HTMLElement>) {
    if (busy || failed) return;
    if (editor) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeEditor(); }
      return;
    }
    if (e.altKey || e.target instanceof HTMLSelectElement) return;
    const key = e.key.toUpperCase();
    if (e.ctrlKey || e.metaKey) {
      if (!gesture && (key === "Z" || key === "Y")) {
        e.preventDefault();
        change(() => key === "Y" || e.shiftKey ? model.redo() : model.undo());
      }
      return;
    }
    if (key === "ESCAPE" && gesture) {
      e.preventDefault();
      setGesture(undefined);
      return;
    }
    const shortcut = tools.find(t => shortcuts[t] === key);
    if (shortcut && !gesture) {
      e.preventDefault();
      setTool(shortcut);
      setKeyboard(true);
      focusCanvas();
      return;
    }
    if (e.target !== canvas.current || (gesture && gesture.pointer !== null)) return;
    const step = e.shiftKey ? 10 : 1;
    const deltas: Record<string, Point> = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    const delta = deltas[e.key];
    if (delta) {
      e.preventDefault();
      const point = clampPoint([cursor[0] + delta[0], cursor[1] + delta[1]], model.base);
      setKeyboard(true);
      if (gesture) extend(point, false);
      else setCursor(point);
    } else if ((key === "ENTER" || key === " ") && !e.repeat) {
      e.preventDefault();
      if (gesture) extend(cursor, true);
      else begin(cursor, null);
    }
  }

  async function done() {
    const target = canvas.current!;
    setBusy(true);
    setError("");
    try {
      const annotation = model.toAnnotation();
      const png = await compositePng(target);
      if (canvas.current === target) onDone({ annotation, compositePng: png, crops: model.crops });
    } catch (e) {
      setError(e instanceof MarkupError ? e.message : "Could not finish the image.");
    } finally {
      setBusy(false);
    }
  }

  function position(point: Point) {
    const [x, y] = toDisplay(point, { left: 0, top: 0, width: 100, height: 100 }, model.base);
    return { left: x + "%", top: y + "%" };
  }

  function popupPosition(anchor: Point) {
    const { left, top } = position(anchor);
    return { left: `clamp(0px, ${left}, 100% - 18rem)`, top: `clamp(0px, ${top}, 100% - 14rem)` };
  }

  return <section className="markup" data-look="markup" data-id="image" aria-label="Image markup" onKeyDown={onKey}>
    <header>
      <strong>{bitmap ? "Markup" : "Sketchpad"}</strong>
      <span>{width} × {height} px</span>
      {base.source_mime === "image/gif" && <strong>GIF — first frame only</strong>}
      <button type="button" disabled={busy} onClick={onCancel}>Cancel</button>
      <button type="button" className="mk-primary" disabled={locked || failed || !entries.length} onClick={done}>
        {busy ? "Saving…" : "Done"}
      </button>
    </header>
    <p>Covering something doesn't remove it: the original is kept and crops can reveal it.</p>
    <fieldset disabled={locked || failed} aria-label="Drawing controls">
      {tools.map(t => <button type="button" key={t} aria-pressed={tool === t} aria-keyshortcuts={shortcuts[t]}
        onClick={() => { setTool(t); focusCanvas(); }}>{t[0].toUpperCase() + t.slice(1)} <kbd>{shortcuts[t]}</kbd></button>)}
      <div className="mk-row">
        {colors.map((color, i) => <button type="button" className="mk-color" key={color} title={swatches[i]}
          style={{ backgroundColor: color }} aria-label={swatches[i]} aria-pressed={ink.color === color}
          onClick={() => setInk({ ...ink, color })} />)}
        <label>Width <select value={ink.stroke} onChange={e => setInk({ ...ink, stroke: Number(e.target.value) })}>
          {[1, 2, 4, 6, 8, 12, 16, 24, 32, 48, 64].map(n => <option key={n} value={n}>{n} px</option>)}
        </select></label>
        <button type="button" disabled={!model.canUndo} onClick={() => change(() => model.undo())}>Undo</button>
        <button type="button" disabled={!model.canRedo} onClick={() => change(() => model.redo())}>Redo</button>
        <button type="button" disabled={!entries.length} onClick={() => change(() => model.clear())}>Clear</button>
      </div>
    </fieldset>
    <div className="mk-stage" style={{ width: `min(100%, ${Math.max(480, width)}px, ${65 * width / height}vh)` }}>
      <canvas ref={canvas} width={width} height={height} tabIndex={editor ? -1 : 0}
        aria-label="Drawing surface. Move with arrow keys, press Enter to start or finish."
        onMouseDown={e => e.preventDefault()}
        onPointerDown={e => {
          if (locked || failed || e.button !== 0) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          focusCanvas();
          begin(pixel(e), e.pointerId);
        }}
        onPointerMove={e => { if (pending.current?.pointer === e.pointerId) extend(pixel(e), false); }}
        onPointerUp={e => { if (pending.current?.pointer === e.pointerId) extend(pixel(e), true); }}
        onLostPointerCapture={e => { if (pending.current?.pointer === e.pointerId) setGesture(); }}
        onPointerCancel={e => { if (pending.current?.pointer === e.pointerId) setGesture(); }} />
      {keyboard && !editor && <span className="mk-cursor" style={position(cursor)} />}
      {editor && <div role="dialog" aria-label={selected ? "Comment" : "Text label"} className="mk-editor"
        style={popupPosition(editor.anchor)}>
        <label>{selected ? "Comment (optional)" : "Text label"}
          <textarea autoFocus rows={3} value={editor.value} onChange={e => setEditor({ ...editor, value: e.target.value })} />
        </label>
        {selected?.type === "box" && <label><input type="checkbox" checked={editor.crop}
          onChange={e => setEditor({ ...editor, crop: e.target.checked })} /> Include original crop</label>}
        {error && <p role="alert">{error}</p>}
        <div className="mk-row">
          <button type="button" className="mk-primary" onClick={() => saveEditor()}>{selected?.comment ? "Edit" : "Add"}</button>
          {selected?.comment && <button type="button" onClick={() => saveEditor(true)}>Delete</button>}
          <button type="button" onClick={closeEditor}>{selected ? "Close" : "Cancel label"}</button>
        </div>
      </div>}
    </div>
    {failed ? <p role="alert">Could not draw the base image.</p> : !editor && error && <p role="alert">{error}</p>}
    <p>{entries.length} marks · {model.crops.length} crops · Move with arrows (Shift for 10 px). Enter starts or finishes. Esc cancels an edit.</p>
    <div className="mk-row">
      {entries.map(({ id, mark }, i) => (mark.type === "box" || mark.type === "pin") &&
        <button type="button" key={id} disabled={locked} className="mk-comment" onClick={() => openComment(id)}>
          #{i + 1} {mark.type} · {mark.comment || "Add comment"}{model.crops.some(c => c.markId === id) && " · crop"}
        </button>)}
    </div>
  </section>;
}
