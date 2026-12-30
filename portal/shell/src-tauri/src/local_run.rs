//! LT2: starting, stopping and watching local engines; the one-message "Test" that fills the
//! "works" column; and the telemetry strip (GPU, memory, engine speed).
//!
//! Engines BoB starts are its children, held in a Windows Job Object that ends them when BoB
//! closes. Engines started outside BoB (the Ollama tray app, LM Studio's own server) are used
//! but never killed; LM Studio's server is started and stopped through its own `lms` tool.
//! Every engine BoB starts listens on 127.0.0.1 only.

use crate::local_engines::{self, Engine, LaunchProfile};
use crate::local_http;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const LOG_LINES: usize = 600;

pub struct Managed {
    child: Child,
    #[cfg(windows)]
    _job: Option<std::os::windows::io::OwnedHandle>,
    pub url: String,
    pub model: Option<String>,
    pub started_at: String,
    started: Instant,
    log: Arc<Mutex<VecDeque<String>>>,
    pub exit: Option<String>,
    /// A linked engine's start command may start the server and finish (a `launch` command):
    /// finishing cleanly is not stopping. The server stays in BoB's job.
    launcher: bool,
    handed_off: bool,
}

static RUNNING: Mutex<Option<HashMap<String, Managed>>> = Mutex::new(None);

fn with_running<T>(f: impl FnOnce(&mut HashMap<String, Managed>) -> T) -> T {
    let mut guard = RUNNING.lock().unwrap_or_else(|e| e.into_inner());
    f(guard.get_or_insert_with(HashMap::new))
}

/// What the snapshot needs to know about an engine BoB started.
pub struct ManagedView {
    pub url: String,
    pub started_at: String,
    pub exit: Option<String>,
    pub pid: u32,
}

pub fn managed_view(id: &str) -> Option<ManagedView> {
    with_running(|all| {
        let m = all.get_mut(id)?;
        if m.exit.is_none() && !m.handed_off {
            if let Ok(Some(status)) = m.child.try_wait() {
                if m.launcher && status.success() {
                    m.handed_off = true;
                    push_log(&m.log, "[BoB] the start command finished; the server it started keeps running".into());
                    return Some(ManagedView { url: m.url.clone(), started_at: m.started_at.clone(), exit: None, pid: m.child.id() });
                }
                let last = m.log.lock().unwrap().iter().rev().find(|l| !l.trim().is_empty()).cloned().unwrap_or_default();
                m.exit = Some(format!("stopped by itself after {}s ({status}){}", m.started.elapsed().as_secs(),
                    if last.is_empty() { String::new() } else { format!(": {last}") }));
            }
        }
        Some(ManagedView { url: m.url.clone(), started_at: m.started_at.clone(), exit: m.exit.clone(), pid: m.child.id() })
    })
}

fn push_log(log: &Arc<Mutex<VecDeque<String>>>, line: String) {
    let mut l = log.lock().unwrap();
    if l.len() >= LOG_LINES {
        l.pop_front();
    }
    l.push_back(line);
}

fn pump(reader: impl std::io::Read + Send + 'static, log: Arc<Mutex<VecDeque<String>>>) {
    std::thread::spawn(move || {
        let mut r = BufReader::new(reader);
        let mut buf = Vec::new();
        loop {
            buf.clear();
            match r.read_until(b'\n', &mut buf) {
                Ok(0) | Err(_) => break,
                Ok(_) => push_log(&log, String::from_utf8_lossy(&buf).trim_end().to_string()),
            }
        }
    });
}

/// A port on 127.0.0.1 nothing listens on, starting at `from`.
pub fn free_port(from: u16) -> Result<u16, String> {
    (from..from.saturating_add(200))
        .find(|p| std::net::TcpListener::bind(("127.0.0.1", *p)).is_ok())
        .ok_or_else(|| "no free port on 127.0.0.1".into())
}

/// Split the owner's extra arguments ("--flash-attn on -ctk q8_0", quotes kept together).
/// Arguments that would move the server off loopback are refused.
pub fn extra_args(text: &str) -> Result<Vec<String>, String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut quote: Option<char> = None;
    let mut any = false;
    for c in text.chars() {
        match (quote, c) {
            (Some(q), c) if c == q => quote = None,
            (Some(_), c) => cur.push(c),
            (None, '"' | '\'') => { quote = Some(c); any = true; }
            (None, c) if c.is_whitespace() => {
                if !cur.is_empty() || any { out.push(std::mem::take(&mut cur)); }
                any = false;
            }
            (None, c) => cur.push(c),
        }
    }
    if quote.is_some() {
        return Err("an opening quote in the extra arguments is never closed".into());
    }
    if !cur.is_empty() || any {
        out.push(cur);
    }
    for a in &out {
        let flag = a.split('=').next().unwrap_or(a);
        if matches!(flag, "--host" | "--port" | "--listen" | "-m" | "--model" | "--api-key-file") {
            return Err(format!("{flag} is set by BoB; remove it from the extra arguments"));
        }
    }
    Ok(out)
}

pub fn llama_server_args(profile: &LaunchProfile, port: u16, alias: &str) -> Result<Vec<String>, String> {
    let mut args = vec![
        "-m".to_string(), profile.model.clone(),
        "--host".into(), "127.0.0.1".into(),
        "--port".into(), port.to_string(),
        "--alias".into(), alias.to_string(),
        "--metrics".into(),
        "-c".into(), profile.ctx.to_string(),
        "-ngl".into(), profile.ngl.to_string(),
    ];
    if let Some(mm) = profile.mmproj.as_ref().filter(|m| !m.is_empty()) {
        args.extend(["--mmproj".to_string(), mm.clone()]);
    }
    let extra = extra_args(&profile.extra)?;
    // The owner's extra arguments come last; a template switch there wins over the field.
    let mut options = profile.opts.args()?;
    if extra.iter().any(|a| matches!(a.as_str(), "--jinja" | "--no-jinja" | "--chat-template" | "--chat-template-file")) {
        options.retain(|a| a != "--jinja" && a != "--no-jinja");
    }
    args.extend(options);
    args.extend(extra);
    Ok(args)
}

/// The alias llama-server answers to: the model file's name without ".gguf" or split suffix.
pub fn alias_for(model_path: &str) -> String {
    let file = Path::new(model_path).file_name().map(|f| f.to_string_lossy().into_owned()).unwrap_or_default();
    let stem = file.strip_suffix(".gguf").unwrap_or(&file);
    crate::local_gguf::split_part(stem).map(|(b, _, _)| b.to_string()).unwrap_or_else(|| stem.to_string())
}

fn spawn(id: &str, exe: &Path, args: &[String], envs: &[(&str, String)], url: String, model: Option<String>) -> Result<(), String> {
    spawn_in(id, exe, args, exe.parent(), envs, &[], url, model, false)
}

#[allow(clippy::too_many_arguments)]
fn spawn_in(id: &str, exe: &Path, args: &[String], dir: Option<&Path>, envs: &[(&str, String)], env_remove: &[String], url: String, model: Option<String>, launcher: bool) -> Result<(), String> {
    let mut cmd = Command::new(exe);
    cmd.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    if let Some(dir) = dir {
        cmd.current_dir(dir);
    }
    for k in env_remove {
        cmd.env_remove(k);
    }
    for (k, v) in envs {
        cmd.env(k, v);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    let mut child = cmd.spawn().map_err(|e| format!("cannot start {}: {e}", exe.display()))?;
    #[cfg(windows)]
    let job = crate::windows::owned_job(&child).ok();
    let log = Arc::new(Mutex::new(VecDeque::new()));
    push_log(&log, format!("> {} {}", exe.display(), args.join(" ")));
    if let Some(out) = child.stdout.take() { pump(out, log.clone()); }
    if let Some(err) = child.stderr.take() { pump(err, log.clone()); }
    with_running(|all| {
        if let Some(mut old) = all.remove(id) {
            let _ = old.child.kill();
        }
        all.insert(id.to_string(), Managed {
            child,
            #[cfg(windows)]
            _job: job,
            url, model,
            started_at: chrono::Utc::now().to_rfc3339(),
            started: Instant::now(),
            log,
            exit: None,
            launcher,
            handed_off: false,
        });
    });
    Ok(())
}

fn find_engine(id: &str) -> Result<Engine, String> {
    local_engines::engines_now()?.into_iter().find(|e| e.id == id).ok_or_else(|| format!("no engine {id} on this PC any more; rescan"))
}

/// A running engine and the address to reach it (the app's own child first).
pub(crate) fn running_engine(id: &str) -> Result<(Engine, String), String> {
    let engine = find_engine(id)?;
    let url = managed_view(id).filter(|v| v.exit.is_none()).map(|v| v.url).or(engine.url.clone())
        .ok_or_else(|| format!("{} is not running", engine.label))?;
    Ok((engine, url))
}

fn wait_until_up(url: &str, path: &str, id: Option<&str>, secs: u64) -> Result<(), String> {
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(secs) {
        if local_http::get(url, path, Duration::from_millis(800)).is_ok_and(|r| r.status == 200) {
            return Ok(());
        }
        if let Some(view) = id.and_then(managed_view) {
            if let Some(exit) = view.exit {
                return Err(exit);
            }
        }
        std::thread::sleep(Duration::from_millis(300));
    }
    Err(format!("not answering at {url} after {secs}s; it may still be loading (see Logs)"))
}

pub fn start(id: &str, profile: Option<LaunchProfile>) -> Result<(), String> {
    let engine = find_engine(id)?;
    if engine.running && managed_view(id).is_none_or(|v| v.exit.is_some()) && engine.kind != "llamacpp" {
        return Err(format!("{} is already running outside BoB", engine.label));
    }
    let exe = engine.path.clone().map(PathBuf::from).ok_or_else(|| format!("{} is not installed", engine.label))?;
    match engine.kind {
        "llamacpp" => {
            let profile = profile.ok_or("choose a model to run")?;
            if !Path::new(&profile.model).is_file() {
                return Err(format!("model file not found: {}", profile.model));
            }
            let port = if profile.port == 0 { free_port(8100)? } else { profile.port };
            if std::net::TcpListener::bind(("127.0.0.1", port)).is_err() {
                return Err(format!("port {port} is in use"));
            }
            let alias = alias_for(&profile.model);
            let args = llama_server_args(&profile, port, &alias)?;
            let url = format!("http://127.0.0.1:{port}");
            spawn(id, &exe, &args, &[], url.clone(), Some(alias))?;
            local_engines::remember_profile(id, &profile)?;
            // Loading a big model takes a while; /health answers 503 until it is ready.
            wait_until_up(&url, "/health", Some(id), 8).or_else(|e| if e.starts_with("not answering") { Ok(()) } else { Err(e) })
        }
        "llamaswap" => {
            let url = engine.url.clone().unwrap_or_else(|| "http://127.0.0.1:8080".into());
            let (port, _) = local_http::loopback_base(&url)?;
            let config = engine.detail.clone().ok_or("llama-swap has no config.yaml beside it")?;
            let args = vec!["--config".to_string(), config, "--listen".into(), format!("127.0.0.1:{port}")];
            spawn(id, &exe, &args, &[], url.clone(), None)?;
            wait_until_up(&url, "/v1/models", Some(id), 10)
        }
        "ollama" => {
            let url = engine.url.clone().unwrap_or_else(|| "http://127.0.0.1:11434".into());
            let (port, _) = local_http::loopback_base(&url)?;
            spawn(id, &exe, &["serve".to_string()], &[("OLLAMA_HOST", format!("127.0.0.1:{port}"))], url.clone(), None)?;
            wait_until_up(&url, "/api/version", Some(id), 15)
        }
        "lmstudio" => {
            let out = run_tool(&exe, &["server", "start"], Duration::from_secs(60))?;
            let url = engine.url.clone().unwrap_or_else(|| "http://127.0.0.1:1234".into());
            wait_until_up(&url, "/v1/models", None, 20).map_err(|e| format!("{e}\n{out}"))
        }
        "linked" => {
            let l = linked(id)?;
            if std::net::TcpListener::bind(("127.0.0.1", l.port)).is_err() {
                return Err(format!("port {} is in use by something else", l.port));
            }
            let url = crate::local_linked::url(&l);
            let envs: Vec<(&str, String)> = l.env.iter().map(|(k, v)| (k.as_str(), v.clone())).collect();
            let dir = crate::local_linked::cwd(&l);
            spawn_in(id, &exe, &l.args, dir.as_deref(), &envs, &l.env_remove, url.clone(), None, true)?;
            // Big models take minutes: not answering yet is fine, stopping by itself is not.
            wait_until_up(&url, &l.health, Some(id), 8).or_else(|e| if e.starts_with("not answering") { Ok(()) } else { Err(e) })
        }
        _ => Err(format!("{} is not started by BoB", engine.label)),
    }
}

fn linked(id: &str) -> Result<crate::local_linked::LinkedEngine, String> {
    local_engines::load_settings().linked_engines.into_iter().find(|l| crate::local_linked::id_for(&l.name) == id)
        .ok_or_else(|| format!("no linked engine {id}"))
}

pub fn stop(id: &str) -> Result<(), String> {
    if let Some(mut m) = with_running(|all| all.remove(id)) {
        let (launcher, url) = (m.launcher, m.url.clone());
        let _ = m.child.kill();
        let _ = m.child.wait();
        // Dropping the job ends everything still in it.
        drop(m);
        if launcher {
            // A server that left BoB's job answers still: its own stop command, or its port's program.
            std::thread::sleep(Duration::from_millis(1500));
            if local_http::get(&url, "/", Duration::from_millis(800)).is_ok() {
                return crate::local_linked::stop_outside(&linked(id)?);
            }
        }
        return Ok(());
    }
    let engine = find_engine(id)?;
    if engine.kind == "linked" {
        return crate::local_linked::stop_outside(&linked(id)?);
    }
    if engine.kind == "lmstudio" {
        let exe = engine.path.clone().map(PathBuf::from).ok_or("LM Studio is not installed")?;
        run_tool(&exe, &["server", "stop"], Duration::from_secs(30))?;
        return Ok(());
    }
    Err(format!("{} was not started by BoB; stop it where it was started", engine.label))
}

fn run_tool(exe: &Path, args: &[&str], timeout: Duration) -> Result<String, String> {
    let mut cmd = Command::new(exe);
    cmd.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    let mut child = cmd.spawn().map_err(|e| format!("cannot run {}: {e}", exe.display()))?;
    let start = Instant::now();
    while child.try_wait().map_err(|e| e.to_string())?.is_none() {
        if start.elapsed() > timeout {
            let _ = child.kill();
            return Err(format!("{} {} did not finish in {}s", exe.display(), args.join(" "), timeout.as_secs()));
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    let out = child.wait_with_output().map_err(|e| e.to_string())?;
    let text = format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr)).trim().to_string();
    if out.status.success() { Ok(text) } else { Err(format!("{} {} failed: {text}", exe.display(), args.join(" "))) }
}

pub fn logs(id: &str) -> Value {
    let view = managed_view(id);
    let lines: Vec<String> = with_running(|all| all.get(id).map(|m| m.log.lock().unwrap().iter().cloned().collect()).unwrap_or_default());
    json!({ "managed": view.is_some(), "exit": view.and_then(|v| v.exit), "lines": lines })
}

// ── the "works" test ────────────────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TestResult {
    /// The model row (file path, or "ollama:<name>").
    pub model: String,
    pub engine_kind: String,
    pub engine_label: String,
    /// The id the engine was asked for.
    pub served: String,
    pub ok: bool,
    pub at: String,
    pub seconds: f64,
    pub reply: Option<String>,
    pub tokens_per_s: Option<f64>,
    pub prompt_per_s: Option<f64>,
    /// Speed worked out from the whole call (includes loading), not from the engine's timings.
    pub approx: bool,
    pub error: Option<String>,
}

pub const TEST_PROMPT: &str = "Reply with one short sentence that says you are ready.";

/// Reads one chat completion response into a test result.
pub fn read_completion(status: u16, body: &[u8], seconds: f64) -> (bool, Option<String>, Option<f64>, Option<f64>, bool, Option<String>) {
    let v: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
    if status != 200 {
        let msg = v["error"]["message"].as_str().or_else(|| v["error"].as_str()).map(str::to_string)
            .unwrap_or_else(|| String::from_utf8_lossy(body).chars().take(300).collect());
        return (false, None, None, None, false, Some(format!("HTTP {status}: {msg}")));
    }
    let msg = &v["choices"][0]["message"];
    let content = msg["content"].as_str().unwrap_or("").trim().to_string();
    let thinking = msg["reasoning_content"].as_str().or_else(|| msg["reasoning"].as_str()).unwrap_or("").trim().to_string();
    if v["choices"].as_array().is_none_or(|c| c.is_empty()) {
        return (false, None, None, None, false, Some("the reply had no choices".into()));
    }
    let reply = if !content.is_empty() { Some(content) } else if !thinking.is_empty() { Some(format!("(thinking) {}", thinking.chars().take(160).collect::<String>())) } else { None };
    let timed = v["timings"]["predicted_per_second"].as_f64();
    let prompt = v["timings"]["prompt_per_second"].as_f64();
    let (tps, approx) = match timed {
        Some(t) => (Some(t), false),
        None => (v["usage"]["completion_tokens"].as_f64().filter(|_| seconds > 0.0).map(|n| n / seconds), true),
    };
    if reply.is_none() {
        return (false, None, tps, prompt, approx, Some("the model answered with nothing".into()));
    }
    (true, reply, tps, prompt, approx, None)
}

/// Ollama's /api/chat answer: durations are in nanoseconds.
pub fn read_ollama_chat(status: u16, body: &[u8]) -> (bool, Option<String>, Option<f64>, Option<f64>, bool, Option<String>) {
    let v: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
    if status != 200 {
        let msg = v["error"].as_str().map(str::to_string).unwrap_or_else(|| String::from_utf8_lossy(body).chars().take(300).collect());
        return (false, None, None, None, false, Some(format!("HTTP {status}: {msg}")));
    }
    let rate = |n: &str, d: &str| match (v[n].as_f64(), v[d].as_f64()) { (Some(n), Some(d)) if d > 0.0 => Some(n / (d / 1e9)), _ => None };
    let content = v["message"]["content"].as_str().unwrap_or("").trim().to_string();
    let thinking = v["message"]["thinking"].as_str().unwrap_or("").trim().to_string();
    let reply = if !content.is_empty() { Some(content) } else if !thinking.is_empty() { Some(format!("(thinking) {}", thinking.chars().take(160).collect::<String>())) } else { None };
    let (tps, pps) = (rate("eval_count", "eval_duration"), rate("prompt_eval_count", "prompt_eval_duration"));
    match reply {
        Some(r) => (true, Some(r), tps, pps, false, None),
        None => (false, None, tps, pps, false, Some("the model answered with nothing".into())),
    }
}

pub fn test(engine_id: &str, served: &str, model_row: &str) -> Result<TestResult, String> {
    let (engine, url) = running_engine(engine_id)?;
    let ollama = engine.kind == "ollama";
    // Ollama's own chat API reports generation timings; its OpenAI endpoint does not.
    let (path, body) = if ollama {
        ("/api/chat", json!({
            "model": served, "stream": false,
            "messages": [{ "role": "user", "content": TEST_PROMPT }],
            "options": { "num_predict": 64, "temperature": 0 },
        }))
    } else {
        ("/v1/chat/completions", json!({
            "model": served,
            "messages": [{ "role": "user", "content": TEST_PROMPT }],
            "max_tokens": 64, "temperature": 0, "stream": false,
        }))
    };
    let start = Instant::now();
    let r = local_http::request(&url, "POST", path, Some(&serde_json::to_vec(&body).unwrap()), Duration::from_secs(300));
    let seconds = start.elapsed().as_secs_f64();
    let (ok, reply, tps, pps, approx, error) = match r {
        Ok(resp) if ollama => read_ollama_chat(resp.status, &resp.body),
        Ok(resp) => read_completion(resp.status, &resp.body, seconds),
        Err(e) => (false, None, None, None, false, Some(e)),
    };
    let result = TestResult {
        model: model_row.to_string(), engine_kind: engine.kind.to_string(), engine_label: engine.label.clone(),
        served: served.to_string(), ok, at: chrono::Utc::now().to_rfc3339(), seconds: (seconds * 10.0).round() / 10.0,
        reply, tokens_per_s: tps.map(|t| (t * 10.0).round() / 10.0), prompt_per_s: pps.map(|t| t.round()), approx, error,
    };
    local_engines::remember_test(&result)?;
    Ok(result)
}

// ── telemetry ───────────────────────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Gpu {
    pub name: String,
    pub mem_used_mb: Option<f64>,
    pub mem_total_mb: Option<f64>,
    pub util: Option<f64>,
    pub temp_c: Option<f64>,
    pub power_w: Option<f64>,
    pub power_limit_w: Option<f64>,
}

pub fn parse_nvidia_smi(text: &str) -> Vec<Gpu> {
    text.lines().filter(|l| !l.trim().is_empty()).filter_map(|l| {
        let f: Vec<&str> = l.split(',').map(str::trim).collect();
        if f.len() < 7 { return None; }
        let n = |s: &str| s.parse::<f64>().ok();
        Some(Gpu { name: f[0].to_string(), mem_used_mb: n(f[1]), mem_total_mb: n(f[2]), util: n(f[3]), temp_c: n(f[4]), power_w: n(f[5]), power_limit_w: n(f[6]) })
    }).collect()
}

/// Prometheus text from llama-server's /metrics -> the few numbers the strip shows.
pub fn parse_metrics(text: &str) -> Value {
    let mut out = serde_json::Map::new();
    for line in text.lines().filter(|l| !l.starts_with('#')) {
        let mut parts = line.split_whitespace();
        let (Some(name), Some(value)) = (parts.next(), parts.next()) else { continue };
        let key = match name.trim_start_matches("llamacpp:") {
            "predicted_tokens_seconds" => "tokens_per_s",
            "prompt_tokens_seconds" => "prompt_per_s",
            "requests_processing" => "busy",
            "requests_deferred" => "waiting",
            "kv_cache_usage_ratio" => "kv_used",
            "tokens_predicted_total" => "tokens_total",
            _ => continue,
        };
        if let Ok(v) = value.parse::<f64>() {
            out.insert(key.into(), json!(v));
        }
    }
    Value::Object(out)
}

static NVIDIA: Mutex<Option<Option<PathBuf>>> = Mutex::new(None);

pub(crate) fn nvidia_smi_path() -> Option<PathBuf> {
    nvidia_smi()
}

fn nvidia_smi() -> Option<PathBuf> {
    NVIDIA.lock().unwrap().get_or_insert_with(|| {
        let mut c: Vec<PathBuf> = std::env::var_os("PATH").map(|p| std::env::split_paths(&p).map(|d| d.join(if cfg!(windows) { "nvidia-smi.exe" } else { "nvidia-smi" })).collect()).unwrap_or_default();
        if let Some(root) = std::env::var_os("SystemRoot") {
            c.push(PathBuf::from(root).join("System32").join("nvidia-smi.exe"));
        }
        c.into_iter().find(|p| p.is_file())
    }).clone()
}

fn gpus() -> Vec<Gpu> {
    let Some(exe) = nvidia_smi() else { return vec![] };
    run_tool(&exe, &["--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw,power.limit", "--format=csv,noheader,nounits"], Duration::from_secs(4))
        .map(|t| parse_nvidia_smi(&t)).unwrap_or_default()
}

/// Name and memory of each graphics card, for the hardware summary.
#[cfg(not(windows))]
pub(crate) fn gpu_facts() -> Vec<Value> {
    let Some(exe) = nvidia_smi() else { return vec![] };
    run_tool(&exe, &["--query-gpu=name,driver_version,memory.total,memory.used", "--format=csv,noheader,nounits"], Duration::from_secs(4))
        .unwrap_or_default().lines().filter_map(|line| {
            let parts: Vec<&str> = line.split(',').map(str::trim).collect();
            let mib = |n: usize| parts.get(n).and_then(|v| v.parse::<u64>().ok()).map(|v| v * 1024 * 1024);
            (parts.len() >= 4).then(|| json!({"name": parts[0], "driver_version": parts[1], "dedicated_bytes": mib(2), "used_bytes": mib(3)}))
        }).collect()
}

#[cfg(windows)]
fn memory() -> Option<(f64, f64)> {
    use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
    let mut m: MEMORYSTATUSEX = unsafe { std::mem::zeroed() };
    m.dwLength = std::mem::size_of::<MEMORYSTATUSEX>() as u32;
    if unsafe { GlobalMemoryStatusEx(&mut m) } == 0 { return None; }
    Some(((m.ullTotalPhys - m.ullAvailPhys) as f64 / 1e9, m.ullTotalPhys as f64 / 1e9))
}

#[cfg(not(windows))]
fn memory() -> Option<(f64, f64)> {
    let text = std::fs::read_to_string("/proc/meminfo").ok()?;
    let kb = |k: &str| text.lines().find(|l| l.starts_with(k))?.split_whitespace().nth(1)?.parse::<f64>().ok();
    let (total, avail) = (kb("MemTotal:")?, kb("MemAvailable:")?);
    Some(((total - avail) / 1e6, total / 1e6))
}

static CPU_LAST: Mutex<Option<(u64, u64)>> = Mutex::new(None);

#[cfg(windows)]
fn cpu_times() -> Option<(u64, u64)> {
    use windows_sys::Win32::Foundation::FILETIME;
    use windows_sys::Win32::System::Threading::GetSystemTimes;
    let (mut idle, mut kernel, mut user): (FILETIME, FILETIME, FILETIME) = unsafe { std::mem::zeroed() };
    if unsafe { GetSystemTimes(&mut idle, &mut kernel, &mut user) } == 0 { return None; }
    let v = |f: FILETIME| ((f.dwHighDateTime as u64) << 32) | f.dwLowDateTime as u64;
    Some((v(idle), v(kernel) + v(user)))
}

#[cfg(not(windows))]
fn cpu_times() -> Option<(u64, u64)> {
    let text = std::fs::read_to_string("/proc/stat").ok()?;
    let nums: Vec<u64> = text.lines().next()?.split_whitespace().skip(1).filter_map(|n| n.parse().ok()).collect();
    Some((nums.get(3)? + nums.get(4).unwrap_or(&0), nums.iter().sum()))
}

fn cpu_load() -> Option<f64> {
    let now = cpu_times()?;
    let mut last = CPU_LAST.lock().unwrap();
    let prev = last.replace(now)?;
    let (idle, total) = (now.0.saturating_sub(prev.0), now.1.saturating_sub(prev.1));
    (total > 0).then(|| ((1.0 - idle as f64 / total as f64) * 100.0).clamp(0.0, 100.0).round())
}

pub fn telemetry() -> Value {
    let running: Vec<(String, String)> = with_running(|all| {
        all.iter_mut().filter_map(|(id, m)| {
            if matches!(m.child.try_wait(), Ok(None)) { Some((id.clone(), m.url.clone())) } else { None }
        }).collect()
    });
    let engines: Vec<Value> = std::thread::scope(|s| {
        let handles: Vec<_> = running.iter().map(|(id, url)| s.spawn(move || {
            let metrics = local_http::get(url, "/metrics", Duration::from_millis(700)).ok().filter(|r| r.status == 200)
                .map(|r| parse_metrics(&String::from_utf8_lossy(&r.body))).unwrap_or(Value::Null);
            json!({ "id": id, "url": url, "metrics": metrics })
        })).collect();
        handles.into_iter().filter_map(|h| h.join().ok()).collect()
    });
    let mem = memory();
    json!({
        "gpus": gpus(),
        "ram_used_gb": mem.map(|m| (m.0 * 10.0).round() / 10.0),
        "ram_total_gb": mem.map(|m| (m.1 * 10.0).round() / 10.0),
        "cpu": cpu_load(),
        "engines": engines,
        "at": chrono::Utc::now().to_rfc3339(),
    })
}

// ── commands ────────────────────────────────────────────────────────────────

#[tauri::command(async)]
pub fn local_engine_start(window: tauri::WebviewWindow, id: String, profile: Option<LaunchProfile>) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    start(&id, profile)?;
    local_engines::snapshot()
}

#[tauri::command(async)]
pub fn local_engine_stop(window: tauri::WebviewWindow, id: String) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    stop(&id)?;
    local_engines::snapshot()
}

#[tauri::command(async)]
pub fn local_engine_logs(window: tauri::WebviewWindow, id: String) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    Ok(logs(&id))
}

#[tauri::command(async)]
pub fn local_model_test(window: tauri::WebviewWindow, engine: String, served: String, model: String) -> Result<TestResult, String> {
    crate::runtime::main_window(&window)?;
    test(&engine, &served, &model)
}

#[tauri::command(async)]
pub fn local_telemetry(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    Ok(telemetry())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extra_arguments_split_like_a_shell_and_cannot_move_the_server() {
        assert_eq!(extra_args("--flash-attn on  -ctk q8_0 --override-kv \"a=b c\" ''").unwrap(), vec!["--flash-attn", "on", "-ctk", "q8_0", "--override-kv", "a=b c", ""]);
        assert!(extra_args("--host 0.0.0.0").is_err());
        assert!(extra_args("--port=9000").is_err());
        assert!(extra_args("-m other.gguf").is_err());
        assert!(extra_args("\"open").is_err());
        assert_eq!(extra_args("").unwrap(), Vec::<String>::new());
    }

    #[test]
    fn llama_server_always_listens_on_loopback_with_metrics() {
        let p = LaunchProfile { model: "C:/m/Qwen3.6-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf".into(), ctx: 32768, ngl: 999, port: 0, extra: "--jinja".into(), mmproj: None, opts: Default::default() };
        let alias = alias_for(&p.model);
        assert_eq!(alias, "Qwen3.6-35B-A3B-UD-Q4_K_XL");
        let args = llama_server_args(&p, 8101, &alias).unwrap();
        let joined = args.join(" ");
        assert!(joined.contains("--host 127.0.0.1 --port 8101"));
        assert!(joined.contains("--metrics") && joined.contains("-c 32768") && joined.contains("-ngl 999") && joined.ends_with("--jinja"));
    }

    #[test]
    fn completion_replies_become_test_results() {
        let timed = br#"{"choices":[{"message":{"content":" Ready. "}}],"timings":{"predicted_per_second":74.2,"prompt_per_second":900.1}}"#;
        assert_eq!(read_completion(200, timed, 2.0), (true, Some("Ready.".into()), Some(74.2), Some(900.1), false, None));
        let usage = br#"{"choices":[{"message":{"content":"","reasoning_content":"The user wants"}}],"usage":{"completion_tokens":40}}"#;
        let (ok, reply, tps, _, approx, _) = read_completion(200, usage, 4.0);
        assert!(ok && approx);
        assert_eq!(reply.as_deref(), Some("(thinking) The user wants"));
        assert_eq!(tps, Some(10.0));
        let err = br#"{"error":{"message":"model not found"}}"#;
        assert_eq!(read_completion(404, err, 0.1).5.as_deref(), Some("HTTP 404: model not found"));
        assert!(!read_completion(200, br#"{"choices":[]}"#, 1.0).0);
        let ollama = br#"{"message":{"content":"Ready."},"eval_count":20,"eval_duration":250000000,"prompt_eval_count":30,"prompt_eval_duration":50000000}"#;
        assert_eq!(read_ollama_chat(200, ollama), (true, Some("Ready.".into()), Some(80.0), Some(600.0), false, None));
        assert_eq!(read_ollama_chat(404, br#"{"error":"model 'x' not found"}"#).5.as_deref(), Some("HTTP 404: model 'x' not found"));
        assert!(!read_completion(200, br#"{"choices":[{"message":{"content":""}}]}"#, 1.0).0);
    }

    #[test]
    fn telemetry_parsers() {
        let g = parse_nvidia_smi("NVIDIA GeForce RTX 3060, 30, 12288, 0, 35.50, 12.25, 170.00\n");
        assert_eq!(g[0].name, "NVIDIA GeForce RTX 3060");
        assert_eq!((g[0].mem_total_mb, g[0].temp_c, g[0].power_limit_w), (Some(12288.0), Some(35.5), Some(170.0)));
        assert_eq!(parse_nvidia_smi("GPU, [N/A], 8192, [N/A], 40, [N/A], [N/A]")[0].mem_used_mb, None);
        let m = parse_metrics("# HELP x\nllamacpp:prompt_tokens_seconds 812.5\nllamacpp:predicted_tokens_seconds 74.1\nllamacpp:requests_processing 1\nother 3\n");
        assert_eq!(m, json!({ "prompt_per_s": 812.5, "tokens_per_s": 74.1, "busy": 1.0 }));
    }

    #[test]
    fn a_free_port_is_free() {
        let p = free_port(18100).unwrap();
        assert!(std::net::TcpListener::bind(("127.0.0.1", p)).is_ok());
    }
}

#[cfg(test)]
mod this_pc {
    /// Starts real engines on this PC, tests a model in each, reads telemetry, stops them.
    /// `cargo test --lib local_run::this_pc -- --ignored --nocapture --test-threads=1`
    /// Settings and results go to BOB_PORTAL_DATA_ROOT (set it to a scratch folder).
    #[test]
    #[ignore]
    fn start_test_stop_on_this_pc() {
        assert!(std::env::var_os("BOB_PORTAL_DATA_ROOT").is_some(), "set BOB_PORTAL_DATA_ROOT to a scratch folder");
        let snap = crate::local_engines::snapshot().unwrap();
        let engines = snap["engines"].as_array().unwrap().clone();
        let models = snap["models"].as_array().unwrap().clone();
        let _ = super::telemetry();
        if let Some(e) = engines.iter().find(|e| e["kind"] == "llamacpp") {
            let id = e["id"].as_str().unwrap();
            let pick = std::env::var("LT_MODEL").ok().and_then(|want| models.iter().find(|m| m["name"].as_str() == Some(want.as_str())).cloned())
                .or_else(|| models.iter().filter(|m| m["role"] == "chat" && m["source"] == "gguf").min_by_key(|m| m["size_bytes"].as_u64()).cloned()).unwrap();
            let path = pick["id"].as_str().unwrap().to_string();
            println!("llama.cpp {id}: starting {path}");
            let profile = super::LaunchProfile { model: path.clone(), ctx: 8192, ngl: 999, port: 0, extra: String::new(), mmproj: None, opts: Default::default() };
            let t0 = std::time::Instant::now();
            super::start(id, Some(profile)).unwrap();
            let url = super::managed_view(id).unwrap().url;
            let up = super::wait_until_up(&url, "/health", Some(id), 180);
            println!("up after {:?}: {up:?}", t0.elapsed());
            let snap = crate::local_engines::snapshot().unwrap();
            let row = snap["models"].as_array().unwrap().iter().find(|m| m["id"] == path.as_str()).unwrap().clone();
            println!("row loaded_in={} runs_in={}", row["loaded_in"], row["runs_in"]);
            let served = row["runs_in"].as_array().unwrap().iter().find(|r| r["engine"] == id).unwrap()["served_as"].as_str().unwrap().to_string();
            let r = super::test(id, &served, &path).unwrap();
            println!("test: {r:?}");
            let tel = super::telemetry();
            println!("telemetry: {tel}");
            let logs = super::logs(id);
            println!("log lines: {}", logs["lines"].as_array().unwrap().len());
            super::stop(id).unwrap();
            assert!(super::managed_view(id).is_none());
            assert!(r.ok, "llama.cpp test failed");
        }
        if let Some(e) = engines.iter().find(|e| e["kind"] == "ollama" && e["installed"] == true && e["running"] == false) {
            let id = e["id"].as_str().unwrap();
            super::start(id, None).unwrap();
            let pick = models.iter().filter(|m| m["source"] == "ollama" && m["role"] == "chat").min_by_key(|m| m["size_bytes"].as_u64()).unwrap();
            let name = pick["name"].as_str().unwrap();
            let r = super::test(id, name, pick["id"].as_str().unwrap()).unwrap();
            println!("ollama test: {r:?}");
            super::stop(id).unwrap();
            assert!(r.ok, "ollama test failed");
        }
        println!("results file: {:?}", crate::local_engines::load_tests().len());
    }
}
