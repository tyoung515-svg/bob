//! LT3: the link from Bob's runtime to the engines on this PC.
//!
//! The app runs `local_relay.py` inside the runtime distro through wsl.exe, as an
//! unprivileged user, listening on the distro's own 127.0.0.1. Requests arrive here over
//! that process's stdout; the answer goes back over its stdin. Nothing listens on a network
//! adapter on either side, so no firewall rule is needed and nothing is exposed to the home
//! network. To Bob the relay is one OpenAI-compatible server: `/v1/models` lists the models
//! of every running engine, and a chat is sent to the engine that runs the model it names.
//!
//! Only these paths are relayed: GET /v1/models, GET /health, POST /v1/chat/completions,
//! /v1/completions, /v1/embeddings.

use crate::local_engines::{self, Engine};
use crate::local_http;
use base64::Engine as _;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

pub const RELAY_PORT: u16 = 11500;
pub const RELAY_URL: &str = "http://127.0.0.1:11500";
const SCRIPT: &str = include_str!("local_relay.py");
const RELAY_USER: &str = "nobody";
const ROUTES_FRESH: Duration = Duration::from_secs(3);

// ── routing: which engine answers for which model id ────────────────────────

#[derive(Debug, Clone, PartialEq)]
pub struct Route {
    pub id: String,
    pub engine_id: String,
    pub engine_label: String,
    pub url: String,
    pub real_id: String,
}

/// One id per model across running engines. A clash gets the engine kind as a prefix
/// ("ollama/qwen3:4b") on every engine but the first.
pub fn routes_for(engines: &[Engine]) -> Vec<Route> {
    let mut out: Vec<Route> = Vec::new();
    let mut taken = HashSet::new();
    for e in engines.iter().filter(|e| e.running) {
        let Some(url) = e.url.clone() else { continue };
        for served in &e.served {
            let id = if taken.contains(served) { format!("{}/{served}", e.kind) } else { served.clone() };
            if !taken.insert(id.clone()) {
                continue;
            }
            out.push(Route { id, engine_id: e.id.clone(), engine_label: e.label.clone(), url: url.clone(), real_id: served.clone() });
        }
    }
    out
}

static ROUTES: Mutex<Option<(Instant, Vec<Route>)>> = Mutex::new(None);

fn routes() -> Vec<Route> {
    if let Some((at, r)) = ROUTES.lock().unwrap().as_ref() {
        if at.elapsed() < ROUTES_FRESH {
            return r.clone();
        }
    }
    let r = local_engines::engines_now().map(|e| routes_for(&e)).unwrap_or_default();
    *ROUTES.lock().unwrap() = Some((Instant::now(), r.clone()));
    r
}

fn forget_routes() {
    *ROUTES.lock().unwrap() = None;
}

pub fn models_reply(routes: &[Route]) -> Value {
    json!({
        "object": "list",
        "data": routes.iter().map(|r| json!({ "id": r.id, "object": "model", "owned_by": r.engine_label })).collect::<Vec<_>>(),
    })
}

/// Swap the model id Bob asked for with the engine's own id.
pub fn rewrite_model(body: &[u8], real_id: &str) -> Result<Vec<u8>, String> {
    let mut v: Value = serde_json::from_slice(body).map_err(|e| format!("the request is not JSON: {e}"))?;
    v["model"] = json!(real_id);
    Ok(serde_json::to_vec(&v).unwrap())
}

pub fn requested_model(body: &[u8]) -> Option<String> {
    serde_json::from_slice::<Value>(body).ok()?.get("model")?.as_str().map(str::to_string)
}

// ── the relay process ───────────────────────────────────────────────────────

struct Relay {
    child: Child,
    #[cfg(windows)]
    _job: Option<std::os::windows::io::OwnedHandle>,
    started_at: String,
    hello: Arc<Mutex<bool>>,
    served: Arc<Mutex<u64>>,
    last_error: Arc<Mutex<Option<String>>>,
}

static RELAY: Mutex<Option<Relay>> = Mutex::new(None);
static LAST_EXIT: Mutex<Option<String>> = Mutex::new(None);
static LAST_STDERR: Mutex<Option<String>> = Mutex::new(None);

fn send(stdin: &Arc<Mutex<ChildStdin>>, frame: Value) -> bool {
    let mut line = serde_json::to_vec(&frame).unwrap();
    line.push(b'\n');
    let mut w = stdin.lock().unwrap();
    w.write_all(&line).and_then(|_| w.flush()).is_ok()
}

fn b64(data: &[u8]) -> String {
    base64::engine::general_purpose::STANDARD.encode(data)
}

/// Answers one relayed request. Runs on its own thread.
fn answer(frame: Value, stdin: Arc<Mutex<ChildStdin>>, cancelled: Arc<Mutex<HashSet<u64>>>, served: Arc<Mutex<u64>>, last_error: Arc<Mutex<Option<String>>>) {
    let Some(id) = frame["id"].as_u64() else { return };
    let method = frame["m"].as_str().unwrap_or("GET").to_string();
    let path = frame["p"].as_str().unwrap_or("/").split('?').next().unwrap_or("/").to_string();
    let body = base64::engine::general_purpose::STANDARD.decode(frame["b"].as_str().unwrap_or("")).unwrap_or_default();
    let reply_json = |status: u16, v: Value| {
        send(&stdin, json!({ "t": "head", "id": id, "s": status, "ct": "application/json" }));
        send(&stdin, json!({ "t": "data", "id": id, "b": b64(&serde_json::to_vec(&v).unwrap()) }));
        send(&stdin, json!({ "t": "end", "id": id }));
    };
    let error = |status: u16, msg: String| json!({ "error": { "message": msg, "code": status } });
    *served.lock().unwrap() += 1;
    match (method.as_str(), path.as_str()) {
        ("GET", "/health") => reply_json(200, json!({ "status": "ok" })),
        ("GET", "/v1/models") => reply_json(200, models_reply(&routes())),
        ("POST", "/v1/chat/completions" | "/v1/completions" | "/v1/embeddings") => {
            let Some(model) = requested_model(&body) else {
                return reply_json(400, error(400, "the request names no model".into()));
            };
            let mut route = routes().into_iter().find(|r| r.id == model);
            if route.is_none() {
                forget_routes();
                route = routes().into_iter().find(|r| r.id == model);
            }
            let Some(route) = route else {
                return reply_json(404, error(404, format!("the model \"{model}\" is not running on this PC; start it in BoB's Local tab")));
            };
            let body = match rewrite_model(&body, &route.real_id) {
                Ok(b) => b,
                Err(e) => return reply_json(400, error(400, e)),
            };
            let mut started = false;
            let result = local_http::stream(&route.url, "POST", &path, &body, Duration::from_secs(600),
                &mut |status, ctype| {
                    started = true;
                    send(&stdin, json!({ "t": "head", "id": id, "s": status, "ct": ctype }));
                },
                &mut |data| {
                    if cancelled.lock().unwrap().remove(&id) {
                        return false;
                    }
                    send(&stdin, json!({ "t": "data", "id": id, "b": b64(data) }))
                });
            match result {
                Ok(()) => { send(&stdin, json!({ "t": "end", "id": id })); }
                Err(e) => {
                    let msg = format!("{}: {e}", route.engine_label);
                    *last_error.lock().unwrap() = Some(msg.clone());
                    if started {
                        send(&stdin, json!({ "t": "end", "id": id }));
                    } else {
                        send(&stdin, json!({ "t": "err", "id": id, "msg": msg }));
                    }
                }
            }
        }
        _ => reply_json(404, error(404, format!("{method} {path} is not relayed"))),
    }
}

/// The runtime distro is running (the relay never boots it).
fn runtime_running() -> bool {
    let mut cmd = Command::new("wsl.exe");
    cmd.args(["-l", "--running", "-q"]).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    let Ok(out) = cmd.output() else { return false };
    // wsl.exe -l prints UTF-16LE.
    let text: String = if out.stdout.len() >= 2 && out.stdout[1] == 0 {
        String::from_utf16_lossy(&out.stdout.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect::<Vec<_>>())
    } else {
        String::from_utf8_lossy(&out.stdout).into_owned()
    };
    let distro = crate::self_repair::distro();
    text.lines().any(|l| l.trim().trim_matches('\0').eq_ignore_ascii_case(distro))
}

fn start_relay() -> Result<(), String> {
    start_relay_in(crate::self_repair::distro())
}

fn start_relay_in(distro: &str) -> Result<(), String> {
    let mut cmd = Command::new("wsl.exe");
    cmd.args(["-d", distro, "-u", RELAY_USER, "--exec", "python3", "-u", "-c", SCRIPT, &RELAY_PORT.to_string()])
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    let mut child = cmd.spawn().map_err(|e| format!("cannot start the relay: {e}"))?;
    #[cfg(windows)]
    let job = crate::windows::owned_job(&child).ok();
    let stdin = Arc::new(Mutex::new(child.stdin.take().ok_or("relay has no stdin")?));
    let stdout = child.stdout.take().ok_or("relay has no stdout")?;
    let stderr = child.stderr.take().ok_or("relay has no stderr")?;
    let hello = Arc::new(Mutex::new(false));
    let served = Arc::new(Mutex::new(0u64));
    let last_error: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let cancelled = Arc::new(Mutex::new(HashSet::new()));
    {
        let (stdin, hello, served, last_error, cancelled) = (stdin.clone(), hello.clone(), served.clone(), last_error.clone(), cancelled.clone());
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { break };
                let Ok(frame) = serde_json::from_str::<Value>(&line) else { continue };
                match frame["t"].as_str() {
                    Some("hello") => *hello.lock().unwrap() = true,
                    Some("cancel") => { if let Some(id) = frame["id"].as_u64() { cancelled.lock().unwrap().insert(id); } }
                    Some("req") => {
                        let (stdin, cancelled, served, last_error) = (stdin.clone(), cancelled.clone(), served.clone(), last_error.clone());
                        std::thread::spawn(move || answer(frame, stdin, cancelled, served, last_error));
                    }
                    _ => {}
                }
            }
        });
    }
    // wsl.exe notices ("Failed to start the systemd user session") are not relay errors;
    // stderr is kept only to explain an exit.
    std::thread::spawn(move || {
        for line in BufReader::new(stderr).lines().map_while(Result::ok) {
            let line = line.replace('\0', "");
            if !line.trim().is_empty() && !line.starts_with("wsl:") {
                *LAST_STDERR.lock().unwrap() = Some(line.chars().take(400).collect());
            }
        }
    });
    *RELAY.lock().unwrap() = Some(Relay {
        child,
        #[cfg(windows)]
        _job: job,
        started_at: chrono::Utc::now().to_rfc3339(), hello, served, last_error,
    });
    Ok(())
}

fn stop_relay() {
    if let Some(mut r) = RELAY.lock().unwrap().take() {
        let _ = r.child.kill();
        let _ = r.child.wait();
    }
}

/// Keeps the relay running while the owner has the link on and the runtime is up.
pub fn ensure() {
    let enabled = local_engines::load_settings().link_enabled;
    let mut guard = RELAY.lock().unwrap();
    if let Some(r) = guard.as_mut() {
        match r.child.try_wait() {
            Ok(None) if enabled => return,
            Ok(None) => { drop(guard); stop_relay(); return; }
            Ok(Some(status)) => {
                let detail = LAST_STDERR.lock().unwrap().clone().unwrap_or_default();
                *LAST_EXIT.lock().unwrap() = Some(format!("relay stopped ({status}) {detail}").trim().to_string());
                *guard = None;
            }
            Err(_) => *guard = None,
        }
    }
    drop(guard);
    if enabled && runtime_running() {
        if let Err(e) = start_relay() {
            *LAST_EXIT.lock().unwrap() = Some(e);
        }
    }
}

static SUPERVISOR: std::sync::Once = std::sync::Once::new();

/// Started once when the app opens: checks the relay every 10 seconds.
pub fn supervise() {
    SUPERVISOR.call_once(|| {
        std::thread::spawn(|| loop {
            ensure();
            std::thread::sleep(Duration::from_secs(10));
        });
    });
}

pub fn status() -> Value {
    let settings = local_engines::load_settings();
    let mut guard = RELAY.lock().unwrap();
    let alive = guard.as_mut().is_some_and(|r| matches!(r.child.try_wait(), Ok(None)));
    let (running, started_at, ready, served, last_error) = match guard.as_ref() {
        Some(r) if alive => (true, Some(r.started_at.clone()), *r.hello.lock().unwrap(), *r.served.lock().unwrap(), r.last_error.lock().unwrap().clone()),
        _ => (false, None, false, 0, None),
    };
    drop(guard);
    let routes = if running { routes() } else { vec![] };
    json!({
        "enabled": settings.link_enabled,
        "running": running,
        "ready": ready,
        "url": RELAY_URL,
        "started_at": started_at,
        "requests": served,
        "last_error": last_error.or_else(|| LAST_EXIT.lock().unwrap().clone()),
        "models": routes.iter().map(|r| json!({ "id": r.id, "engine": r.engine_label })).collect::<Vec<_>>(),
        "default_model": settings.link_model,
    })
}

// ── commands ────────────────────────────────────────────────────────────────

#[tauri::command(async)]
pub fn local_link_status(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    supervise();
    ensure();
    Ok(status())
}

/// The owner turns the link on or off and picks the model Bob uses by default.
#[tauri::command(async)]
pub fn local_link_set(window: tauri::WebviewWindow, enabled: bool, model: Option<String>) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    if let Some(m) = model.as_deref().filter(|m| !m.is_empty()) {
        if !crate::runtime::valid_local_model(m) {
            return Err("not a model id Bob can use".into());
        }
    }
    let chosen = model.clone().filter(|m| !m.is_empty()).or_else(|| local_engines::load_settings().link_model);
    // Bob's settings first: if the runtime refuses, the switch stays as it was.
    crate::runtime::set_lane_local(enabled, chosen.as_deref())?;
    local_engines::set_link(enabled, model)?;
    supervise();
    ensure();
    let deadline = Instant::now() + Duration::from_secs(8);
    while enabled && Instant::now() < deadline {
        if status()["ready"] == true {
            break;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    Ok(status())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn engine(id: &str, kind: &'static str, running: bool, served: &[&str]) -> Engine {
        Engine { id: id.into(), kind, label: id.into(), url: Some(format!("http://127.0.0.1:{}", 8000 + id.len())), running,
            served: served.iter().map(|s| s.to_string()).collect(), ..Default::default() }
    }

    #[test]
    fn running_engines_become_one_model_list_with_clashes_prefixed() {
        let engines = vec![
            engine("llamacpp-1", "llamacpp", true, &["Qwen3.5-9B-UD-Q4_K_XL"]),
            engine("ollama", "ollama", true, &["qwen3:4b", "Qwen3.5-9B-UD-Q4_K_XL"]),
            engine("lmstudio", "lmstudio", false, &["ignored"]),
        ];
        let r = routes_for(&engines);
        let ids: Vec<_> = r.iter().map(|r| r.id.as_str()).collect();
        assert_eq!(ids, vec!["Qwen3.5-9B-UD-Q4_K_XL", "qwen3:4b", "ollama/Qwen3.5-9B-UD-Q4_K_XL"]);
        assert_eq!(r[2].real_id, "Qwen3.5-9B-UD-Q4_K_XL");
        assert_eq!(r[2].engine_id, "ollama");
        assert_eq!(models_reply(&r)["data"][1], json!({ "id": "qwen3:4b", "object": "model", "owned_by": "ollama" }));
    }

    #[test]
    fn the_engine_gets_its_own_model_id() {
        let body = br#"{"model":"ollama/qwen3:4b","messages":[{"role":"user","content":"hi"}],"stream":true}"#;
        assert_eq!(requested_model(body).as_deref(), Some("ollama/qwen3:4b"));
        let out: Value = serde_json::from_slice(&rewrite_model(body, "qwen3:4b").unwrap()).unwrap();
        assert_eq!(out["model"], "qwen3:4b");
        assert_eq!(out["stream"], true);
        assert!(rewrite_model(b"not json", "x").is_err());
        assert_eq!(requested_model(b"{}"), None);
    }

    #[test]
    fn the_relay_script_listens_on_loopback_only() {
        assert!(SCRIPT.contains("asyncio.start_server(handle, \"127.0.0.1\", PORT"));
        assert!(!SCRIPT.contains("0.0.0.0"));
        assert_eq!(RELAY_URL, format!("http://127.0.0.1:{RELAY_PORT}"));
    }
}

#[cfg(test)]
mod this_pc {
    use super::*;

    fn wsl(distro: &str, args: &[&str]) -> String {
        let out = Command::new("wsl.exe").args(["-d", distro, "--exec"]).args(args).output().unwrap();
        String::from_utf8_lossy(&out.stdout).replace('\0', "")
    }

    /// Runs the relay in a stand-in distro (LT_RELAY_DISTRO, e.g. Ubuntu) and talks to a real
    /// llama-server through it from inside that distro, streamed and not streamed.
    /// `cargo test --lib local_relay::this_pc -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn relay_from_a_distro_to_a_real_engine() {
        let distro = std::env::var("LT_RELAY_DISTRO").expect("set LT_RELAY_DISTRO");
        assert!(std::env::var_os("BOB_PORTAL_DATA_ROOT").is_some());
        let engines = local_engines::engines_now().unwrap();
        let llama = engines.iter().find(|e| e.kind == "llamacpp").unwrap().id.clone();
        let snap = local_engines::snapshot().unwrap();
        let model = snap["models"].as_array().unwrap().iter().find(|m| m["name"] == "Qwen3.5-9B-UD-Q4_K_XL").unwrap()["id"].as_str().unwrap().to_string();
        crate::local_run::start(&llama, Some(local_engines::LaunchProfile { model, ctx: 8192, ngl: 999, port: 0, extra: String::new(), mmproj: None, opts: Default::default() })).unwrap();
        start_relay_in(&distro).unwrap();
        let t0 = Instant::now();
        while !*RELAY.lock().unwrap().as_ref().unwrap().hello.lock().unwrap() && t0.elapsed() < Duration::from_secs(20) {
            std::thread::sleep(Duration::from_millis(200));
        }
        println!("relay ready after {:?}", t0.elapsed());
        let py = r#"
import json, sys, time, urllib.request
base = "http://127.0.0.1:11500"
models = json.load(urllib.request.urlopen(base + "/v1/models"))
print("MODELS", [m["id"] for m in models["data"]])
mid = models["data"][0]["id"]
def post(body):
    req = urllib.request.Request(base + "/v1/chat/completions", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=120)
t = time.time()
r = json.load(post({"model": mid, "messages": [{"role": "user", "content": "Say hi in three words."}], "max_tokens": 40, "chat_template_kwargs": {"enable_thinking": False}}))
print("PLAIN", round(time.time() - t, 2), repr(r["choices"][0]["message"]["content"]), r.get("timings", {}).get("predicted_per_second"))
t = time.time(); chunks = 0; text = ""
for line in post({"model": mid, "stream": True, "messages": [{"role": "user", "content": "Count from 1 to 10."}], "max_tokens": 60, "chat_template_kwargs": {"enable_thinking": False}}):
    line = line.decode().strip()
    if line.startswith("data:") and line != "data: [DONE]":
        chunks += 1
        d = json.loads(line[5:])["choices"][0]["delta"]
        text += d.get("content") or ""
print("STREAM", round(time.time() - t, 2), chunks, repr(text))
try:
    post({"model": "nope", "messages": []})
except urllib.error.HTTPError as e:
    print("MISSING", e.code, json.load(e)["error"]["message"])
"#;
        let out = wsl(&distro, &["python3", "-c", py]);
        println!("{out}");
        let s = status();
        println!("status: {s}");
        stop_relay();
        crate::local_run::stop(&llama).unwrap();
        assert!(out.contains("PLAIN") && out.contains("STREAM") && out.contains("MISSING 404"));
    }
}
