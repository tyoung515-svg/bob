import { MarkupError, checkSize, sketchSize, type Mark, type Point, type Size } from "./model";

// Build the very same paths for hit testing and painting. A hit test never
// paints into the flattened image. Coordinates here are already native pixels.
function trace(ctx: CanvasRenderingContext2D, mark: Mark, hit?: Point, radius = 0): boolean {
  ctx.lineWidth = mark.stroke;
  ctx.lineJoin = ctx.lineCap = "round";
  ctx.fillStyle = ctx.strokeStyle = mark.color;
  ctx.beginPath();
  switch (mark.type) {
    case "box": case "ellipse": {
      const { x, y, w, h } = mark.rect;
      if (mark.type === "box") ctx.rect(x, y, w, h);
      else ctx.ellipse(x + w / 2, y + h / 2, w / 2, h / 2, 0, 0, Math.PI * 2);
      break;
    }
    case "pin": {
      const [x, y] = mark.points[0];
      ctx.arc(x, y, Math.max(4, mark.stroke * 1.6), 0, Math.PI * 2);
      if (!hit) ctx.fill();
      break;
    }
    case "text": {
      const [x, y] = mark.points[0];
      const fontSize = Math.max(12, mark.stroke * 5);
      ctx.font = `600 ${fontSize}px sans-serif`;
      ctx.textBaseline = "top";
      for (const [index, line] of mark.label.split("\n").entries()) {
        const top = y + index * fontSize * 1.2;
        if (!hit) ctx.fillText(line, x, top);
        else if (hit[0] >= x - radius && hit[0] <= x + ctx.measureText(line).width + radius
          && hit[1] >= top - radius && hit[1] <= top + fontSize + radius) return true;
      }
      return false;
    }
    case "line": case "arrow": case "pen": {
      const [start, end] = mark.points;
      ctx.moveTo(...start);
      for (let i = 1; i < mark.points.length; i++) ctx.lineTo(...mark.points[i]);
      if (mark.type === "arrow") {
        const dx = end[0] - start[0], dy = end[1] - start[1];
        const angle = Math.atan2(dy, dx);
        const length = Math.min(Math.hypot(dx, dy), Math.max(8, 4 * mark.stroke));
        for (const a of [angle - Math.PI / 6, angle + Math.PI / 6]) {
          ctx.moveTo(...end);
          ctx.lineTo(end[0] - length * Math.cos(a), end[1] - length * Math.sin(a));
        }
      }
      break;
    }
  }
  if (hit) {
    ctx.lineWidth += radius * 2;
    return ctx.isPointInStroke(...hit) || (mark.type === "pin" && ctx.isPointInPath(...hit));
  }
  ctx.stroke();
  return false;
}

export function hitTest(ctx: CanvasRenderingContext2D, marks: readonly Mark[], point: Point, radius: number) {
  for (let i = marks.length - 1; i >= 0; i--) {
    if (trace(ctx, marks[i], point, radius)) return i;
  }
  return -1;
}

export function paint(ctx: CanvasRenderingContext2D, bitmap: ImageBitmap | undefined, marks: readonly Mark[]) {
  const { width, height } = ctx.canvas;
  if (bitmap) {
    ctx.clearRect(0, 0, width, height);
    ctx.drawImage(bitmap, 0, 0);
  } else {
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, width, height);
  }
  for (const mark of marks) trace(ctx, mark);
}

export function compositePng(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => canvas.toBlob(blob => {
    if (!blob || blob.type !== "image/png" || !blob.size) reject(new MarkupError("Could not create the PNG."));
    else if (blob.size > 5 * 1024 * 1024) reject(new MarkupError("The PNG exceeds 5 MiB."));
    else resolve(blob);
  }, "image/png"));
}

// WP1a can upload the white PNG first and provide its returned binding.
// The isolated demo also uses this to flatten a local bitmap to frame zero.
export function basePng(bitmap?: ImageBitmap, size: Size = bitmap ?? sketchSize) {
  checkSize(size);
  const canvas = document.createElement("canvas");
  canvas.width = size.width;
  canvas.height = size.height;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new MarkupError("Canvas is unavailable.");
  paint(ctx, bitmap, []);
  return compositePng(canvas);
}
