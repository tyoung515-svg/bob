//! LT6-C: linked engines. A model server set up outside BoB (your own server program or a
//! script) is linked by its start command, port and health path. BoB starts it, watches its
//! health, lists what it serves (so the Bob link can use it), and stops it: its own child by the
//! job, one started elsewhere by the process listening on its port, only when that program lives
//! in the engine's folder, or by the engine's own stop command.
//!
//! "Import from OpenDeck" reads the `const` settings of OpenDeck / Stream Deck toggle plugins
//! (`plugin.js`): the program and arguments given to `spawn`, its `cwd` and environment, the port,
//! the health path and a non-taskkill stop command. Nothing in the plugin is run.

use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct LinkedEngine {
    pub name: String,
    /// The program, a full path.
    pub exe: String,
    pub args: Vec<String>,
    /// Where it runs; the program's folder when empty.
    pub cwd: Option<String>,
    /// It listens on 127.0.0.1:port.
    pub port: u16,
    /// Answers 200 when ready ("/health", "/v1/models").
    pub health: String,
    pub env: BTreeMap<String, String>,
    /// Variables taken out of the environment it inherits (PYTHONHOME, ...).
    pub env_remove: Vec<String>,
    /// The engine's own stop command (the same program with these arguments), if it has one.
    pub stop_args: Option<Vec<String>>,
    /// Where it was imported from ("OpenDeck: local.otherengine.toggle").
    pub source: Option<String>,
}

pub fn id_for(name: &str) -> String {
    let slug: String = name.to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() { c } else { '-' }).collect();
    let slug = slug.split('-').filter(|s| !s.is_empty()).collect::<Vec<_>>().join("-");
    format!("linked-{}", if slug.is_empty() { "engine".into() } else { slug.chars().take(40).collect::<String>() })
}

fn env_key(k: &str) -> bool {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$").unwrap()).is_match(k)
}

/// Checks and tidies one linked engine (the settings store calls this on save).
pub fn normalize(mut e: LinkedEngine) -> Result<LinkedEngine, String> {
    e.name = e.name.trim().chars().take(60).collect();
    if e.name.is_empty() {
        return Err("a linked engine needs a name".into());
    }
    e.exe = e.exe.trim().trim_matches('"').to_string();
    if !Path::new(&e.exe).is_absolute() {
        return Err(format!("{}: the program must be a full path", e.name));
    }
    if let Some(cwd) = &e.cwd {
        let cwd = cwd.trim().trim_matches('"').to_string();
        if !cwd.is_empty() && !Path::new(&cwd).is_absolute() {
            return Err(format!("{}: the folder must be a full path", e.name));
        }
        e.cwd = (!cwd.is_empty()).then_some(cwd);
    }
    if e.port == 0 {
        return Err(format!("{}: which port does it listen on?", e.name));
    }
    let health = e.health.trim();
    e.health = if health.is_empty() { "/health".into() } else { health.to_string() };
    if !e.health.starts_with('/') || e.health.len() > 100 || e.health.chars().any(|c| c.is_whitespace() || c.is_control()) {
        return Err(format!("{}: the health check is a path such as /health", e.name));
    }
    for list in std::iter::once(&e.args).chain(e.stop_args.iter()) {
        if list.len() > 64 || list.iter().any(|a| a.len() > 4096 || a.contains('\0')) {
            return Err(format!("{}: too many or too long arguments", e.name));
        }
    }
    if let Some(bad) = e.env.keys().chain(e.env_remove.iter()).find(|k| !env_key(k)) {
        return Err(format!("{}: {bad} is not an environment variable name", e.name));
    }
    if e.env.values().any(|v| v.len() > 4096 || v.contains('\0')) {
        return Err(format!("{}: an environment value is too long", e.name));
    }
    Ok(e)
}

pub fn url(e: &LinkedEngine) -> String {
    format!("http://127.0.0.1:{}", e.port)
}

pub fn cwd(e: &LinkedEngine) -> Option<PathBuf> {
    e.cwd.as_ref().map(PathBuf::from).or_else(|| Path::new(&e.exe).parent().map(Path::to_path_buf))
}

/// Folders a program serving this engine's port may live in: its folder and the program's.
fn own_roots(e: &LinkedEngine) -> Vec<String> {
    let mut roots: Vec<String> = Vec::new();
    for p in [e.cwd.as_ref().map(PathBuf::from), Path::new(&e.exe).parent().map(Path::to_path_buf)].into_iter().flatten() {
        let s = p.to_string_lossy().replace('/', "\\").trim_end_matches('\\').to_lowercase();
        // Never a drive root or a profile root: too wide to tell the engine apart.
        if s.matches('\\').count() >= 3 && !roots.contains(&s) {
            roots.push(s);
        }
    }
    roots
}

pub fn inside(path: &str, roots: &[String]) -> bool {
    let p = path.replace('/', "\\").to_lowercase();
    roots.iter().any(|r| p.starts_with(&format!("{r}\\")))
}

// ── stopping one BoB did not start ──────────────────────────────────────────

/// `netstat -ano -p TCP`: the process listening on 127.0.0.1 (or all addresses) at this port.
pub fn listener_pid(netstat: &str, port: u16) -> Option<u32> {
    netstat.lines().find_map(|l| {
        let f: Vec<&str> = l.split_whitespace().collect();
        if f.len() < 5 || !f[0].eq_ignore_ascii_case("TCP") || f[3] != "LISTENING" {
            return None;
        }
        let (host, p) = f[1].rsplit_once(':')?;
        (p.parse::<u16>().ok()? == port && matches!(host, "127.0.0.1" | "0.0.0.0" | "[::]" | "[::1]")).then(|| f[4].parse().ok()).flatten()
    })
}

#[cfg(windows)]
fn image_path(pid: u32) -> Option<String> {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::Threading::{OpenProcess, QueryFullProcessImageNameW, PROCESS_QUERY_LIMITED_INFORMATION};
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h.is_null() {
            return None;
        }
        let mut buf = vec![0u16; 1024];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut len);
        CloseHandle(h);
        (ok != 0).then(|| String::from_utf16_lossy(&buf[..len as usize]))
    }
}
#[cfg(not(windows))]
fn image_path(_pid: u32) -> Option<String> {
    None
}

fn system32(exe: &str) -> PathBuf {
    PathBuf::from(std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into())).join("System32").join(exe)
}

fn quiet(cmd: &mut std::process::Command) -> &mut std::process::Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    cmd
}

/// Stop a linked engine that BoB did not start.
pub fn stop_outside(e: &LinkedEngine) -> Result<(), String> {
    if let Some(stop) = &e.stop_args {
        let mut cmd = std::process::Command::new(&e.exe);
        cmd.args(stop).stdin(std::process::Stdio::null());
        if let Some(dir) = cwd(e) { cmd.current_dir(dir); }
        for k in &e.env_remove { cmd.env_remove(k); }
        cmd.envs(&e.env);
        let out = quiet(&mut cmd).output().map_err(|e2| format!("cannot run the stop command of {}: {e2}", e.name))?;
        if !out.status.success() {
            return Err(format!("{}'s stop command failed: {}", e.name, String::from_utf8_lossy(&out.stderr).trim().chars().take(300).collect::<String>()));
        }
        return Ok(());
    }
    let out = quiet(std::process::Command::new(system32("netstat.exe")).args(["-ano", "-p", "TCP"])).output()
        .map_err(|e2| format!("cannot run netstat: {e2}"))?;
    let pid = listener_pid(&String::from_utf8_lossy(&out.stdout), e.port).ok_or_else(|| format!("nothing is listening on port {}", e.port))?;
    let image = image_path(pid).ok_or_else(|| format!("cannot tell which program listens on port {}", e.port))?;
    let roots = own_roots(e);
    if !inside(&image, &roots) {
        return Err(format!("port {} is served by {image}, which is not in {}'s folder; BoB leaves it alone", e.port, e.name));
    }
    let out = quiet(std::process::Command::new(system32("taskkill.exe")).args(["/T", "/F", "/PID", &pid.to_string()])).output()
        .map_err(|e2| format!("cannot run taskkill: {e2}"))?;
    if !out.status.success() {
        return Err(format!("taskkill failed: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    Ok(())
}

// ── OpenDeck / Stream Deck import ───────────────────────────────────────────

#[derive(Debug, Clone, PartialEq)]
enum V {
    Str(String),
    Num(f64),
    List(Vec<V>),
    Env(BTreeMap<String, String>),
}

impl V {
    fn str(&self) -> Option<String> {
        match self {
            V::Str(s) => Some(s.clone()),
            V::Num(n) => Some(if n.fract() == 0.0 { format!("{}", *n as i64) } else { n.to_string() }),
            _ => None,
        }
    }
}

struct P<'a> {
    s: &'a [u8],
    i: usize,
    vars: &'a BTreeMap<String, V>,
}

impl P<'_> {
    fn ws(&mut self) {
        while self.i < self.s.len() && (self.s[self.i] as char).is_whitespace() {
            self.i += 1;
        }
    }
    fn eat(&mut self, c: u8) -> bool {
        self.ws();
        if self.s.get(self.i) == Some(&c) { self.i += 1; true } else { false }
    }
    fn ident(&mut self) -> Option<String> {
        self.ws();
        let start = self.i;
        while self.i < self.s.len() && (self.s[self.i].is_ascii_alphanumeric() || self.s[self.i] == b'_' || self.s[self.i] == b'$') {
            self.i += 1;
        }
        (self.i > start).then(|| String::from_utf8_lossy(&self.s[start..self.i]).into_owned())
    }
    fn string(&mut self, q: u8) -> Option<String> {
        let mut out = Vec::new();
        self.i += 1;
        while self.i < self.s.len() {
            let c = self.s[self.i];
            self.i += 1;
            if c == q { return String::from_utf8(out).ok(); }
            if c == b'\\' {
                let n = *self.s.get(self.i)?;
                self.i += 1;
                out.push(match n { b'n' => b'\n', b't' => b'\t', other => other });
            } else {
                out.push(c);
            }
        }
        None
    }
    fn items(&mut self, close: u8) -> Option<Vec<V>> {
        let mut out = Vec::new();
        if self.eat(close) { return Some(out); }
        loop {
            out.push(self.expr()?);
            if self.eat(close) { return Some(out); }
            if !self.eat(b',') { return None; }
            if self.eat(close) { return Some(out); }
        }
    }
    fn expr(&mut self) -> Option<V> {
        self.ws();
        let c = *self.s.get(self.i)?;
        let v = match c {
            b'"' | b'\'' => V::Str(self.string(c)?),
            b'[' => { self.i += 1; V::List(self.items(b']')?) }
            b'{' => {
                self.i += 1;
                let mut env = BTreeMap::new();
                loop {
                    if self.eat(b'}') { break; }
                    if self.eat(b'.') {
                        // ...process.env
                        if !(self.eat(b'.') && self.eat(b'.')) { return None; }
                        if self.ident()? != "process" || !self.eat(b'.') || self.ident()? != "env" { return None; }
                    } else {
                        let k = if matches!(self.s.get(self.i), Some(b'"' | b'\'')) { let q = self.s[self.i]; self.string(q)? } else { self.ident()? };
                        if !self.eat(b':') { return None; }
                        env.insert(k, self.expr()?.str()?);
                    }
                    if !self.eat(b',') { self.ws(); if !self.eat(b'}') { return None; } break; }
                }
                V::Env(env)
            }
            b'0'..=b'9' => {
                let start = self.i;
                while self.i < self.s.len() && (self.s[self.i].is_ascii_digit() || self.s[self.i] == b'.') { self.i += 1; }
                let n: f64 = std::str::from_utf8(&self.s[start..self.i]).ok()?.parse().ok()?;
                // Simple products such as 3 * 60 * 1000.
                let mut n = n;
                while self.eat(b'*') {
                    match self.expr()? { V::Num(m) => n *= m, _ => return None }
                }
                V::Num(n)
            }
            _ => {
                let id = self.ident()?;
                if id == "path" && self.eat(b'.') {
                    let f = self.ident()?;
                    if !self.eat(b'(') { return None; }
                    let parts = self.items(b')')?;
                    let parts: Vec<String> = parts.iter().map(V::str).collect::<Option<_>>()?;
                    match f.as_str() {
                        "join" | "resolve" => V::Str(parts.iter().map(|p| p.trim_end_matches(['\\', '/']).to_string()).collect::<Vec<_>>().join("\\")),
                        _ => return None,
                    }
                } else {
                    self.vars.get(&id)?.clone()
                }
            }
        };
        Some(v)
    }
}

fn eval(text: &str, vars: &BTreeMap<String, V>) -> Option<V> {
    let mut p = P { s: text.as_bytes(), i: 0, vars };
    let v = p.expr()?;
    p.ws();
    (p.i == text.len()).then_some(v)
}

/// `const NAME = <value>;` lines, in order, that this small reader understands.
fn constants(js: &str) -> BTreeMap<String, V> {
    static R: OnceLock<Regex> = OnceLock::new();
    let re = R.get_or_init(|| Regex::new(r"(?m)^\s*const\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(.+?);\s*(?://.*)?$").unwrap());
    let mut vars = BTreeMap::new();
    for c in re.captures_iter(js) {
        if let Some(v) = eval(c[2].trim(), &vars) {
            vars.insert(c[1].to_string(), v);
        }
    }
    vars
}

fn list_of(v: &V) -> Option<Vec<String>> {
    match v { V::List(items) => items.iter().map(V::str).collect(), _ => None }
}

/// A linked engine from one toggle plugin's `plugin.js`, or why not.
pub fn from_plugin(js: &str, name: &str, source: &str) -> Result<LinkedEngine, String> {
    let vars = constants(js);
    let value = |text: &str| eval(text.trim(), &vars);
    static SPAWN: OnceLock<Regex> = OnceLock::new();
    let spawn = SPAWN.get_or_init(|| Regex::new(r"spawn\(\s*([A-Za-z_$][A-Za-z0-9_$]*|'[^']*'|\x22[^\x22]*\x22)\s*,\s*(\[[^\]]*\]|[A-Za-z_$][A-Za-z0-9_$]*)").unwrap());
    let c = spawn.captures(js).ok_or("it does not start a program")?;
    let exe = value(&c[1]).and_then(|v| v.str()).ok_or("its program is not a fixed path")?;
    let args = value(&c[2]).as_ref().and_then(list_of).ok_or("its arguments are not fixed")?;
    let after = &js[c.get(0).unwrap().end()..];
    let opts = &after[..after.find(')').unwrap_or(after.len()).min(600)];
    let field = |name: &str| -> Option<V> {
        let re = Regex::new(&format!(r"{name}\s*:\s*([A-Za-z_$][A-Za-z0-9_$]*|'[^']*'|\x22[^\x22]*\x22)")).ok()?;
        re.captures(opts).and_then(|m| value(&m[1]))
    };
    let cwd = field("cwd").and_then(|v| v.str());
    let env_name = Regex::new(r"env\s*:\s*([A-Za-z_$][A-Za-z0-9_$]*)").unwrap().captures(opts).map(|m| m[1].to_string());
    let env = env_name.as_ref().and_then(|n| match vars.get(n) { Some(V::Env(e)) => Some(e.clone()), _ => None }).unwrap_or_default();
    let env_remove: Vec<String> = env_name.as_ref().map(|n| {
        Regex::new(&format!(r"delete\s+{}\.([A-Za-z_][A-Za-z0-9_]*)", regex::escape(n))).unwrap()
            .captures_iter(js).map(|m| m[1].to_string()).collect()
    }).unwrap_or_default();
    // The port: a --port argument, else a numeric PORT* constant.
    let port = args.iter().position(|a| a == "--port").and_then(|i| args.get(i + 1)).and_then(|p| p.parse::<u16>().ok())
        .or_else(|| vars.iter().find_map(|(k, v)| match v {
            V::Num(n) if k.to_uppercase().starts_with("PORT") && *n >= 1.0 && *n <= 65535.0 => Some(*n as u16),
            _ => None,
        }))
        .ok_or("it does not say which port it listens on")?;
    let health = Regex::new(r#"path\s*:\s*["'](/[^"']*)["']"#).unwrap().captures(js).map(|m| m[1].to_string()).unwrap_or_else(|| "/health".into());
    // Its own stop command: the same program run with other fixed arguments (not taskkill).
    static EXEC: OnceLock<Regex> = OnceLock::new();
    let exec = EXEC.get_or_init(|| Regex::new(r"execFile\(\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*,\s*(\[[^\]]*\]|[A-Za-z_$][A-Za-z0-9_$]*)").unwrap());
    let stop_args = exec.captures_iter(js).find_map(|m| {
        let prog = value(&m[1])?.str()?;
        (prog == exe).then(|| value(&m[2]).as_ref().and_then(list_of)).flatten()
    });
    normalize(LinkedEngine {
        name: name.to_string(), exe, args, cwd, port, health, env, env_remove, stop_args, source: Some(source.to_string()),
    })
}

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Candidate {
    pub plugin: String,
    pub engine: Option<LinkedEngine>,
    /// Why it cannot be linked, or why BoB does not need it.
    pub note: Option<String>,
    pub linked: bool,
    pub exists: bool,
}

pub fn plugin_dirs() -> Vec<PathBuf> {
    let Some(appdata) = std::env::var_os("APPDATA").map(PathBuf::from) else { return vec![] };
    [appdata.join("opendeck").join("plugins"), appdata.join("Elgato").join("StreamDeck").join("Plugins")]
        .into_iter().filter(|d| d.is_dir()).collect()
}

fn plugin_name(dir: &Path, folder: &str) -> String {
    let manifest = std::fs::read_to_string(dir.join("manifest.json")).ok()
        .and_then(|t| serde_json::from_str::<serde_json::Value>(t.trim_start_matches('\u{feff}')).ok());
    let name = manifest.as_ref().and_then(|m| m["Name"].as_str()).map(str::to_string)
        .unwrap_or_else(|| folder.trim_end_matches(".sdPlugin").to_string());
    name.trim_end_matches(" Toggle").trim_end_matches(" toggle").trim().to_string()
}

/// The toggle plugins that start a model server, as linked engines BoB could use.
pub fn scan(linked: &[LinkedEngine]) -> Vec<Candidate> {
    let mut out = Vec::new();
    for root in plugin_dirs() {
        let Ok(entries) = std::fs::read_dir(&root) else { continue };
        let mut dirs: Vec<PathBuf> = entries.flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect();
        dirs.sort();
        for dir in dirs {
            let folder = dir.file_name().map(|f| f.to_string_lossy().into_owned()).unwrap_or_default();
            let js = dir.join("plugin.js");
            let Ok(meta) = std::fs::metadata(&js) else { continue };
            if meta.len() > 512 * 1024 { continue; }
            let Ok(text) = std::fs::read_to_string(&js) else { continue };
            if !text.contains("spawn(") { continue; }
            let plugin = folder.trim_end_matches(".sdPlugin").to_string();
            let source = format!("OpenDeck: {plugin}");
            match from_plugin(&text, &plugin_name(&dir, &folder), &source) {
                Ok(e) => {
                    let file = Path::new(&e.exe).file_name().map(|f| f.to_string_lossy().to_lowercase()).unwrap_or_default();
                    let note = matches!(file.as_str(), "llama-swap.exe" | "ollama.exe" | "llama-server.exe")
                        .then(|| "BoB finds this engine by itself".to_string());
                    let is_linked = linked.iter().any(|l| l.source.as_deref() == Some(source.as_str()) || (l.exe.eq_ignore_ascii_case(&e.exe) && l.args == e.args));
                    let exists = Path::new(&e.exe).is_file();
                    out.push(Candidate { plugin, engine: Some(e), note, linked: is_linked, exists });
                }
                Err(why) => {
                    // Display and audio toggles are not model servers: only ones that check a server are listed.
                    if !(text.contains("/health") || text.contains("/v1/")) { continue; }
                    out.push(Candidate { plugin, engine: None, note: Some(why.to_string()), linked: false, exists: false });
                }
            }
        }
    }
    out
}

#[tauri::command(async)]
pub fn local_opendeck_scan(window: tauri::WebviewWindow) -> Result<Vec<Candidate>, String> {
    crate::runtime::main_window(&window)?;
    Ok(scan(&crate::local_engines::load_settings().linked_engines))
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOGGLE: &str = r#"// MyEngine Toggle
const { spawn, execFile } = require("child_process");
const ENGINE_DIR = "C:\\Users\\o\\scratch\\MyEngine\\terminal";
const PY_EXE = path.join(ENGINE_DIR, ".venv", "Scripts", "python.exe");
const SERVER_PY = path.join(ENGINE_DIR, "serve", "server.py");
const CONFIG_FILE = path.join(ENGINE_DIR, "engine-local.json");
const START_ARGS = [SERVER_PY, "--engine", "other", "--config", CONFIG_FILE, "--port", "8098"];
const CLI_ENV = { ...process.env, PYTHONUTF8: "1", PYTHONNOUSERSITE: "1" };
delete CLI_ENV.PYTHONHOME;
delete CLI_ENV.PYTHONPATH;
const HOST = "127.0.0.1";
const PORT_NUM = 8098;
const LOAD_GRACE_MS = 2 * 60 * 1000;
function healthUp(cb) {
	const req = http.get({ host: HOST, port: PORT_NUM, path: "/health", timeout: 2000 }, (res) => {});
}
function startServer() {
		const child = spawn(PY_EXE, START_ARGS, {
			cwd: ENGINE_DIR,
			detached: true,
			env: CLI_ENV,
		});
}
function stopServer(done) {
	if (pid) execFile("taskkill", ["/F", "/PID", String(pid), "/T"], () => {});
}
"#;

    const OTHER: &str = r#"
const OTHER_DIR = "C:\\Users\\o\\AppData\\Local\\OtherEngine";
const TERMINAL = path.join(OTHER_DIR, "terminal", "current");
const CLI = path.join(TERMINAL, "otherengine.py");
const PRESET = "Default-64K";
const PY = path.join(TERMINAL, "python", "python.exe");
const START_ARGS = [CLI, "launch", "--preset", PRESET, "--yes", "--no-tui"];
const CLI_ENV = {...process.env, PYTHONUTF8: "1", PYTHONNOUSERSITE: "1"};
const PORT_ENGINE = 8090;
		const child = spawn(PY, START_ARGS, {
			cwd: OTHER_DIR, detached: true, stdio: "ignore", windowsHide: true, env: CLI_ENV,
		});
function stopServer(done) {
	const args = [CLI, "launch", "--stop", "--preset", PRESET];
	execFile(PY, args, { windowsHide: true, timeout: 120000, env: CLI_ENV }, (err, out, stderr) => {});
}
"#;

    #[test]
    fn a_myengine_toggle_becomes_a_linked_engine() {
        let e = from_plugin(TOGGLE, "MyEngine Local", "OpenDeck: local.myengine-local.toggle").unwrap();
        let dir = r"C:\Users\o\scratch\MyEngine\terminal";
        assert_eq!(e.exe, format!(r"{dir}\.venv\Scripts\python.exe"));
        assert_eq!(e.args, vec![format!(r"{dir}\serve\server.py"), "--engine".into(), "other".into(), "--config".into(), format!(r"{dir}\engine-local.json"), "--port".into(), "8098".into()]);
        assert_eq!((e.cwd.as_deref(), e.port, e.health.as_str()), (Some(dir), 8098, "/health"));
        assert_eq!(e.env.get("PYTHONUTF8").map(String::as_str), Some("1"));
        assert_eq!(e.env_remove, vec!["PYTHONHOME", "PYTHONPATH"]);
        assert_eq!(e.stop_args, None, "taskkill is not its own stop command");
        assert_eq!(id_for(&e.name), "linked-myengine-local");
    }

    #[test]
    fn otherengine_keeps_its_own_stop_command() {
        let e = from_plugin(OTHER, "OtherEngine", "OpenDeck: local.otherengine.toggle").unwrap();
        assert!(e.exe.ends_with(r"OtherEngine\terminal\current\python\python.exe"));
        assert_eq!(e.port, 8090);
        assert_eq!(e.args[1..], ["launch", "--preset", "Default-64K", "--yes", "--no-tui"]);
        let stop = e.stop_args.unwrap();
        assert_eq!(stop[1..], ["launch", "--stop", "--preset", "Default-64K"]);
    }

    #[test]
    fn plugins_that_are_not_fixed_are_refused() {
        assert!(from_plugin("const X = 1;", "x", "s").unwrap_err().contains("does not start"));
        assert!(from_plugin("const A = [\"a\"];\nspawn(process.argv[2], A, {});", "x", "s").is_err());
        assert!(from_plugin("const E = \"C:\\\\a\\\\b\\\\c.exe\";\nconst A = [\"x\"];\nspawn(E, A, {});", "x", "s").unwrap_err().contains("port"));
    }

    #[test]
    fn settings_are_checked() {
        let ok = LinkedEngine { name: " Third Engine ".into(), exe: r"C:\a\bin\server.exe".into(), port: 8095, ..Default::default() };
        let n = normalize(ok.clone()).unwrap();
        assert_eq!((n.name.as_str(), n.health.as_str()), ("Third Engine", "/health"));
        assert!(normalize(LinkedEngine { exe: "server.exe".into(), ..ok.clone() }).is_err());
        assert!(normalize(LinkedEngine { port: 0, ..ok.clone() }).is_err());
        assert!(normalize(LinkedEngine { health: "health check".into(), ..ok.clone() }).is_err());
        assert!(normalize(LinkedEngine { env_remove: vec!["A=B".into()], ..ok.clone() }).is_err());
        assert!(normalize(LinkedEngine { name: "  ".into(), ..ok }).is_err());
    }

    #[test]
    fn only_a_program_in_the_engines_folder_is_stopped() {
        let netstat = "\r\n  Proto  Local Address          Foreign Address        State           PID\r\n  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1224\r\n  TCP    127.0.0.1:8098         0.0.0.0:0              LISTENING       4242\r\n  TCP    127.0.0.1:8098         127.0.0.1:51000        ESTABLISHED     4242\r\n";
        assert_eq!(listener_pid(netstat, 8098), Some(4242));
        assert_eq!(listener_pid(netstat, 8097), None);
        let e = LinkedEngine { name: "p".into(), exe: r"C:\Users\o\scratch\MyEngine\terminal\.venv\Scripts\python.exe".into(),
            cwd: Some(r"C:\Users\o\scratch\MyEngine\terminal".into()), port: 8098, ..Default::default() };
        let roots = own_roots(&e);
        assert!(inside(r"C:\Users\o\scratch\MyEngine\terminal\engine\my-engine.exe", &roots));
        assert!(!inside(r"C:\Windows\System32\svchost.exe", &roots));
        assert!(!inside(r"C:\Users\o\scratch\MyEngine\terminal-other\x.exe", &roots));
        let wide = LinkedEngine { exe: r"C:\tool.exe".into(), cwd: Some(r"C:\Users".into()), ..e };
        assert!(own_roots(&wide).is_empty(), "a drive or profile root is too wide to judge by");
    }

    /// Start, watch and stop a stand-in server three ways: BoB's child, a launcher that hands off
    /// and exits, and one started outside BoB. BOB_PORTAL_DATA_ROOT=<scratch> LT_PY=<python.exe>
    /// LT_FAKE=<fake_server.py> cargo test --lib local_linked::tests::this_pc_start -- --ignored --nocapture
    #[test]
    #[ignore]
    fn this_pc_start_watch_stop() {
        use crate::local_engines::{engines_now, load_settings};
        let (py, fake) = (std::env::var("LT_PY").unwrap(), std::env::var("LT_FAKE").unwrap());
        let dir = Path::new(&fake).parent().unwrap().to_string_lossy().into_owned();
        let port = |p: u16| crate::local_run::free_port(p).unwrap();
        let (pa, pb) = (port(18610), port(18640));
        let mk = |name: &str, port: u16, extra: &[&str], stop: Option<Vec<String>>| LinkedEngine {
            name: name.into(), exe: py.clone(), args: std::iter::once(fake.clone()).chain(std::iter::once(port.to_string())).chain(extra.iter().map(|s| s.to_string())).collect(),
            cwd: Some(dir.clone()), port, health: "/health".into(), env: [("LT_FAKE".to_string(), "yes".to_string())].into(),
            env_remove: vec!["PYTHONHOME".into()], stop_args: stop, source: Some("test".into()),
        };
        let mut s = load_settings();
        s.linked_engines = vec![
            mk("Fake Direct", pa, &[], None),
            mk("Fake Launcher", pb, &["--launch"], Some(vec![fake.clone(), pb.to_string(), "--stop".into()])),
        ];
        crate::local_engines::save_settings_for_test(&s).unwrap();
        let state = |id: &str| { let e = engines_now().unwrap().into_iter().find(|e| e.id == id).unwrap(); (e.running, e.managed, e.served.clone(), e.exit.clone()) };
        let up = |p: u16| crate::local_http::get(&format!("http://127.0.0.1:{p}"), "/health", std::time::Duration::from_millis(500)).is_ok();
        let wait = |p: u16, want: bool| { for _ in 0..40 { if up(p) == want { return true; } std::thread::sleep(std::time::Duration::from_millis(250)); } false };

        // 1. BoB's own child.
        crate::local_run::start("linked-fake-direct", None).unwrap();
        assert!(wait(pa, true));
        let (running, managed, served, exit) = state("linked-fake-direct");
        println!("direct: running {running} managed {managed} served {served:?} exit {exit:?}");
        assert!(running && managed && served == vec!["fake-linked-model"]);
        assert!(crate::local_run::logs("linked-fake-direct")["lines"].as_array().unwrap().iter().any(|l| l.as_str().unwrap().contains("env yes -")), "env set and PYTHONHOME removed");
        crate::local_run::stop("linked-fake-direct").unwrap();
        assert!(wait(pa, false), "stopped");

        // 2. A launcher that starts the server and exits 0.
        crate::local_run::start("linked-fake-launcher", None).unwrap();
        assert!(wait(pb, true));
        std::thread::sleep(std::time::Duration::from_millis(500));
        let (running, managed, _, exit) = state("linked-fake-launcher");
        println!("launcher: running {running} managed {managed} exit {exit:?}");
        assert!(running && managed && exit.is_none(), "a clean hand-off is not a stop");
        crate::local_run::stop("linked-fake-launcher").unwrap();
        assert!(wait(pb, false), "the handed-off server stopped too");

        // 3. Started outside BoB: stopped by the program on its port (python.exe is in the engine's program folder).
        let mut outside = std::process::Command::new(&py).args([&fake, &pa.to_string()]).stdout(std::process::Stdio::null()).spawn().unwrap();
        assert!(wait(pa, true));
        let (running, managed, _, _) = state("linked-fake-direct");
        println!("outside: running {running} managed {managed}");
        assert!(running && !managed);
        crate::local_run::stop("linked-fake-direct").unwrap();
        assert!(wait(pa, false));
        let _ = outside.wait();
        println!("all three stopped");
    }

    /// `cargo test --lib local_linked::tests::this_pc -- --ignored --nocapture`: this PC's plugins.
    #[test]
    #[ignore]
    fn this_pc_opendeck() {
        for c in scan(&[]) {
            println!("{} exists={} note={:?}", c.plugin, c.exists, c.note);
            if let Some(e) = c.engine {
                println!("   {} :{} {} | {} {:?} cwd={:?} stop={:?} env={:?} rm={:?}", e.name, e.port, e.health, e.exe, e.args, e.cwd, e.stop_args, e.env, e.env_remove);
            }
        }
    }
}
