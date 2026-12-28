// WP1b. The DOM harness exercises the actual component with a recording 2D
// context. jsdom doesn't implement the browser rasterizer or PNG encoder.
const assert = require("node:assert/strict");
const { existsSync, mkdtempSync, writeFileSync, unlinkSync, rmdirSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { resolve } = require("node:path");
const { execFileSync } = require("node:child_process");
const { JSDOM } = require("jsdom");
const { MarkupModel, colors, toDisplay, toPixel } = require("../src/portal/markup/model.ts");
const { markupToText, previewMessage } = require("../src/portal/markup/preview.ts");
const vectors = require("./fixtures/chat-images/v1/render.json");
const schema = require("./fixtures/chat-images/v1/record.schema.json");
const [plain, marked] = vectors;
const base = plain.input;
const ink = { color: colors[0], stroke: 2 };
const model = () => new MarkupModel(base);
const origin = [[0, 0]];
const parse = m => JSON.parse(m.toAnnotation());
const annotations = [];
const pin = (m, samples = origin) => m.add("pin", samples, ink);
const box = m => m.add("box", [[0, 0], [63, 47]], ink);

for (const { input, expected } of vectors) assert.equal(markupToText(input), expected);
assert.equal(markupToText(marked.input.annotation), marked.expected.slice(marked.expected.indexOf("\n") + 1));
for (const body of ["", " \t ", "  hello\n"]) {
  assert.equal(previewMessage(body, vectors.map(v => v.input)),
    (body && body + "\n\n") + plain.expected + "\n\n" + marked.expected);
}
const repeated = { ...marked.input.annotation, crops: [{ x: 2, y: 1, w: 3, h: 1 }, ...marked.input.annotation.crops] };
assert.ok(markupToText(repeated).endsWith("Crop 1 (base at 2,1 3×1)\nCrop 2 (base at 60,44 4×4)"));

{
  const m = model();
  assert.throws(() => m.toAnnotation(), /Draw/);
  const id = m.add("box", [[11, 11], [2, 4]], ink);
  m.edit(id, "Move this", true);
  for (const mark of marked.input.annotation.marks.slice(1)) {
    m.add(mark.type, mark.points ?? [[0, 0], [63, 47]], mark, mark.label);
  }
  const actual = parse(m);
  annotations.push(actual);
  const expected = structuredClone(marked.input.annotation);
  expected.marks[2].comment = ""; // The editor offers comments on box and pin.
  expected.crops = [expected.marks[0].rect];
  assert.deepEqual(actual, expected);
  assert.deepEqual(m.crops, [{ markId: id, rect: actual.crops[0] }]);
  assert.equal(m.toAnnotation(), JSON.stringify(actual, Object.keys({
    ...actual, ...Object.assign({}, ...actual.marks), ...actual.crops[0],
  }).sort()));
  m.edit(id, "ใหม่\n☀\t\"/\\");
  assert.ok(m.toAnnotation().includes('ใหม่\\n☀\\t\\"/\\\\'));
  m.edit(id, "");
  assert.equal(parse(m).marks[0].comment, "");
  m.erase(id);
  assert.equal(m.entries.length, 6);
  assert.equal(m.crops.length, 0);
  m.undo();
  assert.equal(m.crops.length, 1);
  m.redo();
  assert.equal(m.crops.length, 0);
  m.clear();
  assert.equal(m.entries.length, 0);
  m.undo();
  assert.equal(m.entries.length, 6);
  const p = pin(m);
  m.edit(p, "pin");
  assert.equal(parse(m).marks[6].comment, "pin");
  assert.equal(m.canRedo, false);
  assert.throws(() => m.edit(p, "bad", true), /box/);
}

{
  const m = model();
  pin(m, [[-1.1, 48]]);
  m.add("ellipse", [[101, 60], [-2, -4]], ink);
  m.add("line", [[1.99, 4.33], [64, -2]], ink);
  assert.deepEqual(parse(m).marks.map(m => m.points ?? m.rect), [
    [[0, 47]], { x: 0, y: 0, w: 64, h: 48 }, [[1, 4], [63, 0]],
  ]);
  for (const type of ["line", "arrow", "pen"]) {
    assert.throws(() => m.add(type, [[-1, 2], [0, 2]], ink), /different/);
  }
  assert.throws(() => pin(m, [[NaN, 0]]), /finite/);
  assert.throws(() => m.add("text", origin, ink, ""), /label/);
  for (const bad of ["\0", "\ud800", "\r", "\x7f", "\u202e", "\u2068", "\u2028", "e\u0301"]) {
    assert.throws(() => m.edit(1, bad), /Unicode/);
  }
  assert.throws(() => m.add("pin", origin, { ...ink, color: "#000000" }), /colour/);
  for (const stroke of [0, 1.5, 65]) assert.throws(() => m.add("pin", origin, { ...ink, stroke }), /width/);
  for (const stroke of [1, 64]) m.add("pin", origin, { ...ink, stroke });
  for (const width of [0, 8193]) assert.throws(() => new MarkupModel({ ...base, width }), /pixels/);
  assert.throws(() => new MarkupModel({ ...base, width: 8000, height: 5001 }), /megapixels/);
  assert.throws(() => new MarkupModel({ ...base, sha256: "wrong" }), /digest/);
  assert.throws(() => new MarkupModel({ ...base, attachment_id: "wrong" }), /ID/);
  for (const scale of [.125, .734, 1, 3]) {
    const view = { left: 31.5, top: 9, width: base.width * scale, height: base.height * scale };
    for (const p of [[0, 0], [34, 17], [63, 47]]) assert.deepEqual(toPixel(toDisplay(p, view, base), view, base), p);
  }
}

function refuses(m, attempt, reason) {
  const before = m.toAnnotation();
  assert.throws(attempt, reason);
  assert.equal(m.toAnnotation(), before);
}

{
  const m = model();
  for (let i = 0; i < 199; i++) pin(m);
  assert.equal(parse(m).marks.length, 199);
  pin(m);
  assert.equal(parse(m).marks.length, 200);
  refuses(m, () => pin(m), /200 marks/);
  m.undo();
  refuses(m, () => m.edit(1, "z".repeat(2001)), /2,000/);
  assert.ok(m.canRedo);
}

{
  const m = model();
  for (let i = 0; i < 19; i++) m.edit(box(m), "", true);
  assert.equal(parse(m).crops.length, 19);
  m.edit(box(m), "", true);
  assert.equal(parse(m).crops.length, 20);
  const extra = box(m);
  refuses(m, () => m.edit(extra, "", true), /20 crops/);
  annotations.push(parse(m));
}

for (const total of [19999, 20000, 20001]) {
  const m = model();
  m.edit(box(m), "", true); // two corners twice, same rectangle
  const samples = Array(total - 4).fill([4, 5]);
  samples[0] = [5, 5];
  const add = () => m.add("pen", samples, ink);
  if (total > 20000) refuses(m, add, /20,000/);
  else {
    add();
    assert.equal(parse(m).marks[1].points.length, total - 4);
    assert.ok(markupToText(parse(m)).includes("pen " + (total - 4) + " points at 4,5 2×1"));
  }
}

for (const kind of ["comment", "label"]) {
  const m = model(), id = pin(m);
  const add = text => kind === "comment" ? m.edit(id, text) : m.add("text", origin, ink, text);
  for (const n of [1999, 2000]) {
    add("🌻".repeat(n));
    assert.equal(parse(m).marks.at(-1)[kind], "🌻".repeat(n));
  }
  refuses(m, () => add("🌻".repeat(2001)), /2,000/);
  annotations.push(parse(m));
}

{
  const m = model();
  for (let i = 0; i < 32; i++) m.add("text", origin, ink, "🎉".repeat(2000));
  const id = pin(m);
  const gap = 262144 - Buffer.byteLength(m.toAnnotation());
  function fill(n) { m.edit(id, "🍎".repeat(Math.floor(n / 4)) + "a".repeat(n % 4)); }
  for (const delta of [-1, 0]) {
    fill(gap + delta);
    assert.equal(Buffer.byteLength(m.toAnnotation()), 262144 + delta);
  }
  refuses(m, () => fill(gap + 1), /256 KiB/);
  annotations.push(parse(m));
}

// Needs Python with jsonschema installed (PYTHON chooses it). Validate the actual subschema with its local references intact.
function validateSchema() {
  const python = process.env.PYTHON || "python3";
  const dir = mkdtempSync(resolve(tmpdir(), "markup-test-"));
  const path = resolve(dir, "examples.json");
  try {
    writeFileSync(path, JSON.stringify([schema, vectors, annotations]));
    execFileSync(python, ["-B", "-c", `
import json, sys
from jsonschema import Draft202012Validator
with open(sys.argv[1], encoding="utf-8") as f:
    schema, vectors, annotations = json.load(f)
Draft202012Validator.check_schema(schema)
validator = Draft202012Validator(schema)
for vector in vectors:
    validator.validate(vector["input"])
sub = validator.evolve(schema=schema["$defs"]["annotation"])
for annotation in annotations:
    sub.validate(annotation)
assert not sub.is_valid(dict(annotations[0], markId=1))
`, path], { stdio: "inherit" });
  } finally {
    if (existsSync(path)) unlinkSync(path);
    rmdirSync(dir);
  }
}

async function checkUI() {
  const dom = new JSDOM('<div id="root"></div>', { pretendToBeVisual: true, url: "http://localhost" });
  const { window } = dom;
  for (const key of ["window", "document", "HTMLElement", "HTMLSelectElement"]) global[key] = window[key];
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require("react"), { act } = React;
  const { createRoot } = require("react-dom/client");
  const { MarkupCanvas } = require("../src/portal/markup/MarkupCanvas.tsx");
  const { basePng } = require("../src/portal/markup/paint.ts");
  const proto = window.HTMLCanvasElement.prototype;
  const calls = [];
  proto.getContext = function () {
    if (!this.context) {
      this.context = { canvas: this, measureText: s => ({ width: s.length * 10 }),
        isPointInPath: () => false, isPointInStroke: () => false };
      for (const name of ["fillRect", "clearRect", "drawImage", "beginPath", "rect", "ellipse",
        "arc", "stroke", "fill", "moveTo", "lineTo", "fillText"]) {
        this.context[name] = (...args) => calls.push([name, ...args]);
      }
    }
    return this.context;
  };
  proto.setPointerCapture = () => {};
  proto.getBoundingClientRect = () => ({ left: 8, top: 10, width: 32, height: 24 });
  let encoded, fail = false;
  proto.toBlob = function (callback, type) {
    assert.equal(type, "image/png");
    encoded = { width: this.width, height: this.height, calls: calls.slice() };
    callback(fail ? null : new Blob(["test"], { type }));
  };
  const root = createRoot(document.querySelector("#root"));
  let result, cancelled = 0;
  const mount = image => act(() => {
    root.render(React.createElement(MarkupCanvas, {
      base: image, onDone: r => { result = r; }, onCancel: () => { cancelled++; },
    }));
  });
  const find = selector => document.querySelector(selector);
  const button = name => [...document.querySelectorAll("button")].find(b => b.textContent.trim() === name);
  const click = node => act(() => (typeof node === "string" ? button(node) : node).click());
  const key = (key, options = {}) => act(() => {
    find("canvas").dispatchEvent(new window.KeyboardEvent("keydown", { key, bubbles: true, ...options }));
  });
  const dispatchPointer = (event, x, y) => {
    find("canvas").dispatchEvent(new window.PointerEvent("pointer" + event, {
      bubbles: true, button: 0, pointerType: "touch", pointerId: 5, clientX: x, clientY: y,
    }));
  };
  const pointer = (...args) => act(() => { dispatchPointer(...args); });
  const text = value => act(() => {
    const node = find("textarea");
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value").set.call(node, value);
    node.dispatchEvent(new window.Event("input", { bubbles: true }));
  });
  await basePng();
  assert.deepEqual(encoded.calls[0], ["fillRect", 0, 0, 1280, 800]);
  mount({ attachment_id: base.attachment_id, sha256: base.sha256 });
  assert.equal(find("canvas").width, 1280);
  assert.equal(find("canvas").height, 800);
  assert.equal(find(".mk-color").parentNode.querySelectorAll(".mk-color").length, 6);
  assert.ok(document.body.textContent.includes("Covering something doesn't remove it: the original is kept and crops can reveal it."));
  assert.ok(button("Done").disabled);
  key("i"); key("Enter"); click("Close");
  await act(async () => button("Done").click());
  assert.equal(encoded.width, 1280);
  assert.equal(encoded.height, 800);
  assert.deepEqual(JSON.parse(result.annotation).marks[0].points, [[640, 400]]);
  result = undefined;

  const bitmap = { width: 64, height: 48 };
  mount({ ...base, attachment_id: marked.input.attachment_id, bitmap });
  assert.ok(document.body.textContent.includes("GIF — first frame only"));
  assert.ok(button("Done").disabled);
  pointer("down", 9, 12); pointer("move", 11, 14); pointer("up", 13.5, 15.5);
  text("Start"); click(find("input[type=checkbox]")); click("Add");
  click(find(".mk-comment")); text("Edited"); click("Edit");
  assert.match(find(".mk-comment").textContent, /Edited/);
  click(find(".mk-comment")); click("Delete");
  assert.match(find(".mk-comment").textContent, /Add comment/);
  click("Undo");
  assert.match(find(".mk-comment").textContent, /Edited/);

  key("i"); pointer("down", 8, 10); pointer("up", 8, 10);
  text("Hello"); click("Add");
  key("t"); pointer("down", 20, 18); pointer("up", 20, 18);
  text("label"); click("Add");
  key("a"); key("Enter"); key("ArrowRight", { shiftKey: true }); key("Enter");
  key("o"); pointer("down", 22, 14); pointer("up", 70, 40);
  key("l"); pointer("down", 9, 10); pointer("up", 9, 11);
  key("p");
  pointer("down", 10, 11);
  pointer("cancel", 11, 12);
  assert.match(document.body.textContent, /6 marks/);
  pointer("down", 10, 11);
  act(() => {
    dispatchPointer("move", 11, 12);
    dispatchPointer("move", 12, 13);
    dispatchPointer("move", 12, 13);
    dispatchPointer("up", 14, 15);
  });
  assert.match(document.body.textContent, /7 marks/);
  key("e"); pointer("down", 21, 18); pointer("up", 21, 18);
  assert.match(document.body.textContent, /6 marks/);
  key("z", { ctrlKey: true });
  assert.match(document.body.textContent, /7 marks/);
  key("y", { ctrlKey: true });
  assert.match(document.body.textContent, /6 marks/);
  click("Undo");
  click("Clear");
  assert.ok(button("Done").disabled);
  calls.length = 0;
  click("Undo");
  fail = true;
  await act(async () => button("Done").click());
  assert.equal(result, undefined);
  assert.match(find("[role=alert]").textContent, /PNG/);
  fail = false;
  await act(async () => button("Done").click());
  assert.equal(result.compositePng.type, "image/png");
  assert.deepEqual([encoded.width, encoded.height], [64, 48]);
  assert.deepEqual(encoded.calls.slice(0, 2), [["clearRect", 0, 0, 64, 48], ["drawImage", bitmap, 0, 0]]);
  assert.deepEqual(encoded.calls.filter(([name]) => ["rect", "arc", "fillText", "ellipse"].includes(name)).map(c => c[0]),
    ["rect", "arc", "fillText", "ellipse"]);
  const annotation = JSON.parse(result.annotation);
  annotations.push(annotation);
  assert.equal(annotation.base_attachment_id, marked.input.attachment_id);
  assert.deepEqual(annotation.marks.map(m => m.type), ["box", "pin", "text", "arrow", "ellipse", "line", "pen"]);
  assert.equal(annotation.marks[0].comment, "Edited");
  assert.equal(annotation.marks[1].comment, "Hello");
  assert.equal(annotation.marks[2].label, "label");
  assert.deepEqual(annotation.marks[3].points, [[24, 16], [34, 16]]);
  assert.deepEqual(annotation.marks[4].rect, { x: 28, y: 8, w: 36, h: 40 });
  assert.deepEqual(annotation.marks[6].points, [[4, 2], [6, 4], [8, 6], [8, 6], [12, 10]]);
  assert.deepEqual(annotation.crops, [{ x: 2, y: 4, w: 10, h: 8 }]);
  assert.deepEqual(result.crops, [{ markId: 1, rect: annotation.crops[0] }]);
  click("Cancel");
  assert.equal(cancelled, 1);
  act(() => root.unmount());
  window.close();
}

checkUI().then(() => {
  validateSchema();
  console.log("WP1b markup: model, limits, Draft 2020-12, golden previews, canvas input and export contract PASS");
}).catch(error => { console.error(error); process.exitCode = 1; });

