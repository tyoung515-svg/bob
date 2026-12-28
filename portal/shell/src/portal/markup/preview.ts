import { bounds, type Annotation, type Mark, type Rect, type Size } from "./model";

export type PreviewImage = Size & { name: string; annotation: Annotation | null };

function rectangle({ x, y, w, h }: Rect) {
  return `${x},${y} ${w}×${h}`;
}

function geometry(mark: Mark) {
  switch (mark.type) {
    case "box": case "ellipse": return `${mark.type} at ${rectangle(mark.rect)}`;
    case "pin": return `pin at ${mark.points[0]}`;
    case "text": return `text at ${mark.points[0]} ${JSON.stringify(mark.label)}`;
    case "line": case "arrow": return `${mark.type} from ${mark.points[0]} to ${mark.points[1]}`;
    case "pen": return `pen ${mark.points.length} points at ${rectangle(bounds(mark.points))}`;
  }
}

// Preview only. Core independently renders the user block at send time.
export function markupToText(input: Annotation | PreviewImage): string {
  const lines: string[] = [];
  if ("annotation" in input) {
    lines.push(`[Image ${input.name}, ${input.width}×${input.height}]`);
    if (!input.annotation) return lines[0];
    input = input.annotation;
  }
  input.marks.forEach((mark, index) => {
    const suffix = mark.comment ? `: ${JSON.stringify(mark.comment)}` : "";
    lines.push(`Mark ${index + 1} (${geometry(mark)}, ${mark.color} ${mark.stroke}px)${suffix}`);
  });
  input.crops.forEach((rect, index) => lines.push(`Crop ${index + 1} (base at ${rectangle(rect)})`));
  return lines.join("\n");
}

export function previewMessage(body: string, images: readonly PreviewImage[]) {
  return [body, ...images.map(markupToText)].filter(block => block.length > 0).join("\n\n");
}
