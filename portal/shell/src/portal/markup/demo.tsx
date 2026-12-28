import '../look/tokens.css';
import { startLook } from '../look/store';
import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { MarkupCanvas, type MarkupCanvasProps, type MarkupResult } from "./MarkupCanvas";
import { basePng } from "./paint";
import { markupToText } from "./preview";
import { MarkupError, sketchSize } from "./model";

startLook();

type DemoBase = MarkupCanvasProps["base"] & { name: string };

async function localBase(file?: File): Promise<DemoBase> {
  if (file && !["image/png", "image/jpeg", "image/webp", "image/gif"].includes(file.type)) {
    throw new MarkupError("Choose a PNG, JPEG, WebP or GIF.");
  }
  const bitmap = file && await createImageBitmap(file);
  try {
    const png = await basePng(bitmap);
    const digest = await crypto.subtle.digest("SHA-256", await png.arrayBuffer());
    return {
      name: file?.name ?? "sketch.png", source_mime: file?.type ?? "image/png", bitmap,
      attachment_id: crypto.randomUUID(),
      sha256: Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, "0")).join(""),
    };
  } catch (e) {
    bitmap?.close();
    throw e;
  }
}

function Demo() {
  const [file, setFile] = useState<File>();
  const [version, setVersion] = useState(0);
  const [base, setBase] = useState<DemoBase>();
  const [error, setError] = useState("");
  const [result, setResult] = useState<MarkupResult>();
  const [url, setUrl] = useState("");
  const [cancelled, setCancelled] = useState(false);

  useEffect(() => {
    let active = true;
    let bitmap: ImageBitmap | undefined;
    setError("");
    setBase(undefined);
    setResult(undefined);
    setCancelled(false);
    localBase(file).then(image => {
      if (active) {
        bitmap = image.bitmap;
        setBase(image);
      } else image.bitmap?.close();
    }).catch(e => {
      if (active) setError(e instanceof MarkupError ? e.message : "Could not open the image.");
    });
    return () => { active = false; bitmap?.close(); };
  }, [file, version]);

  useEffect(() => {
    if (!result) return;
    const link = URL.createObjectURL(result.compositePng);
    setUrl(link);
    return () => URL.revokeObjectURL(link);
  }, [result]);

  return <>
    <nav>
      <strong>Local demo</strong>
      <button onClick={() => { setFile(undefined); setVersion(v => v + 1); }}>New sketch</button>
      <label>Open image <input type="file" accept="image/png,image/jpeg,image/webp,image/gif"
        onChange={e => { if (e.target.files?.[0]) setFile(e.target.files[0]); e.target.value = ""; }} /></label>
    </nav>
    {error && <p role="alert">{error}</p>}
    {cancelled && <p>Cancelled. Start a sketch or open another image.</p>}
    {base && !cancelled && !result && <MarkupCanvas base={base} onDone={setResult} onCancel={() => setCancelled(true)} />}
    {base && result && <>
      <a href={url} download="markup.png">Save composite PNG</a>
      <pre>{markupToText({ name: base.name, width: base.bitmap?.width ?? sketchSize.width,
        height: base.bitmap?.height ?? sketchSize.height, annotation: JSON.parse(result.annotation) })}</pre>
      {url && <img src={url} alt="Flattened composite" />}
      <details><summary>Canonical annotation</summary><pre>{result.annotation}</pre></details>
    </>}
  </>;
}

createRoot(document.getElementById("demo")!).render(<Demo />);
