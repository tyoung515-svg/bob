//! Websites inside Bob: each in a web view of its own, with its own saved data and none of Bob's commands.
//! It is a normal window of the program; in the pane its web view lies over Bob's page.
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::HashMap, path::{Path, PathBuf}, sync::{mpsc, Arc, Mutex, MutexGuard, Once}, time::{Duration, Instant},
};
use tauri::{
    webview::{DownloadEvent, NewWindowFeatures, NewWindowResponse, PageLoadEvent, PermissionResponse},
    AppHandle, Emitter, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent, Wry,
};

const MOST: usize = 3;
const POPUPS: usize = 3;
const HIDDEN: Duration = Duration::from_secs(600);
const FAILED: &str = "This website could not be opened. Try again in a moment.";
const GONE: &str = "This website is no longer open.";

/// Where the website lies in Bob's page, in the pixels of that page.
#[derive(Clone, Copy, Default, Deserialize)]
pub struct Place { x: f64, y: f64, width: f64, height: f64 }

struct Site { id: String, home: Url, apart: bool, shown: bool, since: Instant, now: Now }
/// What every window of one website shares, also its pop-ups.
#[derive(Clone)]
struct Rules { site: String, name: String, #[cfg_attr(not(windows), allow(dead_code))] own: Option<Url>, folder: PathBuf, #[cfg_attr(windows, allow(dead_code))] filter: usize }
/// The address and title on the screen. No address: nothing was opened yet.
type Now = Arc<Mutex<(Option<Url>, String)>>;

static SITES: Mutex<Vec<Site>> = Mutex::new(Vec::new());
/// One change at a time. Never held by the program's main thread.
static TURN: Mutex<()> = Mutex::new(());
pub(crate) fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> { lock.lock().unwrap_or_else(|e| e.into_inner()) }

// ---- addresses ---------------------------------------------------------------------------

/// A web address a person may open: http or https, not too long, no name or password in it.
pub(crate) fn address(text: &str) -> Result<Url, String> {
    let url = Url::parse(text.trim()).ok().filter(|u| {
        text.len() <= 2000 && matches!(u.scheme(), "http" | "https") && u.host_str().is_some_and(|h| !h.is_empty())
            && u.username().is_empty() && u.password().is_none()
    });
    url.ok_or_else(|| "This is not a web address. Paste the whole link.".into())
}
fn site_name(url: &Url) -> String {
    let host = url.host_str().unwrap_or("");
    host.strip_prefix("www.").unwrap_or(host).into()
}
const HOME_NAMES: &[&str] = &[".local", ".lan", ".home", ".internal", ".home.arpa", ".ts.net"];
/// This PC, the home network, or a name only they know.
fn local(url: &Url) -> bool {
    let host = url.host_str().unwrap_or("").trim_end_matches('.');
    if let Ok(a) = host.parse::<std::net::Ipv4Addr>() {
        let o = a.octets();
        return a.is_loopback() || a.is_private() || a.is_link_local() || o[0] == 0 || o[0] == 100 && (64..128).contains(&o[1]);
    }
    host.starts_with('[') || !host.contains('.') || host.ends_with(".localhost") || HOME_NAMES.iter().any(|end| host.ends_with(end))
}
/// The same website, also under another name of it: docs.example.com and www.example.com.
fn same_site(a: &Url, b: &Url) -> bool {
    fn base(url: &Url) -> String {
        let host = url.host_str().unwrap_or("").trim_end_matches('.');
        if host.starts_with('[') || host.parse::<std::net::Ipv4Addr>().is_ok() { return host.into(); }
        let parts: Vec<_> = host.split('.').collect();
        // example.co.uk needs three parts, example.com two.
        let keep = match parts[..] { [.., second, last] if last.len() == 2 && second.len() <= 3 => 3, _ => 2 };
        parts[parts.len().saturating_sub(keep)..].join(".")
    }
    base(a) == base(b)
}
/// A small window for signing in stays inside Bob. Windows says how large a new window wants to be, Linux never does.
fn sign_in(url: &Url, sized: bool) -> bool {
    let words = format!("{}{}", url.host_str().unwrap_or(""), url.path()).to_ascii_lowercase()
        .replace("sign-in", "signin").replace("authori", "auth").replace("author", "");
    sized || url.as_str() == "about:blank" || ["auth", "login", "signin"].iter().any(|w| words.contains(w))
        || words.split(|c: char| !c.is_ascii_alphanumeric()).any(|w| w == "sso")
}
/// The new windows that websites asked for, in order, and whether a person pressed something for each.
/// The engine on Windows opens them without a press too, so Bob has to look. WebKit does that itself.
#[cfg(any(windows, test))]
struct Clicks(Vec<(String, bool)>);
#[cfg(any(windows, test))]
impl Clicks {
    fn put(&mut self, window: &str, pressed: bool) { self.0.push((window.into(), pressed)); }
    fn take(&mut self, window: &str) -> bool { self.0.iter().position(|(w, _)| w == window).is_none_or(|n| self.0.remove(n).1) }
    fn forget(&mut self, window: &str) { self.0.retain(|(w, _)| w != window); }
}
#[cfg(windows)]
fn clicks<T>(work: impl FnOnce(&mut Clicks) -> T) -> T { static ALL: Mutex<Clicks> = Mutex::new(Clicks(Vec::new())); work(&mut held(&ALL)) }
/// Files that start something when they are opened.
fn runs(name: &str) -> bool {
    name.trim_end_matches(['.', ' ']).rsplit_once('.').is_some_and(|(_, end)| crate::pc_policy::kind_runs(end))
}
/// A free name in the Downloads folder. The website suggests it, so nothing but the name counts.
fn free_place(folder: &Path, suggested: &str) -> PathBuf {
    let name: String = suggested.rsplit(['/', '\\']).next().unwrap_or("").chars().filter(|c| !c.is_control() && !r#":*?"<>|"#.contains(*c)).take(150).collect();
    let name = match name.trim_matches(['.', ' ']) { "" => "download", n => n };
    let (stem, end) = name.rsplit_once('.').map(|(s, e)| (s, format!(".{e}"))).unwrap_or((name, String::new()));
    (1..).map(|n| folder.join(if n == 1 { name.to_string() } else { format!("{stem} ({n}){end}") })).find(|p| !p.exists()).unwrap()
}

#[cfg(target_os = "linux")]
const LARGEST: u64 = 2 * 1024 * 1024 * 1024;
const MORE: u32 = 50;
const FREE: usize = 3;
/// How many files a website may still save. It gets one for each press of the person, a few in ten seconds;
/// before more of them Bob asks.
struct Saves { left: u32, saved: Vec<Instant>, yes: u32, quiet: bool, #[cfg_attr(windows, allow(dead_code))] printed: bool, #[cfg_attr(not(windows), allow(dead_code))] last: Option<Instant> }
impl Saves {
    const NEW: Self = Self { left: 1, saved: Vec::new(), yes: 0, quiet: false, printed: false, last: None };
    fn pressed(&mut self) {
        (self.quiet, self.printed) = (false, false);
        self.saved.retain(|at| at.elapsed() < Duration::from_secs(10));
        if self.saved.len() < FREE { self.left = self.left.max(1); }
    }
    fn take(&mut self) -> bool {
        // On Windows nobody tells us about a press inside a website, so time counts there.
        #[cfg(windows)]
        if self.last.replace(Instant::now()).is_none_or(|last| last.elapsed() > Duration::from_secs(10)) { self.pressed(); }
        if self.left == 0 { return false; }
        self.left -= 1;
        self.saved.push(Instant::now());
        true
    }
    /// The person said yes. For a website with very many files each further yes is worth twice as many.
    fn allow(&mut self) { self.left = MORE << self.yes.min(4); self.yes += 1; }
}
fn saves<T>(site: &str, work: impl FnOnce(&mut Saves) -> T) -> T {
    static ALL: Mutex<Option<HashMap<String, Saves>>> = Mutex::new(None);
    work(held(&ALL).get_or_insert_default().entry(site.into()).or_insert(Saves::NEW))
}
/// A key that presses a button. Typing is no yes to a file, and neither is a key that is held down.
#[cfg(any(target_os = "linux", test))]
struct Keys { down: Option<(u16, u32)> }
#[cfg(any(target_os = "linux", test))]
impl Keys {
    fn pressed(&mut self, code: u16, name: Option<&str>, time: u32) -> bool {
        let again = self.down.replace((code, time)).is_some_and(|(c, t)| c == code && time.wrapping_sub(t) < 1000);
        !again && name.is_some_and(|n| matches!(n, "Return" | "KP_Enter" | "ISO_Enter" | "space" | "KP_Space"))
    }
    fn released(&mut self) { self.down = None; }
}
/// A website wants to print, which Bob does not do. Said once for each press.
#[cfg(target_os = "linux")]
pub(crate) fn printed(app: &AppHandle, label: &str) {
    let Some(site) = held(&SITES).iter().find(|s| label == s.id || label.starts_with(&format!("{}-", s.id))).map(|s| (s.id.clone(), s.now.clone())) else { return };
    if saves(&site.0, |s| std::mem::replace(&mut s.printed, true)) { return; }
    let url = held(&site.1).0.clone().map(String::from).unwrap_or_default();
    ask(app, &site.0, "print", &url, "");
}
/// Where a file of a website goes. None: it is not saved, and Bob's window says why or asks.
fn save_as(app: &AppHandle, site: &str, url: &str, suggested: &Path) -> Option<PathBuf> {
    let folder = app.path().download_dir().ok().or_else(|| suggested.parent().map(Path::to_path_buf)).unwrap_or_default();
    let _ = std::fs::create_dir_all(&folder);
    let path = free_place(&folder, &suggested.file_name().unwrap_or_default().to_string_lossy());
    let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
    let why = if runs(&name) { "refused" } else if saves(site, Saves::take) { return Some(path) } else { "more" };
    // After a no it stays quiet until the person presses something in the website again.
    if why == "refused" || !saves(site, |s| s.quiet) { ask(app, site, why, url, &name); }
    None
}

// ---- no way to this PC or the home network -------------------------------------------------

/// WebKit knows no "|" in a rule, so every range is a rule of its own.
#[cfg(any(target_os = "linux", test))]
const LOCAL: &[&str] = &[
    r"^[a-z]+://+([^/:]*\.)?localhost\.?[:/]", r"^[a-z]+://+127\.", r"^[a-z]+://+10\.", r"^[a-z]+://+0\.", r"^[a-z]+://+192\.168\.",
    r"^[a-z]+://+169\.254\.", r"^[a-z]+://+172\.1[6-9]\.", r"^[a-z]+://+172\.2[0-9]\.", r"^[a-z]+://+172\.3[01]\.", r"^[a-z]+://+100\.6[4-9]\.",
    r"^[a-z]+://+100\.[7-9][0-9]\.", r"^[a-z]+://+100\.1[01][0-9]\.", r"^[a-z]+://+100\.12[0-7]\.", r"^[a-z]+://+\[", r"^[a-z]+://+[^./:]+\.?[:/]",
    // A name and password before the address would hide it from the rules above.
    r"^[a-z]+://+[^/?#]*@", r"^tauri:", r"^bobpage:", r"^ipc:",
];
/// The rules for WebKit. A website that itself lives at such an address reaches its own host and port, nothing else.
#[cfg(any(target_os = "linux", test))]
fn webkit_rules(own: Option<&Url>) -> String {
    let rule = |filter: String, action: &str| json!({"trigger": {"url-filter": filter}, "action": {"type": action}});
    let mut rules: Vec<Value> = LOCAL.iter().map(|r| rule((*r).into(), "block")).collect();
    rules.extend(HOME_NAMES.iter().map(|n| rule(format!(r"^[a-z]+://+[^/:]*{}\.?[:/]", n.replace('.', r"\.")), "block")));
    if let Some(url) = own {
        let port = url.port().map(|p| format!(":{p}")).unwrap_or_default();
        let place: String = format!("{}{port}/", url.host_str().unwrap_or("")).chars().map(|c| if ".[]".contains(c) { format!("\\{c}") } else { c.into() }).collect();
        for scheme in if url.scheme() == "https" { ["https", "wss"] } else { ["http", "ws"] } {
            rules.push(rule(format!("^{scheme}://{place}"), "ignore-previous-rules"));
        }
    }
    json!(rules).to_string()
}
/// The same for the engine on Windows. These words replace the ones that switch its warning page for bad websites off.
#[cfg(any(windows, test))]
fn browser_words(own: Option<&Url>) -> String {
    let mut rules: Vec<String> = ["localhost", "localhost.", "*.localhost", "*.localhost.", "127.*", "0.*", "10.*", "192.168.*", "169.254.*", "[*]:*"].iter().map(|s| s.to_string()).collect();
    rules.extend(HOME_NAMES.iter().map(|n| format!("*{n}")));
    rules.extend((16..32).map(|n| format!("172.{n}.*")).chain((64..128).map(|n| format!("100.{n}.*"))));
    let mut rules: Vec<String> = rules.iter().map(|r| format!("MAP {r} ~NOTFOUND")).collect();
    rules.extend(own.and_then(|u| u.host_str()).map(|h| format!("EXCLUDE {h}")));
    format!("--disable-features=msWebOOUI,msPdfOOUI \"--host-resolver-rules={}\"", rules.join(","))
}

#[cfg(target_os = "linux")]
mod linux {
    use super::*;
    use gtk::{gio, glib::{self, translate::*}, prelude::*};
    use std::{cell::{Cell, RefCell}, ffi::CString, rc::Rc};
    use webkit2gtk::{DownloadExt, NetworkError, PolicyError, SettingsExt, URIRequestExt, URIResponseExt, WebContextExt, WebView, WebViewExt};
    use webkit2gtk_sys as sys;

    /// Run on the program's main thread, where the web views live, and wait for the answer.
    fn on_main<T: Send + 'static>(app: &AppHandle, work: impl FnOnce(&AppHandle) -> T + Send + 'static) -> Result<T, String> {
        let (tx, rx) = mpsc::channel();
        let own = app.clone();
        app.run_on_main_thread(move || { let _ = tx.send(work(&own)); }).map_err(|e| e.to_string())?;
        rx.recv_timeout(Duration::from_secs(10)).map_err(|_| FAILED.into())
    }
    /// Only on the main thread, where the answer comes at once.
    pub fn view(window: &WebviewWindow) -> Option<WebView> {
        let (tx, rx) = mpsc::channel();
        window.with_webview(move |v| { let _ = tx.send(glib::thread_guard::ThreadGuard::new(v.inner())); }).ok()?;
        rx.try_recv().ok().map(|v| v.into_inner())
    }
    /// Make the rules ready for use. The filter stays for as long as Bob runs.
    pub fn filter(app: &AppHandle, own: Option<&Url>) -> Result<usize, String> {
        static MADE: Mutex<Vec<(String, usize)>> = Mutex::new(Vec::new());
        type Answer = mpsc::Sender<usize>;
        unsafe extern "C" fn done(store: *mut glib::gobject_ffi::GObject, result: *mut gio::ffi::GAsyncResult, data: glib::ffi::gpointer) {
            unsafe {
                let answer = Box::from_raw(data as *mut Answer);
                let mut error = std::ptr::null_mut();
                let made = sys::webkit_user_content_filter_store_save_finish(store as *mut _, result, &mut error);
                if !error.is_null() { let e: glib::Error = from_glib_full(error); eprintln!("website rules: {e}"); }
                let _ = answer.send(made as usize);
            }
        }
        let rules = webkit_rules(own);
        if let Some((_, made)) = held(&MADE).iter().find(|(r, _)| *r == rules) { return Ok(*made); }
        let folder = root().join("rules");
        std::fs::create_dir_all(&folder).map_err(|_| FAILED)?;
        let words = |text: &str| CString::new(text).map_err(|_| FAILED);
        let (folder, name, text) = (words(&folder.to_string_lossy())?, words(&crate::pc_sign::digest(rules.as_bytes()))?, rules.clone());
        let (tx, rx) = mpsc::channel();
        on_main(app, move |_| unsafe {
            let store = sys::webkit_user_content_filter_store_new(folder.as_ptr());
            let text = glib::Bytes::from(text.as_bytes());
            sys::webkit_user_content_filter_store_save(store, name.as_ptr(), text.to_glib_none().0, std::ptr::null_mut(), Some(done), Box::into_raw(Box::new(tx)) as *mut _);
        })?;
        let made = rx.recv_timeout(Duration::from_secs(10)).ok().filter(|f| *f != 0).ok_or(FAILED)?;
        held(&MADE).push((rules, made));
        Ok(made)
    }
    /// Before anything is loaded: the rules, no direct line to other computers, and nothing plays by itself.
    pub fn guard(window: &WebviewWindow, rules: &Rules) -> Result<(), String> {
        let (window, filter, site, own) = (window.clone(), rules.filter, rules.site.clone(), rules.own.clone());
        on_main(&window.app_handle().clone(), move |app| {
            let view = view(&window).ok_or(FAILED)?;
            let manager = view.user_content_manager().ok_or(FAILED)?;
            unsafe { sys::webkit_user_content_manager_add_filter(manager.to_glib_none().0, filter as *mut _); }
            let settings = WebViewExt::settings(&view).ok_or(FAILED)?;
            settings.set_media_playback_requires_user_gesture(true);
            settings.set_enable_webrtc(false);
            view.connect_event({
                let (site, keys) = (site.clone(), RefCell::new(Keys { down: None }));
                move |_, event| {
                    use gtk::gdk::EventType::*;
                    let yes = match event.event_type() {
                        ButtonPress | TouchBegin => true,
                        KeyPress => event.keyval().is_some_and(|key| keys.borrow_mut().pressed(event.keycode().unwrap_or(0), gtk::gdk::keys::Key::from(key).name().as_deref(), event.time())),
                        KeyRelease => { keys.borrow_mut().released(); false }
                        _ => false,
                    };
                    if yes { saves(&site, Saves::pressed); }
                    glib::Propagation::Proceed
                }
            });
            if window.label() == site {
                downloads(&view, app, &site);
                let app = app.clone();
                // In place of the engine's own words. What was on the screen before stays there.
                view.connect_load_failed_with_tls_errors({
                    let (app, site) = (app.clone(), site.clone());
                    move |_, url, _, _| { failed(&app, &site, url, "unsafe"); true }
                });
                view.connect_load_failed(move |_, _, url, error| {
                    if error.matches(NetworkError::Cancelled) || error.matches(PolicyError::FrameLoadInterruptedByPolicyChange) { return false; }
                    let near = Url::parse(url).is_ok_and(|to| local(&to) && own.as_ref().is_none_or(|own| own.origin() != to.origin()));
                    failed(&app, &site, url, if near { "near" } else { "unreached" });
                    true
                });
            }
            // window.close() ends only the web view; its window has to follow.
            view.connect_destroy(move |_| { let _ = window.destroy(); });
            Ok(())
        })?
    }
    /// How a file of a website ended. Its pop-ups share its downloads, and so does the same website when it opens again.
    fn downloads(view: &WebView, app: &AppHandle, site: &str) {
        static HEARD: Mutex<Vec<String>> = Mutex::new(Vec::new());
        let Some(context) = view.context() else { return };
        if held(&HEARD).iter().any(|s| s == site) { return; }
        held(&HEARD).push(site.into());
        let (app, site) = (app.clone(), site.to_string());
        context.connect_download_started(move |_, file| {
            let (app, site, url) = (app.clone(), site.clone(), file.request().and_then(|r| r.uri()).unwrap_or_default());
            let tell = move |kind: &str, file: &webkit2gtk::Download| {
                let path = PathBuf::from(file.destination().unwrap_or_default().as_str());
                ask(&app, &site, kind, &url, &path.file_name().unwrap_or_default().to_string_lossy());
            };
            let ended = Rc::new(Cell::new(false));
            // Not every website says before how large a file is.
            file.connect_received_data({ let (ended, tell) = (ended.clone(), tell.clone()); move |file, _| {
                let size = file.response().map_or(0, |r| r.content_length()).max(file.received_data_length());
                if size > LARGEST && !ended.replace(true) { tell("large", file); file.cancel(); }
            } });
            file.connect_failed({ let ended = ended.clone(); move |_, _| ended.set(true) });
            file.connect_finished(move |file| if !ended.get() { tell("saved", file) });
        });
    }
    /// Lay the web view over Bob's page, or without a place put it back into its own window.
    pub fn settle(app: &AppHandle, id: &str, place: Option<Place>) -> Result<(), String> {
        let id = id.to_string();
        on_main(app, move |app| {
            let own = app.get_webview_window(&id)?;
            let site = view(&own)?;
            let target: gtk::Container = match place {
                Some(_) => over(&view(&app.get_webview_window("main")?)?)?.upcast(),
                None => own.default_vbox().ok()?.upcast(),
            };
            let from: gtk::Container = site.parent()?.downcast().ok()?;
            if from != target {
                from.remove(&site);
                match target.downcast::<gtk::Overlay>() {
                    Ok(o) => o.add_overlay(&site),
                    Err(c) => { site.set_vexpand(true); c.add(&site) }
                }
            }
            // The whole screen belongs to Bob while a website lies inside him.
            WebViewExt::settings(&site)?.set_enable_fullscreen(place.is_none());
            let at = |v: f64| v.clamp(0.0, 20000.0).round() as i32;
            let [x, y, w, h] = place.map(|p| [at(p.x), at(p.y), at(p.x + p.width) - at(p.x), at(p.y + p.height) - at(p.y)]).unwrap_or([0, 0, -1, -1]);
            site.set_margin_start(x); site.set_margin_top(y); site.set_size_request(w, h);
            let _ = if place.is_some() { own.hide() } else { own.show() };
            site.show();
            Some(())
        })?.ok_or_else(|| FAILED.into())
    }
    /// Exactly the place asked for. The margins count as part of it.
    pub fn corner(x: i32, y: i32, (w, h): (i32, i32)) -> gtk::gdk::Rectangle { gtk::gdk::Rectangle::new(0, 0, x + w.max(1), y + h.max(1)) }
    /// Bob's own page, once laid into something that can hold a website above it.
    fn over(bob: &WebView) -> Option<gtk::Overlay> {
        let parent = match bob.parent()?.downcast::<gtk::Overlay>() { Ok(o) => return Some(o), Err(p) => p.downcast::<gtk::Box>().ok()? };
        let (typing, overlay) = (bob.has_focus(), gtk::Overlay::new());
        parent.remove(bob);
        overlay.add(bob);
        // A web view that was larger once asks for that size again, and would lie over the chat.
        overlay.connect_get_child_position(|_, site| Some(corner(site.margin_start(), site.margin_top(), site.size_request())));
        parent.pack_start(&overlay, true, true, 0);
        overlay.show_all();
        if typing { bob.grab_focus(); }
        Some(overlay)
    }
    pub fn hide(app: &AppHandle, id: &str) -> Result<(), String> {
        let id = id.to_string();
        on_main(app, move |app| {
            let Some(site) = app.get_webview_window(&id).and_then(|w| view(&w)) else { return };
            let typing = site.has_focus();
            site.hide();
            if let (true, Some(bob)) = (typing, app.get_webview_window("main").and_then(|w| view(&w))) { bob.grab_focus(); }
        })
    }
    pub fn step(window: &WebviewWindow, back: bool) -> Result<(), String> {
        let window = window.clone();
        on_main(&window.app_handle().clone(), move |_| if let Some(v) = view(&window) { if back { v.go_back() } else { v.go_forward() } })
    }
}
#[cfg(target_os = "linux")]
use linux::{filter, guard, hide, settle, step};
#[cfg(target_os = "linux")]
pub(crate) use linux::view;

#[cfg(windows)]
mod win {
    use super::*;
    use webview2_com::{take_pwstr, Microsoft::Web::WebView2::Win32::*, NewWindowRequestedEventHandler, WebResourceRequestedEventHandler};
    use windows::core::{w, Interface, BOOL, PWSTR};
    use windows_sys::Win32::UI::WindowsAndMessaging::{SetWindowPos, HWND_TOP, SWP_HIDEWINDOW, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW};

    /// The browser words do it here.
    pub fn filter(_: &AppHandle, _: Option<&Url>) -> Result<usize, String> { Ok(0) }
    /// The browser words do not see names without a dot, and Bob's own addresses are answered before them.
    pub fn guard(window: &WebviewWindow, rules: &Rules) -> Result<(), String> {
        let (own, label) = (rules.own.clone(), window.label().to_string());
        clicks(|c| c.forget(&label));
        let (tx, rx) = mpsc::channel();
        window.with_webview(move |view| {
            let made = (|| unsafe {
                let (core, answers) = (view.controller().CoreWebView2()?, view.environment());
                core.cast::<ICoreWebView2_22>()?.AddWebResourceRequestedFilterWithRequestSourceKinds(
                    w!("*"), COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL, COREWEBVIEW2_WEB_RESOURCE_REQUEST_SOURCE_KINDS_ALL)?;
                let mut token = 0;
                core.add_WebResourceRequested(&WebResourceRequestedEventHandler::create(Box::new(move |_, asked| {
                    let Some(asked) = asked else { return Ok(()) };
                    let mut text = PWSTR::null();
                    asked.Request()?.Uri(&mut text)?;
                    let refused = Url::parse(&take_pwstr(text)).is_ok_and(|to| {
                        let mine = own.as_ref().is_some_and(|o| o.host_str() == to.host_str() && o.port_or_known_default() == to.port_or_known_default());
                        to.has_host() && local(&to) && !mine
                    });
                    if refused { asked.SetResponse(&answers.CreateWebResourceResponse(None, 403, w!("Blocked"), w!(""))?)?; }
                    Ok(())
                })), &mut token)?;
                // on_new_window runs only after this, and is not told about the press.
                core.add_NewWindowRequested(&NewWindowRequestedEventHandler::create(Box::new(move |_, asked| {
                    let mut pressed = BOOL::default();
                    if let Some(asked) = asked { asked.IsUserInitiated(&mut pressed)?; }
                    clicks(|c| c.put(&label, pressed.as_bool()));
                    Ok(())
                })), &mut token)
            })();
            let _ = tx.send(made.map_err(|e: windows::core::Error| e.to_string()));
        }).map_err(|e| e.to_string())?;
        rx.recv_timeout(Duration::from_secs(10)).map_err(|_| FAILED.to_string())?
    }
    fn lay(app: &AppHandle, id: &str, at: [i32; 4], how: u32) -> Result<(), String> {
        let hwnd = app.get_webview_window(id).ok_or(GONE)?.hwnd().map_err(|e| e.to_string())?;
        // The top of the windows inside Bob's own, so it lies over his page.
        if unsafe { SetWindowPos(hwnd.0 as _, HWND_TOP, at[0], at[1], at[2], at[3], SWP_NOACTIVATE | how) } == 0 { return Err(FAILED.into()); }
        Ok(())
    }
    /// A child of Bob's window stays one; a window of its own already stands where it should.
    pub fn settle(app: &AppHandle, id: &str, place: Option<Place>) -> Result<(), String> {
        let Some(p) = place else { return Ok(()) };
        let scale = app.get_webview_window("main").ok_or(GONE)?.scale_factor().map_err(|e| e.to_string())?;
        let at = |v: f64| (v.max(0.0) * scale).round() as i32;
        lay(app, id, [at(p.x), at(p.y), at(p.x + p.width) - at(p.x), at(p.y + p.height) - at(p.y)], SWP_SHOWWINDOW)
    }
    pub fn hide(app: &AppHandle, id: &str) -> Result<(), String> { lay(app, id, [0; 4], SWP_HIDEWINDOW | SWP_NOMOVE | SWP_NOSIZE) }
    pub fn step(window: &WebviewWindow, back: bool) -> Result<(), String> {
        window.with_webview(move |v| unsafe {
            if let Ok(core) = v.controller().CoreWebView2() { let _ = if back { core.GoBack() } else { core.GoForward() }; }
        }).map_err(|e| e.to_string())
    }
}
#[cfg(windows)]
use win::{filter, guard, hide, settle, step};

// ---- the windows ---------------------------------------------------------------------------

fn root() -> PathBuf { crate::portal::data_root().join("sites") }
/// Every app and every person has saved sign-ins of its own.
fn folder_name(person: &str, key: &str) -> Result<String, String> {
    if !(key.starts_with("app:") || key.starts_with("host:")) || key.len() > 300 { return Err(FAILED.into()); }
    Ok(crate::pc_sign::digest(json!([person, key]).to_string().as_bytes())[..32].into())
}
fn folder(key: &str) -> Result<PathBuf, String> {
    let folder = root().join(folder_name(&crate::portal::person(), key)?);
    let mut make = std::fs::DirBuilder::new();
    make.recursive(true);
    #[cfg(unix)]
    { use std::os::unix::fs::DirBuilderExt; make.mode(0o700); }
    make.create(&folder).map_err(|_| FAILED)?;
    Ok(folder)
}
/// The same website keeps its name for as long as Bob runs: on Linux its saved data stays bound to the first one.
fn label(folder: &Path) -> String {
    static NAMES: Mutex<Vec<PathBuf>> = Mutex::new(Vec::new());
    let mut names = held(&NAMES);
    let n = names.iter().position(|f| f == folder).unwrap_or_else(|| { names.push(folder.into()); names.len() - 1 });
    format!("site-{}", n + 1)
}
fn tell(app: &AppHandle, id: &str, now: &Now, loading: bool) {
    let now = held(now);
    let Some(url) = &now.0 else { return };
    let _ = app.emit_to("main", "site://state", json!({"id": id, "url": url.as_str(), "title": now.1, "loading": loading}));
}
fn ask(app: &AppHandle, id: &str, kind: &str, url: &str, name: &str) {
    let url: String = url.chars().take(2000).collect();
    let _ = app.emit_to("main", "site://ask", json!({"id": id, "kind": kind, "url": url, "name": name}));
}
/// A website, or an address it wanted to go to, did not open.
#[cfg(target_os = "linux")]
fn failed(app: &AppHandle, id: &str, url: &str, why: &str) {
    let _ = app.emit_to("main", "site://state", json!({"id": id, "url": url.chars().take(2000).collect::<String>(), "title": "", "loading": false, "failed": why}));
}
/// An empty window with the rules every window of a website gets before anything is loaded into it.
fn dress<'a>(app: &'a AppHandle, id: &str, rules: &Rules, now: Now) -> WebviewWindowBuilder<'a, Wry, AppHandle> {
    let (main, site) = (id == rules.site, rules.site.clone());
    let builder = WebviewWindowBuilder::new(app, id, WebviewUrl::External("about:blank".parse().unwrap()))
        .title(&rules.name).data_directory(rules.folder.clone()).devtools(false).disable_drag_drop_handler()
        .on_navigation(|to| matches!(to.scheme(), "https" | "http" | "about" | "blob" | "data"))
        .on_permission_request(|_, _| PermissionResponse::Deny)
        // Bob's own page is never an answer to a website.
        .on_web_resource_request(|_, answer| { *answer.status_mut() = tauri::http::StatusCode::FORBIDDEN; *answer.body_mut() = Vec::new().into(); })
        .on_new_window({
            let (app, id, rules, now) = (app.clone(), id.to_string(), rules.clone(), now.clone());
            move |to, features| {
                #[cfg(windows)]
                if !clicks(|c| c.take(&id)) { return NewWindowResponse::Deny; }
                if sign_in(&to, features.size().is_some()) { return popup(&app, &rules, features); }
                if !matches!(to.scheme(), "http" | "https") { return NewWindowResponse::Deny; }
                if held(&now).0.as_ref().is_some_and(|here| same_site(here, &to)) {
                    let window = app.get_webview_window(&id);
                    std::thread::spawn(move || window.map(|w| w.navigate(to)));
                } else {
                    ask(&app, &rules.site, "link", to.as_str(), &site_name(&to));
                }
                NewWindowResponse::Deny
            }
        })
        .on_document_title_changed({
            let (site, now) = (site.clone(), now.clone());
            move |w, title| {
                held(&now).1 = title.chars().take(300).collect();
                if main { tell(w.app_handle(), &site, &now, false); }
            }
        })
        .on_page_load({
            let (site, name) = (site.clone(), rules.name.clone());
            move |w, page| {
                let loading = page.event() == PageLoadEvent::Started;
                if page.url().as_str() == "about:blank" {
                    // The empty page from before the first one: nobody wants to go back to it.
                    if main && !loading && held(&now).0.is_some() { let _ = w.eval("history.forward()"); }
                    return;
                }
                if loading {
                    *held(&now) = (Some(page.url().clone()), String::new());
                    let _ = w.set_title(&format!("{name} - {}", site_name(page.url())));
                }
                if main { tell(w.app_handle(), &site, &now, loading); }
            }
        });
    #[cfg(windows)]
    let builder = builder.additional_browser_args(&browser_words(rules.own.as_ref()))
        // The words above do not reach a direct line to another computer.
        .initialization_script_for_all_frames(format!("{}window.print=()=>{{}};\n{}", crate::page::NO_DIRECT_LINE, crate::page::NO_PRINT));
    // Without this the engine saves everything. On Linux `downloads` tells how it ended.
    #[cfg(windows)]
    static BUSY: Mutex<Option<HashMap<String, PathBuf>>> = Mutex::new(None);
    builder.on_download(move |w, event| {
        match event {
            DownloadEvent::Requested { url, destination } => {
                let Some(path) = save_as(w.app_handle(), &site, url.as_str(), destination) else { return false };
                #[cfg(windows)]
                held(&BUSY).get_or_insert_default().insert(url.into(), path.clone());
                *destination = path;
            }
            #[cfg(windows)]
            DownloadEvent::Finished { url, success, .. } => if let (Some(path), true) = (held(&BUSY).get_or_insert_default().remove(url.as_str()), success) {
                ask(w.app_handle(), &site, "saved", url.as_str(), &path.file_name().unwrap_or_default().to_string_lossy());
            },
            _ => {}
        }
        true
    })
}
/// A window that a website opened to sign in. It runs under the rules of that website.
fn popup(app: &AppHandle, rules: &Rules, features: NewWindowFeatures) -> NewWindowResponse<Wry> {
    static COUNT: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(1);
    if family(app, &rules.site).len() > POPUPS { return NewWindowResponse::Deny; }
    let id = format!("{}-{}", rules.site, COUNT.fetch_add(1, std::sync::atomic::Ordering::Relaxed));
    let Ok(window) = dress(app, &id, rules, Now::default()).inner_size(520.0, 680.0).window_features(features).build() else { return NewWindowResponse::Deny };
    if guard(&window, rules).is_err() { let _ = window.destroy(); return NewWindowResponse::Deny; }
    NewWindowResponse::Create { window }
}
/// The window of a website and its pop-ups.
fn family(app: &AppHandle, id: &str) -> Vec<WebviewWindow> {
    let popups = format!("{id}-");
    app.webview_windows().into_iter().filter(|(l, _)| l == id || l.starts_with(&popups)).map(|(_, w)| w).collect()
}
// Closed websites whose process still has its last moment.
#[cfg(target_os = "linux")]
thread_local!(static LEAVING: std::cell::RefCell<Vec<webkit2gtk::WebView>> = const { std::cell::RefCell::new(Vec::new()) });
/// Close a window, and end the engine's process behind it: that one stays otherwise, also when it is busy without end.
pub(crate) fn let_go(window: &WebviewWindow) { leave(window, false) }
#[cfg_attr(not(target_os = "linux"), allow(unused_variables))]
fn leave(window: &WebviewWindow, now: bool) {
    #[cfg(target_os = "linux")]
    {
        let own = window.clone();
        let _ = window.app_handle().run_on_main_thread(move || {
            let view = view(&own);
            if let (true, Some(view)) = (now, &view) { webkit2gtk::WebViewExt::terminate_web_process(view); }
            let _ = own.destroy();
            // The website still hears that it closes, and keeps what was typed last.
            if let (false, Some(view)) = (now, view) {
                LEAVING.with_borrow_mut(|all| all.push(view.clone()));
                gtk::glib::timeout_add_local_once(Duration::from_millis(500), move || {
                    LEAVING.with_borrow_mut(|all| all.retain(|v| *v != view));
                    webkit2gtk::WebViewExt::terminate_web_process(&view);
                });
            }
        });
    }
    #[cfg(not(target_os = "linux"))]
    let _ = window.destroy();
}
fn end(app: &AppHandle, id: &str) {
    held(&SITES).retain(|s| s.id != id);
    saves(id, |s| *s = Saves::NEW);
    for window in family(app, id) { let_go(&window); }
    let until = Instant::now() + Duration::from_secs(3);
    while !family(app, id).is_empty() && Instant::now() < until { std::thread::sleep(Duration::from_millis(20)); }
}
/// Bob's window closed or starts over: nothing that belongs to it stays.
pub(crate) fn end_all(app: &AppHandle) {
    held(&SITES).clear();
    for (label, window) in app.webview_windows() {
        if label.starts_with("site-") || label.starts_with("page-") { leave(&window, true); }
    }
    // Bob may be gone before their moment is over.
    #[cfg(target_os = "linux")]
    let _ = app.run_on_main_thread(|| for view in LEAVING.take() { webkit2gtk::WebViewExt::terminate_web_process(&view); });
}
fn end_hidden(app: &AppHandle, after: Duration) {
    let _turn = held(&TURN);
    let old: Vec<String> = held(&SITES).iter().filter(|s| !s.shown && s.since.elapsed() >= after).map(|s| s.id.clone()).collect();
    for id in old { end(app, &id); }
}
fn build(app: &AppHandle, id: &str, rules: &Rules, now: &Now, place: Option<Place>) -> Result<(), String> {
    let builder = dress(app, id, rules, now.clone()).inner_size(1000.0, 760.0).visible(place.is_none());
    #[cfg(windows)]
    let builder = if place.is_none() { builder } else {
        let bob = app.get_webview_window("main").ok_or(FAILED)?.hwnd().map_err(|e| e.to_string())?;
        builder.parent_raw(bob).decorations(false).shadow(false).resizable(false).skip_taskbar(true)
    };
    let window = builder.build().map_err(|e| e.to_string())?;
    guard(&window, rules)?;
    settle(app, id, place)
}
fn open(app: &AppHandle, key: &str, mut url: Url, name: String, place: Place, mut apart: bool) -> Result<Value, String> {
    let _turn = held(&TURN);
    let folder = folder(key)?;
    let id = label(&folder);
    let known = held(&SITES).iter().find(|s| s.id == id).map(|s| (s.home.clone(), s.apart, s.now.clone()));
    if let (Some((home, was_apart, now)), Some(window)) = (known, app.get_webview_window(&id)) {
        if apart == was_apart || cfg!(not(windows)) {
            settle(app, &id, (!apart).then_some(place))?;
            if let Some(s) = held(&SITES).iter_mut().find(|s| s.id == id) { (s.home, s.apart, s.shown) = (url.clone(), apart, true); }
            if home != url { window.navigate(url).map_err(|_| FAILED)?; } else { tell(app, &id, &now, false); }
            if apart { let _ = window.set_focus(); }
            return Ok(json!({"id": id, "host": if apart { "window" } else { "pane" }}));
        }
        // On Windows it cannot move between Bob's window and its own, so it opens again where it was.
        url = held(&now).0.clone().unwrap_or(url);
        end(app, &id);
    }
    let oldest = { let s = held(&SITES); (s.len() >= MOST).then(|| s.iter().min_by_key(|s| (s.shown, s.since)).map(|s| s.id.clone())).flatten() };
    if let Some(oldest) = oldest { end(app, &oldest); }

    let own = local(&url).then(|| url.clone());
    let rules = Rules { site: id.clone(), name, filter: filter(app, own.as_ref())?, own, folder };
    let now = Now::default();
    if !apart && build(app, &id, &rules, &now, Some(place)).is_err() { end(app, &id); apart = true; }
    if apart { build(app, &id, &rules, &now, None).inspect_err(|_| end(app, &id))?; }
    let window = app.get_webview_window(&id).ok_or(FAILED)?;
    window.on_window_event({
        let (app, id, own) = (app.clone(), id.clone(), window.clone());
        move |event| match event {
            WindowEvent::CloseRequested { api, .. } => { api.prevent_close(); let_go(&own); }
            WindowEvent::Destroyed => {
                held(&SITES).retain(|s| s.id != id);
                for popup in family(&app, &id) { let _ = popup.destroy(); }
                let _ = app.emit_to("main", "site://state", json!({"id": id, "url": "", "title": "", "loading": false, "closed": true}));
            }
            _ => {}
        }
    });
    held(&SITES).push(Site { id: id.clone(), home: url.clone(), apart, shown: true, since: Instant::now(), now });
    window.navigate(url).map_err(|_| FAILED)?;
    static WATCH: Once = Once::new();
    WATCH.call_once(|| { let app = app.clone(); std::thread::spawn(move || loop { std::thread::sleep(Duration::from_secs(30)); end_hidden(&app, HIDDEN); }); });
    Ok(json!({"id": id, "host": if apart { "window" } else { "pane" }}))
}
fn window_of(app: &AppHandle, id: &str) -> Result<WebviewWindow, String> {
    held(&SITES).iter().any(|s| s.id == id).then(|| app.get_webview_window(id)).flatten().ok_or_else(|| GONE.into())
}

// ---- commands, all only for Bob's own window --------------------------------------------------

async fn run<T: Send + 'static>(work: impl FnOnce() -> Result<T, String> + Send + 'static) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(work).await.map_err(|_| FAILED.to_string())?
}
#[tauri::command]
pub async fn site_open(window: WebviewWindow, app: AppHandle, key: String, url: String, name: String, place: Option<Place>, host: String) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    let url = address(&url)?;
    run(move || open(&app, &key, url, name.chars().take(120).collect(), place.unwrap_or_default(), host == "window")).await
}
#[tauri::command]
pub async fn site_place(window: WebviewWindow, app: AppHandle, id: String, place: Option<Place>, visible: bool) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    run(move || {
        let _turn = held(&TURN);
        window_of(&app, &id)?;
        let apart = held(&SITES).iter_mut().find(|s| s.id == id).map(|s| {
            // A window of its own stands where the person put it.
            if !s.apart && s.shown != visible { (s.shown, s.since) = (visible, Instant::now()); }
            s.apart
        });
        if apart != Some(false) { return Ok(()); }
        if visible { settle(&app, &id, Some(place.unwrap_or_default())) } else { hide(&app, &id) }
    }).await
}
#[tauri::command]
pub async fn site_go(window: WebviewWindow, app: AppHandle, id: String, action: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    run(move || {
        let site = window_of(&app, &id)?;
        match action.as_str() {
            "back" => step(&site, true),
            "forward" => step(&site, false),
            "reload" => site.reload().map_err(|_| FAILED.into()),
            "home" => {
                let home = held(&SITES).iter().find(|s| s.id == id).map(|s| s.home.clone()).ok_or(GONE)?;
                site.navigate(home).map_err(|_| FAILED.into())
            }
            // The answer to the question about more files.
            "save" => { saves(&id, Saves::allow); Ok(()) }
            "no" => { saves(&id, |s| s.quiet = true); Ok(()) }
            _ => Err(FAILED.into()),
        }
    }).await
}
#[tauri::command]
pub async fn site_close(window: WebviewWindow, app: AppHandle, id: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    run(move || { let _turn = held(&TURN); if window_of(&app, &id).is_ok() { end(&app, &id); } Ok(()) }).await
}
/// Forget the sign-ins and everything else this website saved on this PC.
#[tauri::command]
pub async fn site_forget(window: WebviewWindow, app: AppHandle, key: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    run(move || {
        let _turn = held(&TURN);
        let folder = folder(&key)?;
        let id = label(&folder);
        end(&app, &id);
        // The engine keeps a copy in memory, so it has to do this itself.
        let rules = Rules { site: id.clone(), name: String::new(), own: None, folder, filter: 0 };
        let window = dress(&app, &id, &rules, Now::default()).visible(false).build().map_err(|_| FAILED)?;
        let done = window.clear_all_browsing_data().map_err(|_| FAILED.to_string());
        std::thread::sleep(Duration::from_millis(800));
        end(&app, &id);
        done
    }).await
}

#[cfg(test)]
mod tests {
    use super::*;
    fn url(text: &str) -> Url { Url::parse(text).unwrap() }

    #[test]
    fn only_web_addresses_open() {
        for good in ["https://github.com/", " http://example.com/a?b=1 ", "http://192.168.1.5:8123/"] { assert!(address(good).is_ok(), "{good}"); }
        for bad in ["", "github.com", "file:///etc/passwd", "javascript:alert(1)", "tauri://localhost/", "https://me:secret@example.com/", "https://me@example.com/", "ftp://example.com/", &format!("https://example.com/{}", "a".repeat(2000))] {
            assert!(address(bad).is_err(), "{bad}");
        }
    }
    #[test]
    fn this_pc_and_the_home_network_are_known() {
        for near in ["http://localhost/", "http://a.localhost:8/", "http://localhost./", "http://127.0.0.1/", "http://2130706433/", "http://127.1/", "http://0.0.0.0/", "http://10.1.2.3/", "http://172.16.0.1/", "http://172.31.0.1/",
            "http://192.168.7.50/", "http://169.254.1.1/", "http://100.64.0.1/", "http://100.127.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://router/", "http://printer.local/", "http://nas.lan/", "http://x.home.arpa/", "http://pc.tail1.ts.net/", "http://tauri.localhost/"] {
            assert!(local(&url(near)), "{near}");
        }
        for far in ["https://github.com/", "http://172.32.0.1/", "http://100.63.0.1/", "http://100.128.0.1/", "http://8.8.8.8/", "https://local.example.com/", "https://thelan.com/"] { assert!(!local(&url(far)), "{far}"); }
    }
    /// It never lies over the chat beside it, where the questions stand.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_website_ends_where_its_place_ends() {
        let all = linux::corner(84, 74, (936, 826));
        assert_eq!((all.x(), all.y(), all.width(), all.height()), (0, 0, 84 + 936, 74 + 826));
        let none = linux::corner(84, 74, (-1, 0));
        assert_eq!((none.width(), none.height()), (85, 75));
    }
    /// The rules as WebKit applies them: a later "ignore" takes back every block before it.
    fn blocked(own: Option<&str>, to: &str) -> bool {
        let rules: Vec<Value> = serde_json::from_str(&webkit_rules(own.map(url).as_ref())).unwrap();
        rules.iter().fold(false, |now, r| match regex::Regex::new(&format!("(?i){}", r["trigger"]["url-filter"].as_str().unwrap())).unwrap().is_match(to) {
            true => r["action"]["type"] == "block",
            false => now,
        })
    }
    #[test]
    fn a_website_reaches_nothing_near() {
        for near in ["http://localhost/", "http://localhost.:80/", "ws://a.localhost:9/x", "http://127.0.0.1:8080/", "http://0.0.0.0/", "http://10.0.0.1/", "http://172.16.0.1/", "http://172.29.0.1/", "http://172.31.0.1/", "http://192.168.1.1/",
            "http://169.254.169.254/", "http://100.64.0.1:8443/mcp", "http://100.99.0.1/", "http://100.119.0.1/", "http://100.127.0.1/", "http://[::1]/", "http://router/", "http://router./", "http://nas.local/", "http://nas.lan:5000/", "http://a.internal/",
            "http://a.home.arpa/", "http://pc.x.ts.net/", "http://me:pw@127.0.0.1/", "tauri://localhost/index.html", "bobpage://localhost/abc/index.html", "ipc://localhost/pc_decide"] {
            assert!(blocked(None, near), "{near}");
            assert!(blocked(Some("http://192.168.7.7:8123/"), near), "{near}");
        }
        for far in ["https://github.com/", "https://a.b.example.com:8443/x@y", "https://medium.com/@someone", "https://example.com/?to=http://127.0.0.1/", "https://172.32.0.1/", "https://100.128.0.1/", "https://local.example.com/"] {
            assert!(!blocked(None, far), "{far}");
        }
        let home = Some("http://192.168.7.7:8123/start");
        for own in ["http://192.168.7.7:8123/a", "ws://192.168.7.7:8123/live"] { assert!(!blocked(home, own), "{own}"); }
        for other in ["http://192.168.7.7/", "http://192.168.7.7:22/", "https://192.168.7.7:8123/", "http://192.168.7.70:8123/"] { assert!(blocked(home, other), "{other}"); }
        assert!(!blocked(Some("http://[::1]:9/"), "http://[::1]:9/x"));
        assert!(!webkit_rules(None).contains('|'));
    }
    #[test]
    fn windows_gets_the_same_and_keeps_its_warning_page() {
        let words = browser_words(None);
        for rule in ["MAP localhost ~NOTFOUND", "MAP *.localhost ~NOTFOUND", "MAP 127.* ~NOTFOUND", "MAP 192.168.* ~NOTFOUND", "MAP 172.16.* ~NOTFOUND", "MAP 172.31.* ~NOTFOUND", "MAP 100.64.* ~NOTFOUND", "MAP 100.127.* ~NOTFOUND", "MAP [*]:* ~NOTFOUND", "MAP *.ts.net ~NOTFOUND"] {
            assert!(words.contains(rule), "{rule}");
        }
        assert!(!words.contains("SmartScreen") && !words.contains("EXCLUDE") && !words.contains("172.32"));
        assert!(browser_words(Some(&url("http://192.168.7.7:8123/"))).ends_with(",EXCLUDE 192.168.7.7\""));
    }
    #[test]
    fn a_new_window_is_the_same_site_a_sign_in_or_a_question() {
        for (a, b, same) in [("https://www.example.com/", "https://docs.example.com/x", true), ("https://example.com/", "https://example.org/", false), ("https://a.co.uk/", "https://b.co.uk/", false),
            ("https://x.a.co.uk/", "https://a.co.uk/", true), ("http://127.0.0.1:1/", "http://127.0.0.1:2/", true), ("http://10.0.0.1/", "http://11.0.0.1/", false)] {
            assert_eq!(same_site(&url(a), &url(b)), same, "{a} {b}");
        }
        for yes in ["about:blank", "https://accounts.google.com/o/oauth2/v2/auth?x", "https://auth.openai.com/x", "https://github.com/login/oauth/authorize", "https://a.com/sign-in", "https://a.com/sso/x", "https://mylogin.a.com/", "https://a.com/userauth", "https://a.com/authorise"] { assert!(sign_in(&url(yes), false), "{yes}"); }
        for no in ["https://a.com/author/anna", "https://a.com/lesson-1", "https://a.com/session", "https://a.com/?next=login", "https://authors.com/"] { assert!(!sign_in(&url(no), false), "{no}"); }
        assert!(sign_in(&url("https://a.com/"), true));
    }
    #[test]
    fn only_a_press_opens_a_new_window() {
        let mut c = Clicks(Vec::new());
        c.put("site-1", true); c.put("site-2", false); c.put("site-1", false);
        assert_eq!([c.take("site-2"), c.take("site-1"), c.take("site-1")], [false, true, false], "each window in its own order");
        c.put("site-1", false); c.put("site-2", false); c.forget("site-1");
        assert!(c.take("site-1") && !c.take("site-2") && c.0.is_empty(), "opened again it starts anew");
    }
    #[test]
    fn downloads_get_a_plain_free_name_and_never_run() {
        let dir = std::env::temp_dir().join(format!("site-names-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&dir).unwrap();
        for (asked, name) in [("list.pdf", "list.pdf"), ("../../.bashrc", "bashrc"), (r"..\..\a.txt", "a.txt"), ("", "download"), ("...", "download"), ("a\n:b.txt", "ab.txt")] {
            assert_eq!(free_place(&dir, asked), dir.join(name), "{asked}");
        }
        std::fs::write(dir.join("list.pdf"), "").unwrap();
        assert_eq!(free_place(&dir, "list.pdf"), dir.join("list (2).pdf"));
        for bad in ["a.exe", "a.EXE", "a.pdf.lnk", "a.msi ", "a.bat.", "x.desktop", "x.AppImage", "x.sh", "x.vbs", "x.msc", "x.msp", "x.wsh", "x.deb"] { assert!(runs(bad), "{bad}"); }
        for good in ["a.pdf", "exe", "photo.jpg", "a.exe.pdf", "table.xlsx"] { assert!(!runs(good), "{good}"); }
        std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]
    fn a_website_saves_one_file_for_each_press() {
        let site = "site-test-saves";
        let take = || saves(site, Saves::take);
        assert_eq!([take(), take()], [true, false], "the first is free, for an address that is a file");
        saves(site, Saves::pressed); saves(site, Saves::pressed);
        assert_eq!([take(), take()], [true, false], "two presses are not two files later");
        assert!(saves("site-test-other", Saves::take));
    }
    #[test]
    fn many_presses_are_few_files_and_a_yes_is_many() {
        let mut s = Saves::NEW;
        assert_eq!((0..40).filter(|_| { s.pressed(); s.take() }).count(), FREE, "pressed forty times in ten seconds");
        s.saved.clear(); s.pressed();
        assert!(s.take());
        for more in [50, 100, 200, 400, 800, 800] {
            s.allow(); s.pressed();
            assert_eq!((0..1000).filter(|_| s.take()).count(), more);
        }
        s.quiet = true; s.pressed();
        assert!(!s.quiet, "a no lasts until the next press");
    }
    #[test]
    fn typing_and_a_held_key_are_no_press() {
        let mut keys = Keys { down: None };
        for letter in ["a", "B", "Tab", "BackSpace", "Down"] { assert!(!keys.pressed(38, Some(letter), 0), "{letter}"); keys.released(); }
        assert!(!keys.pressed(38, None, 0));
        assert!(keys.pressed(36, Some("Return"), 5000));
        assert!(!keys.pressed(36, Some("Return"), 5500) && !keys.pressed(36, Some("Return"), 5530), "held down");
        keys.released();
        assert!(keys.pressed(36, Some("Return"), 5600) && keys.pressed(65, Some("space"), 5700));
        assert!(keys.pressed(65, Some("space"), 9000), "the release went to another window");
    }
    #[test]
    fn saved_sign_ins_belong_to_one_app_and_one_person() {
        let name = |person: &str, key: &str| folder_name(person, key).unwrap();
        assert_eq!(name("sam", "app:1"), name("sam", "app:1"));
        assert!(name("sam", "app:1") != name("sam", "app:2") && name("sam", "app:1") != name("robin", "app:1"));
        assert!(name("sam", "host:../x").bytes().all(|b| b.is_ascii_hexdigit()) && name("sam", "app:1").len() == 32);
        assert!(folder_name("sam", "somewhere").is_err() && folder_name("sam", &format!("app:{}", "a".repeat(400))).is_err());
    }
}
