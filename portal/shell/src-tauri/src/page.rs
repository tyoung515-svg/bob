//! The working window: pages that run in a frame with an address of their own (bobpage). Such a page reaches
//! its own files and nothing else: no internet, no other page, none of Bob's commands.
use crate::{pc::Request, site::held};
use base64::Engine;
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::{
    collections::HashMap, fs, path::{Path, PathBuf}, time::{Duration, Instant, SystemTime},
    sync::{atomic::{AtomicBool, AtomicU32, Ordering}, mpsc, Mutex, OnceLock},
};
use tauri::{
    http::{self, Response}, webview::{PageLoadEvent, PageLoadPayload}, AppHandle, Emitter, Manager, UriSchemeContext, UriSchemeResponder,
    Url, Webview, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent, Wry,
};

/// What this app tells Bob it can do.
pub(crate) const CAN: &[&str] = &["window"];
pub(crate) const SCHEME: &str = "bobpage";
const ORIGIN: &str = if cfg!(windows) { "http://bobpage.localhost" } else { "bobpage://localhost" };
const FILE_BYTES: u64 = 20 * 1024 * 1024;
const ALL_BYTES: usize = 30 * 1024 * 1024;
/// The same limits as in the Library.
const KEPT_BYTES: usize = 512 * 1024;
const KEPT_KEYS: usize = 200;
const GONE: &str = "This page is no longer open.";

enum Files { Held(HashMap<String, (String, Vec<u8>)>), Folder(PathBuf), Picture(PathBuf) }
struct Page {
    name: String, start: String, files: Files, store: Map<String, Value>,
    /// The window it has for itself.
    window: Option<String>,
    /// Files on this PC as they were when the page got them, and how often one changed after that.
    shown: HashMap<PathBuf, (Option<SystemTime>, u64)>, changes: u64,
}
static PAGES: Mutex<Vec<(String, Page)>> = Mutex::new(Vec::new());
static APP: OnceLock<AppHandle> = OnceLock::new();
/// Steps that wait for the window's answer.
static WAITING: Mutex<Vec<(String, mpsc::Sender<Value>)>> = Mutex::new(Vec::new());

/// Websites may call nothing. The window of one page may only ask for its page, keep what is typed, open a link and close.
pub(crate) fn may_call(label: &str, command: &str) -> bool {
    label == "main" || label.starts_with("page-") && matches!(command, "page_info" | "page_save" | "page_link" | "page_close")
}
pub(crate) fn ready(app: &AppHandle) { let _ = APP.set(app.clone()); }
/// Bob's own page starts over, also after it hung: nothing it had opened belongs to it any more.
pub(crate) fn loaded(view: &Webview, page: &PageLoadPayload<'_>) {
    if view.label() == "main" && page.event() == PageLoadEvent::Started {
        held(&PAGES).clear();
        crate::site::end_all(view.app_handle());
    }
}
pub(crate) const NO_DIRECT_LINE: &str = "for(const n of['RTCPeerConnection','webkitRTCPeerConnection','RTCDataChannel'])try{delete window[n]}catch{};";
pub(crate) const NO_PRINT: &str = include_str!("no_print.js");
/// A page in a frame of Bob gets no direct line to other computers, which the policy below does not know about.
/// And nothing that Bob shows prints: the dialog of the system holds the whole program until it is answered.
pub(crate) fn plugin() -> tauri::plugin::TauriPlugin<Wry> {
    tauri::plugin::Builder::new("pages").js_init_script_on_all_frames(
        format!("if(self!==top&&(!/^https?:/.test(location.protocol)||location.hostname==='bobpage.localhost')){{{NO_DIRECT_LINE}\n{NO_PRINT}}}"))
        .on_webview_ready(|_view| {
            #[cfg(target_os = "linux")]
            {
                let (app, label) = (_view.app_handle().clone(), _view.label().to_string());
                let _ = _view.with_webview(move |v| { webkit2gtk::WebViewExt::connect_print(&v.inner(), move |_, _| { crate::site::printed(&app, &label); true }); });
            }
        }).build()
}

// ---- the files of a page --------------------------------------------------------------------

fn kind_of(path: &str) -> Option<&'static str> {
    Some(match path.rsplit_once('.')?.1.to_ascii_lowercase().as_str() {
        "html" | "htm" => "text/html; charset=utf-8", "js" | "mjs" => "text/javascript; charset=utf-8", "css" => "text/css; charset=utf-8",
        "json" | "map" | "webmanifest" => "application/json", "txt" | "md" => "text/plain; charset=utf-8", "csv" => "text/csv; charset=utf-8", "xml" => "text/xml", "wasm" => "application/wasm",
        "png" => "image/png", "jpg" | "jpeg" => "image/jpeg", "gif" => "image/gif", "webp" => "image/webp", "svg" => "image/svg+xml", "ico" => "image/x-icon", "bmp" => "image/bmp", "avif" => "image/avif",
        "woff" => "font/woff", "woff2" => "font/woff2", "ttf" => "font/ttf", "otf" => "font/otf",
        "mp3" => "audio/mpeg", "wav" => "audio/wav", "ogg" => "audio/ogg", "m4a" => "audio/mp4", "mp4" => "video/mp4", "webm" => "video/webm",
        _ => return None,
    })
}
fn is_page(path: &str) -> bool { kind_of(path).is_some_and(|k| k.starts_with("text/html")) }
fn is_picture(path: &str) -> bool { kind_of(path).is_some_and(|k| matches!(k, "image/png" | "image/jpeg" | "image/gif" | "image/webp" | "image/svg+xml")) }
/// The parts of an address, decoded. None when one of them could lead out of the folder or to a hidden file.
fn parts(path: &str) -> Option<Vec<String>> {
    path.split('/').map(|part| {
        let (mut out, mut rest) = (Vec::new(), part.bytes());
        while let Some(b) = rest.next() {
            if b != b'%' { out.push(b); continue; }
            let pair = [rest.next()?, rest.next()?];
            out.push(u8::from_str_radix(std::str::from_utf8(&pair).ok()?, 16).ok()?);
        }
        String::from_utf8(out).ok().filter(|p| !p.is_empty() && !p.starts_with('.') && !p.contains(['/', '\\', ':', '\0']))
    }).collect()
}
fn as_it_is(file: &Path) -> (Option<SystemTime>, u64) { fs::metadata(file).map(|m| (m.modified().ok(), m.len())).unwrap_or_default() }
impl Page {
    fn new(name: String, start: String, files: Files, store: Map<String, Value>) -> Self {
        Self { name, start, files, store, window: None, shown: HashMap::new(), changes: 0 }
    }
    fn read(&mut self, path: &str) -> Option<(String, Vec<u8>)> {
        let parts = parts(path)?;
        let file = match &self.files {
            Files::Held(files) => return files.get(&parts.join("/")).cloned(),
            Files::Picture(_) if path == self.start => {
                let name = self.name.replace('&', "&amp;").replace('<', "&lt;").replace('"', "&quot;");
                return Some(("text/html; charset=utf-8".into(), format!("<!doctype html><title>{name}</title><style>html,body{{height:100%;margin:0}}body{{display:grid;place-items:center}}\
                    img{{max-width:100%;max-height:100%}}</style><img alt=\"{name}\" src=\"picture\">").into_bytes()));
            }
            Files::Picture(file) => file.clone(),
            Files::Folder(folder) => {
                // A link inside the folder may not lead out of it, or to a hidden file.
                let file = folder.join(parts.iter().collect::<PathBuf>()).canonicalize().ok()?;
                if file.strip_prefix(folder).ok()?.components().any(|c| c.as_os_str().to_string_lossy().starts_with('.')) { return None; }
                file
            }
        };
        let (kind, before) = (kind_of(&file.to_string_lossy())?, as_it_is(&file));
        if !file.is_file() || before.1 > FILE_BYTES { return None; }
        let bytes = fs::read(&file).ok()?;
        self.shown.insert(file, before);
        Some((kind.into(), bytes))
    }
    /// Counts up when a file that was shown is different now.
    fn stamp(&mut self) -> u64 {
        let changed: Vec<_> = self.shown.iter().map(|(f, was)| (f.clone(), *was, as_it_is(f))).filter(|(_, was, now)| was != now).collect();
        self.changes += !changed.is_empty() as u64;
        for (file, _, now) in changed { self.shown.insert(file, now); }
        self.changes
    }
}
/// Bob's part goes directly after the doctype: before every script of the page, and the page looks the same.
fn with_bridge(html: &str, store: &Map<String, Value>) -> String {
    let text = html.trim_start_matches('\u{feff}').trim_start();
    let at = if text.get(..9).is_some_and(|d| d.eq_ignore_ascii_case("<!doctype")) { text.find('>').map_or(0, |i| i + 1) } else { 0 };
    let given = json!({"store": store}).to_string().replace('<', "\\u003c");
    // Without crossorigin an error in one of the page's own scripts reaches us with no text.
    format!("{}<script>window.__BOB__={given};\n{}</script>{}", &text[..at], include_str!("page_bridge.js"), text[at..].replace("<script ", "<script crossorigin "))
}
fn policy(token: &str) -> String {
    let own = format!("{ORIGIN}/{token}/");
    format!("default-src 'none'; script-src {own} 'unsafe-inline' 'unsafe-eval' blob: data:; style-src {own} 'unsafe-inline'; img-src {own} data: blob:; media-src {own} data: blob:; \
        font-src {own} data:; connect-src {own} data: blob:; worker-src {own} blob:; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
}
fn answer(label: &str, path: &str) -> Response<Vec<u8>> {
    let found = (label == "main" || label.starts_with("page-")).then(|| {
        let (token, path) = path.trim_start_matches('/').split_once('/')?;
        let mut pages = held(&PAGES);
        let page = &mut pages.iter_mut().find(|(t, _)| t == token)?.1;
        let (kind, mut bytes) = page.read(path)?;
        if kind.starts_with("text/html") { bytes = with_bridge(&String::from_utf8_lossy(&bytes), &page.store).into_bytes(); }
        Some((policy(token), kind, bytes))
    }).flatten();
    let reply = Response::builder().header("cache-control", "no-store").header("x-content-type-options", "nosniff");
    match found {
        // The frame has no origin, so its own files count as foreign ones too.
        Some((policy, kind, bytes)) => reply.header("content-type", kind).header("content-security-policy", policy).header("access-control-allow-origin", "*").body(bytes),
        None => reply.status(404).header("content-security-policy", "default-src 'none'").body(Vec::new()),
    }.unwrap_or_default()
}
pub(crate) fn serve(from: UriSchemeContext<'_, Wry>, request: http::Request<Vec<u8>>, reply: UriSchemeResponder) {
    let label = from.webview_label().to_string();
    std::thread::spawn(move || reply.respond(answer(&label, request.uri().path())));
}
fn keep(page: Page) -> (String, String) {
    let token = uuid::Uuid::new_v4().simple().to_string();
    let url = address(&token, &page.start);
    held(&PAGES).push((token.clone(), page));
    (token, url)
}
fn address(token: &str, start: &str) -> String {
    let mut url = Url::parse(&format!("{ORIGIN}/{token}/")).unwrap();
    if let Ok(mut path) = url.path_segments_mut() { path.pop_if_empty().push(start); }
    url.into()
}
fn drop_page(token: &str) -> Option<Page> {
    let mut pages = held(&PAGES);
    pages.iter().position(|(t, _)| t == token).map(|n| pages.remove(n).1)
}
/// A page or picture on this PC. The person was already asked.
fn open_file(path: &Path) -> Option<(String, String)> {
    let file = path.canonicalize().ok().filter(|f| f.is_file() && as_it_is(f).1 <= FILE_BYTES)?;
    let name = file.file_name()?.to_string_lossy().into_owned();
    let page = if is_page(&name) { Page::new(name.clone(), name, Files::Folder(file.parent()?.into()), Map::new()) }
        else { Page::new(name, "index.html".into(), Files::Picture(file), Map::new()) };
    Some(keep(page))
}

// ---- Bob's step -----------------------------------------------------------------------------

/// `args["page"]` is an absolute path, `app:<id>`, `project:<file>` or a web address; the person was already asked.
pub(crate) fn step(r: &Request, args: &Value, cancel: &AtomicBool) -> Value {
    let failed = |code: &str, reason: &str| json!({"status": "failed", "code": code, "reason": reason});
    let not_ready = || failed("window_not_ready", "Bob's window did not answer. Try again in a moment.");
    let Some(app) = APP.get().filter(|app| app.get_webview_window("main").is_some()) else { return not_ready() };
    let (action, page) = (args["action"].as_str().unwrap_or("show"), args["page"].as_str().unwrap_or(""));
    let mut ask = json!({"id": r.id, "conversation_id": r.conversation_id, "action": action, "page": page, "width": args["width"]});
    let mut opened = None;
    if action == "show" && Path::new(page).is_absolute() {
        if !is_page(page) && !is_picture(page) {
            return failed("window_other_kind", "The window shows websites, web pages and pictures. Use pc_open for this file.");
        }
        let Some((token, url)) = open_file(Path::new(page)) else { return json!({"status": "failed", "reason": "This file is not there, or it is too large to show."}) };
        (ask["token"], ask["url"]) = (json!(token), json!(url));
        opened = Some(token);
    }
    let (tx, rx) = mpsc::channel();
    held(&WAITING).push((r.id.clone(), tx));
    if opened.is_some() { watch(app); }
    let _ = app.emit_to("main", "page://ask", ask);
    let until = Instant::now() + Duration::from_secs(20);
    let result = loop {
        if cancel.load(Ordering::SeqCst) { break json!({"status": "stopped", "reason": "Stopped by the owner"}); }
        if let Ok(result) = rx.recv_timeout(Duration::from_millis(100)) { break result; }
        if Instant::now() > until { break not_ready(); }
    };
    held(&WAITING).retain(|(id, _)| *id != r.id);
    if result["status"] != "done" { if let Some(token) = opened { drop_page(&token); } }
    result
}

/// On Linux a page runs in the same process as Bob's own, so one that never stops would hold Bob too, with
/// Stop and every question. While a page is open Bob has to give a sign of life; else he starts over without it.
#[cfg(target_os = "linux")]
fn watch(app: &AppHandle) {
    static ON: Mutex<bool> = Mutex::new(false);
    if std::mem::replace(&mut *held(&ON), true) { return; }
    let app = app.clone();
    std::thread::spawn(move || {
        let (answers, mut missed) = (std::sync::Arc::new(AtomicU32::new(0)), 0);
        loop {
            {
                let mut on = held(&ON);
                if !held(&PAGES).iter().any(|(_, p)| p.window.is_none()) { *on = false; return; }
            }
            let (tx, rx) = mpsc::channel();
            let (own, heard) = (app.clone(), answers.clone());
            let _ = app.run_on_main_thread(move || {
                let Some(bob) = own.get_webview_window("main") else { return };
                let _ = tx.send(());
                let _ = bob.eval_with_callback("1", move |_| { heard.fetch_add(1, Ordering::Relaxed); });
            });
            std::thread::sleep(Duration::from_secs(2));
            // Only a page that keeps Bob busy counts, not a program that is busy itself.
            missed = tired(missed, answers.swap(0, Ordering::Relaxed) > 0 || rx.try_recv().is_err());
            if missed < TIRED { continue; }
            missed = 0;
            let own = app.clone();
            let _ = app.run_on_main_thread(move || {
                use webkit2gtk::WebViewExt;
                if let Some(view) = own.get_webview_window("main").and_then(|w| crate::site::view(&w)) { view.terminate_web_process(); view.reload(); }
            });
        }
    });
}
#[cfg(target_os = "linux")]
const TIRED: u32 = 5;
/// One sign of life now and then does not make good for many that did not come.
#[cfg(target_os = "linux")]
fn tired(missed: u32, alive: bool) -> u32 { if alive { missed.saturating_sub(1) } else { missed + 1 } }
/// On Windows the engine gives such a frame a process of its own.
#[cfg(not(target_os = "linux"))]
fn watch(_: &AppHandle) {}

// ---- commands -------------------------------------------------------------------------------

fn allowed(window: &WebviewWindow, command: &str) -> Result<(), String> {
    may_call(window.label(), command).then_some(()).ok_or_else(|| "only Bob's own window may do this".into())
}
#[derive(Deserialize)]
pub struct File { mime: String, b64: String }

#[tauri::command]
pub async fn page_open(window: WebviewWindow, app: AppHandle, name: String, html: String, files: Option<HashMap<String, File>>, store: Option<Map<String, Value>>) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    let mut all = HashMap::from([("index.html".to_string(), ("text/html; charset=utf-8".to_string(), html.into_bytes()))]);
    for (path, file) in files.unwrap_or_default() {
        let bytes = base64::engine::general_purpose::STANDARD.decode(file.b64).map_err(|_| "A file of this page could not be read.")?;
        if http::HeaderValue::from_str(&file.mime).is_err() { return Err("A file of this page could not be read.".into()); }
        all.insert(path, (file.mime, bytes));
    }
    if all.values().map(|(_, b)| b.len()).sum::<usize>() > ALL_BYTES { return Err("This page is too large.".into()); }
    let (token, url) = keep(Page::new(name, "index.html".into(), Files::Held(all), store.unwrap_or_default()));
    watch(&app);
    Ok(json!({"token": token, "url": url}))
}
/// A number that changes when a file the page uses changed on this PC.
#[tauri::command]
pub async fn page_stamp(window: WebviewWindow, token: String) -> Result<u64, String> {
    crate::runtime::main_window(&window)?;
    held(&PAGES).iter_mut().find(|(t, _)| *t == token).map(|(_, p)| p.stamp()).ok_or_else(|| GONE.into())
}
/// Bob's own window names the page. The window of a page can only close itself.
#[tauri::command]
pub async fn page_close(window: WebviewWindow, app: AppHandle, token: Option<String>) -> Result<(), String> {
    allowed(&window, "page_close")?;
    if window.label() != "main" { crate::site::let_go(&window); return Ok(()); }
    let own = token.and_then(|t| drop_page(&t)).and_then(|p| p.window).and_then(|label| app.get_webview_window(&label));
    if let Some(own) = own { crate::site::let_go(&own); }
    Ok(())
}
#[tauri::command]
pub async fn page_link(window: WebviewWindow, url: String) -> Result<(), String> {
    allowed(&window, "page_link")?;
    crate::portal::open_outside(crate::site::address(&url)?.as_str().as_ref())
}
#[tauri::command]
pub async fn page_answer(window: WebviewWindow, id: String, result: Value) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    if let Some((_, waits)) = held(&WAITING).iter().find(|(i, _)| *i == id) { let _ = waits.send(result); }
    Ok(())
}
/// The page moves into a window of its own: Bob's own file, with the same frame in it.
#[tauri::command]
pub async fn page_window(window: WebviewWindow, app: AppHandle, token: String, name: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    static COUNT: AtomicU32 = AtomicU32::new(1);
    let label = format!("page-{}", COUNT.fetch_add(1, Ordering::Relaxed));
    {
        let mut pages = held(&PAGES);
        let page = &mut pages.iter_mut().find(|(t, _)| *t == token).ok_or(GONE)?.1;
        if let Some(open) = page.window.as_ref().and_then(|label| app.get_webview_window(label)) { let _ = open.set_focus(); return Ok(()); }
        (page.window, page.name) = (Some(label.clone()), name.chars().take(120).collect());
    }
    let builder = WebviewWindowBuilder::new(&app, &label, WebviewUrl::App("index.html".into())).title(&name).inner_size(1000.0, 760.0).disable_drag_drop_handler()
        .on_navigation(|to| cfg!(dev) || matches!(to.scheme(), "tauri" | SCHEME | "about") || matches!(to.host_str(), Some("tauri.localhost" | "bobpage.localhost")));
    #[cfg(windows)]
    let builder = builder.data_directory(crate::windows::webview_folder());
    let own = builder.build().map_err(|_| { if let Some((_, p)) = held(&PAGES).iter_mut().find(|(t, _)| *t == token) { p.window = None; } "The window could not be opened.".to_string() })?;
    own.on_window_event({
        let own = own.clone();
        move |event| match event {
            WindowEvent::CloseRequested { api, .. } => {
                api.prevent_close();
                let _ = own.hide();
                let own = own.clone();
                // Out of sight it hands over what was typed last.
                std::thread::spawn(move || { std::thread::sleep(Duration::from_millis(400)); crate::site::let_go(&own); });
            }
            WindowEvent::Destroyed => { drop_page(&token); let _ = app.emit_to("main", "page://closed", json!({"token": token})); }
            _ => {}
        }
    });
    Ok(())
}
/// For the window of one page: its page.
#[tauri::command]
pub async fn page_info(window: WebviewWindow) -> Result<Value, String> {
    allowed(&window, "page_info")?;
    held(&PAGES).iter().find(|(_, p)| p.window.as_deref() == Some(window.label()))
        .map(|(token, p)| json!({"token": token, "name": p.name, "url": address(token, &p.start)})).ok_or_else(|| GONE.into())
}
/// For the window of one page: what was typed goes to Bob's own window, which keeps it.
#[tauri::command]
pub async fn page_save(window: WebviewWindow, app: AppHandle, set: Map<String, Value>, remove: Vec<String>) -> Result<(), String> {
    allowed(&window, "page_save")?;
    let token = {
        let mut pages = held(&PAGES);
        let (token, page) = pages.iter_mut().find(|(_, p)| p.window.as_deref() == Some(window.label())).ok_or(GONE)?;
        let mut store = page.store.clone();
        for key in &remove { store.remove(key); }
        store.extend(set.clone());
        let size: usize = store.iter().map(|(k, v)| k.len() + v.as_str().map_or(KEPT_BYTES, str::len)).sum();
        if store.len() > KEPT_KEYS || size > KEPT_BYTES { return Err("This app has no room left for more data.".into()); }
        page.store = store;
        token.clone()
    };
    app.emit_to("main", "page://saved", json!({"token": token, "set": set, "remove": remove})).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::MutexGuard;

    /// The open pages are one list for the program, so these tests take turns.
    fn turn() -> MutexGuard<'static, ()> { static TURN: Mutex<()> = Mutex::new(()); let turn = held(&TURN); held(&PAGES).clear(); turn }
    fn folder(name: &str) -> PathBuf {
        let folder = std::env::temp_dir().join(format!("bob-page-{name}-{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(folder.join("site/pics")).unwrap();
        for (path, text) in [("site/a b.html", "<!DOCTYPE html><p>hi"), ("site/look.css", "p{}"), ("site/pics/one.png", "x"), ("site/run.sh", "x"), ("site/.env.txt", "secret"), ("outside.html", "secret")] {
            fs::write(folder.join(path), text).unwrap();
        }
        folder
    }
    fn get(label: &str, url: &str) -> (u16, String, Response<Vec<u8>>) {
        let reply = answer(label, Url::parse(url).unwrap().path());
        (reply.status().as_u16(), String::from_utf8_lossy(reply.body()).into_owned(), reply)
    }
    fn held_page(html: &str, store: Value) -> (String, String) {
        keep(Page::new("App".into(), "index.html".into(), Files::Held(HashMap::from([("index.html".into(), ("text/html".into(), html.as_bytes().to_vec()))])), store.as_object().unwrap().clone()))
    }

    #[test]
    fn only_bobs_window_calls_everything_and_a_page_window_four_things() {
        for command in ["pc_decide", "portal_hello", "site_open", "page_open", "page_window", "page_answer", "ide_read_file", "plugin:event|listen"] {
            assert!(may_call("main", command));
            for label in ["page-1", "site-1", "site-1-2", "", "Main", "main2", "xpage-1"] { assert!(!may_call(label, command), "{label} {command}"); }
        }
        for command in ["page_info", "page_save", "page_link", "page_close"] {
            assert!(may_call("main", command) && may_call("page-7", command) && !may_call("site-1", command));
        }
    }

    #[test]
    fn a_page_gets_its_own_files_and_only_in_bobs_windows() {
        let _turn = turn();
        let (one, url) = held_page("<!doctype html><title>x</title>", json!({}));
        let (_, other) = held_page("other", json!({}));
        assert_eq!(url, format!("{ORIGIN}/{one}/index.html"));
        assert!(one.len() == 32 && one.bytes().all(|b| b.is_ascii_hexdigit()));
        for label in ["main", "page-1"] { assert_eq!(get(label, &url).0, 200); }
        for label in ["site-1", "site-1-1", ""] { let (status, body, _) = get(label, &url); assert_eq!((status, body.as_str()), (404, "")); }
        for gone in ["/", "", &format!("/{one}"), &format!("/{one}/"), &format!("/{one}/none.js"), "/0123/index.html"] { assert_eq!(answer("main", gone).status(), 404, "{gone}"); }
        let headers = get("main", &url).2.headers().clone();
        let policy = headers["content-security-policy"].to_str().unwrap();
        assert!(policy.starts_with("default-src 'none'") && policy.contains(&format!("connect-src {ORIGIN}/{one}/ data: blob:;")) && policy.contains("form-action 'none'"));
        assert!(!policy.contains("https:") && !policy.contains('*') && !policy.contains(other.rsplit('/').nth(1).unwrap()));
        assert_eq!((&headers["cache-control"], &headers["x-content-type-options"]), (&http::HeaderValue::from_static("no-store"), &http::HeaderValue::from_static("nosniff")));
        assert!(drop_page(&one).is_some());
        assert_eq!(get("main", &url).0, 404);
    }

    #[test]
    fn bobs_part_stands_directly_after_the_doctype_and_the_store_cannot_break_out() {
        let html = with_bridge("\u{feff}\n<!DOCTYPE html>\n<script src=\"a.js\"></script>", json!({"k": "</script><script>alert(1)"}).as_object().unwrap());
        assert!(html.starts_with("<!DOCTYPE html><script>window.__BOB__={\"store\":{\"k\":\"\\u003c/script>\\u003cscript>alert(1)\"}};"));
        assert!(html.ends_with("</script>\n<script crossorigin src=\"a.js\"></script>"));
        assert!(with_bridge("<p>no doctype", &Map::new()).starts_with("<script>window.__BOB__="));
        assert_eq!(html.matches("</script>").count(), 2, "the bridge itself must not end the script");
    }

    #[test]
    fn a_page_on_this_pc_reads_web_files_of_its_folder_only() {
        let _turn = turn();
        let folder = folder("own");
        let (token, url) = open_file(&folder.join("site/a b.html")).unwrap();
        assert!(url.ends_with("/a%20b.html") && get("main", &url).1.contains("<p>hi"));
        let ask = |path: &str| answer("main", &format!("/{token}/{path}")).status().as_u16();
        assert_eq!((ask("look.css"), ask("pics/one.png")), (200, 200));
        for path in ["run.sh", ".env.txt", "%2eenv.txt", "../outside.html", "%2e%2e/outside.html", "..%2foutside.html", "..%5coutside.html", "pics/../look.css", "pics//one.png", "pics", "", "%", "%zz", "%00", "C:/x.html"] {
            assert_eq!(ask(path), 404, "{path}");
        }
        #[cfg(unix)]
        for (link, to) in [("out.html", "../outside.html"), ("env.txt", ".env.txt")] {
            std::os::unix::fs::symlink(to, folder.join("site").join(link)).unwrap();
            assert_eq!(ask(link), 404, "{link}");
        }
        fs::File::create(folder.join("site/big.png")).unwrap().set_len(FILE_BYTES + 1).unwrap();
        assert_eq!(ask("big.png"), 404);
        assert!(open_file(&folder.join("site/big.png")).is_none() && open_file(&folder.join("none.html")).is_none() && open_file(&folder.join("site")).is_none());
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn the_stamp_changes_when_a_shown_file_changes() {
        let _turn = turn();
        let folder = folder("stamp");
        let (token, url) = open_file(&folder.join("site/a b.html")).unwrap();
        let stamp = || held(&PAGES).iter_mut().find(|(t, _)| *t == token).unwrap().1.stamp();
        get("main", &url);
        let first = stamp();
        fs::write(folder.join("site/look.css"), "not shown yet, so this does not count").unwrap();
        assert_eq!(stamp(), first);
        answer("main", &format!("/{token}/look.css"));
        assert_eq!(stamp(), first);
        fs::write(folder.join("site/look.css"), "p{color:red}").unwrap();
        assert!(stamp() > first);
        assert_eq!(stamp(), first + 1);
        // A picture is read again too.
        let (_, url) = open_file(&folder.join("site/pics/one.png")).unwrap();
        assert!(get("main", &url).1.contains("alt=\"one.png\" src=\"picture\""));
        let picture = url.replace("index.html", "picture");
        fs::write(folder.join("site/pics/one.png"), "new").unwrap();
        let (status, body, reply) = get("main", &picture);
        assert_eq!((status, body.as_str(), &reply.headers()["content-type"]), (200, "new", &http::HeaderValue::from_static("image/png")));
        fs::remove_dir_all(folder).unwrap();
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn a_page_that_is_nearly_always_busy_is_ended_and_a_slow_one_is_not() {
        // One mark every 2 seconds: did Bob answer?
        let ends = |marks: &[bool]| { let mut missed = 0; marks.iter().cycle().take(300).position(|alive| { missed = tired(missed, *alive); missed >= TIRED }).map(|n| (n + 1) * 2) };
        assert_eq!(ends(&[false]), Some(10));
        assert!(ends(&[false, false, false, false, true]).is_some_and(|s| s <= 20), "8.5 seconds busy, then free for a moment");
        for fine in [&[true][..], &[false, true], &[false, false, true, true], &[false, false, false, false, true, true, true, true]] { assert_eq!(ends(fine), None, "{fine:?}"); }
    }

    #[test]
    fn the_window_shows_pages_and_pictures() {
        for page in ["/a/index.html", "/a/B.HTM"] { assert!(is_page(page) && !is_picture(page)); }
        for picture in ["a.png", "a.JPG", "a.jpeg", "a.gif", "a.webp", "a.svg"] { assert!(is_picture(picture) && !is_page(picture)); }
        for other in ["a.pdf", "a.mp4", "a.exe", "html", "a", "/x.png/a"] { assert!(!is_picture(other) && !is_page(other), "{other}"); }
    }
}
