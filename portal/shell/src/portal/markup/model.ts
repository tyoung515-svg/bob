export const colors = ["#ef4444", "#f59e0b", "#22c55e", "#3b82f6", "#111827", "#ffffff"] as const;
export const limits = { marks: 200, points: 20_000, prose: 2_000, bytes: 256 * 1024, crops: 20 } as const;
export const sketchSize = { width: 1280, height: 800 };

export type Size = { width: number; height: number };
export type Base = Size & { attachment_id: string; sha256: string };
export type Point = readonly [number, number];
export type Rect = { x: number; y: number; w: number; h: number };
export type Ink = { color: typeof colors[number]; stroke: number };
export type Mark = Ink & { comment: string } & (
  | { type: "box" | "ellipse"; rect: Rect }
  | { type: "pin"; points: readonly [Point] }
  | { type: "text"; points: readonly [Point]; label: string }
  | { type: "line" | "arrow"; points: readonly [Point, Point] }
  | { type: "pen"; points: readonly Point[] }
);
export type Tool = Mark["type"] | "eraser";
export type Annotation = {
  v: 1;
  base_attachment_id: string;
  base_sha256: string;
  marks: readonly Mark[];
  crops: readonly Rect[];
};

export class MarkupError extends Error {}

function check(ok: boolean, message: string): asserts ok {
  if (!ok) throw new MarkupError(message);
}

export function checkSize({ width, height }: Size) {
  check([width, height].every(side => Number.isInteger(side) && side >= 1 && side <= 8192)
    && width * height <= 40_000_000, "Use an image up to 8192 pixels per side and 40 megapixels.");
}

function checkBase(base: Base) {
  checkSize(base);
  check(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(base.attachment_id)
    && /^[0-9a-f]{64}$/.test(base.sha256), "The base image ID or digest is invalid.");
}

export function clampPoint([x, y]: Point, size: Size): Point {
  check(Number.isFinite(x) && Number.isFinite(y), "Use finite pixel coordinates.");
  return [Math.max(0, Math.min(size.width - 1, Math.floor(x))),
    Math.max(0, Math.min(size.height - 1, Math.floor(y)))];
}

type View = Size & { left: number; top: number };

export function toPixel([x, y]: Point, view: View, size: Size): Point {
  return clampPoint([(x - view.left) * size.width / view.width, (y - view.top) * size.height / view.height], size);
}

// Project the center of the pixel, including the last row and column.
export function toDisplay([x, y]: Point, view: View, size: Size): Point {
  return [view.left + (x + 0.5) * view.width / size.width, view.top + (y + 0.5) * view.height / size.height];
}

export function bounds(points: readonly Point[]): Rect {
  let [left, top] = points[0];
  let right = left, bottom = top;
  for (const [x, y] of points) {
    left = Math.min(x, left);
    top = Math.min(y, top);
    right = Math.max(x, right);
    bottom = Math.max(y, bottom);
  }
  return { x: left, y: top, w: right - left + 1, h: bottom - top + 1 };
}

// The draft may still be degenerate during a drag. Only commit validated marks.
export function drawMark(type: Mark["type"], samples: readonly Point[], ink: Ink, label = ""): Mark {
  const style = { color: ink.color, stroke: ink.stroke, comment: "" };
  const start = samples[0], end = samples[samples.length - 1];
  switch (type) {
    case "box": case "ellipse": return { ...style, type, rect: bounds([start, end]) };
    case "pin": return { ...style, type, points: [start] };
    case "text": return { ...style, type, points: [start], label };
    case "line": case "arrow": return { ...style, type, points: [start, end] };
    case "pen": return { ...style, type, points: samples };
  }
}

function checkText(value: string) {
  check(typeof value === "string" && !/[\p{Cc}\p{Cs}\u2028-\u202e\u2066-\u2069]/u.test(value.replace(/[\n\t]/g, "")),
    "Remove unsupported control characters or invalid Unicode.");
  check(value.normalize("NFC") === value, "Use NFC Unicode in comments and labels.");
  check([...value].length <= limits.prose, "Use at most 2,000 characters per comment or label.");
}

function checkRect({ x, y, w, h }: Rect, size: Size) {
  check([x, y, w, h].every(Number.isInteger) && x >= 0 && y >= 0 && w > 0 && h > 0
    && x + w <= size.width && y + h <= size.height, "Keep the entire rectangle inside the image.");
}

function checkMark(mark: Mark, size: Size): number {
  check(colors.includes(mark.color), "Choose one of the six colours.");
  check(Number.isInteger(mark.stroke) && mark.stroke >= 1 && mark.stroke <= 64, "Choose a width from 1 to 64 pixels.");
  checkText(mark.comment);
  if (mark.type === "box" || mark.type === "ellipse") {
    checkRect(mark.rect, size);
    return 2;
  }
  check("points" in mark, "The mark needs points.");
  const points = mark.points;
  for (const point of points) {
    const [x, y] = clampPoint(point, size);
    check(point.length === 2 && x === point[0] && y === point[1], "Keep all points inside the image.");
  }
  if (mark.type === "text") {
    checkText(mark.label);
    check(mark.label.length > 0, "Enter a label.");
  }
  if (mark.type === "pin" || mark.type === "text") {
    check(points.length === 1, "Use a single anchor.");
  } else {
    check((mark.type === "pen" || points.length === 2)
      && points.some(([x, y]) => x !== points[0][0] || y !== points[0][1]), "Draw between two different pixels.");
  }
  return points.length;
}

// All keys are ASCII. Allowed strings need only JSON's quote, backslash,
// LF and tab handling. Numbers have already been checked as small integers.
function canonical(value: unknown): string {
  return JSON.stringify(value, (_, item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return item;
    return Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]]));
  });
}

export type Crop = { markId: number; rect: Rect };
type Entry = { id: number; mark: Mark };
type Drawing = { entries: readonly Entry[]; crops: readonly Crop[] };

function serialize(base: Base, drawing: Drawing) {
  const marks = drawing.entries.map(entry => entry.mark);
  const crops = drawing.crops.map(crop => crop.rect);
  check(marks.length <= limits.marks, "An image can have at most 200 marks.");
  check(crops.length <= limits.crops, "A message can have at most 20 crops.");
  for (const rect of crops) checkRect(rect, base);
  const count = marks.reduce((n, mark) => n + checkMark(mark, base), crops.length * 2);
  check(count <= limits.points, "Use at most 20,000 points, including crop corners.");
  const annotation: Annotation = {
    v: 1, base_attachment_id: base.attachment_id, base_sha256: base.sha256, marks, crops,
  };
  const json = canonical(annotation);
  check(new TextEncoder().encode(json).length <= limits.bytes, "The annotation exceeds 256 KiB. Remove marks or shorten the text.");
  return json;
}

const empty: Drawing = { entries: [], crops: [] };

// Snapshots share unchanged marks. A refused edit never changes either stack.
// Numeric IDs are local to the editor and never enter the annotation.
export class MarkupModel {
  readonly base: Base;
  private drawing = empty;
  private past: Drawing[] = [];
  private future: Drawing[] = [];
  private nextId = 1;

  constructor(base: Base) {
    checkBase(base);
    this.base = { ...base };
  }

  get entries() { return this.drawing.entries; }
  get crops() { return this.drawing.crops; }
  get canUndo() { return this.past.length > 0; }
  get canRedo() { return this.future.length > 0; }

  private commit(next: Drawing) {
    serialize(this.base, next);
    this.past.push(this.drawing);
    this.drawing = next;
    this.future = [];
  }

  add(type: Mark["type"], samples: readonly Point[], ink: Ink, label = "") {
    check(samples.length > 0, "Choose a point on the image.");
    check(samples.length <= limits.points, "Use at most 20,000 points.");
    if (type === "pin" || type === "text") check(samples.length === 1, "Use a single anchor.");
    else if (type !== "pen") check(samples.length === 2, "Choose two endpoints.");
    const mark = drawMark(type, samples.map(point => clampPoint(point, this.base)), ink, label);
    const id = this.nextId;
    this.commit({ entries: [...this.entries, { id, mark }], crops: this.crops });
    this.nextId++;
    return id;
  }

  edit(id: number, comment: string, crop = this.crops.some(c => c.markId === id)) {
    const mark = this.entries.find(entry => entry.id === id)?.mark;
    check(mark?.type === "box" || mark?.type === "pin", "Choose a box or pin to comment.");
    if (comment === mark.comment && crop === this.crops.some(c => c.markId === id)) return;
    const entries = this.entries.map(entry => entry.id === id ? { id, mark: { ...mark, comment } } : entry);
    let crops = this.crops;
    if (!crop) crops = crops.filter(c => c.markId !== id);
    else if (!crops.some(c => c.markId === id)) {
      check(mark.type === "box", "Use a box to select a crop.");
      crops = [...crops, { markId: id, rect: mark.rect }];
    }
    this.commit({ entries, crops });
  }

  erase(id: number) {
    const entries = this.entries.filter(entry => entry.id !== id);
    if (entries.length !== this.entries.length) {
      this.commit({ entries, crops: this.crops.filter(c => c.markId !== id) });
    }
  }

  clear() { if (this.entries.length) this.commit(empty); }

  undo() {
    const previous = this.past.pop();
    if (previous) {
      this.future.push(this.drawing);
      this.drawing = previous;
    }
  }

  redo() {
    const next = this.future.pop();
    if (next) {
      this.past.push(this.drawing);
      this.drawing = next;
    }
  }

  toAnnotation(): string {
    check(this.entries.length > 0, "Draw a mark before finishing.");
    return serialize(this.base, this.drawing);
  }
}
