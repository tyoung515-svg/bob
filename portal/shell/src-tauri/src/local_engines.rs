//! The Local tab: model engines on this PC (Ollama, LM Studio, llama.cpp, llama-swap, any
//! OpenAI-compatible server on loopback) and the models on disk they can run.
//!
//! Everything here runs on the Windows side of the app, where the GPU and the engines are.
//! The WSL runtime never scans this PC's disks; it reaches running engines through the
//! relay (LT3). Design: runs\v0992\LT0-DESIGN.md.

use crate::local_gguf::{self, GgufInfo};
use crate::local_http;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime};

const PROBE: Duration = Duration::from_millis(900);
const MAX_DEPTH: usize = 8;
const MAX_FILES: usize = 20_000;

// ── settings ────────────────────────────────────────────────────────────────

#[derive(Debug, Default, Clone, Serialize, Deserialize, PartialEq)]
pub struct CustomServer {
    pub name: String,
    pub url: String,
}

/// What the owner changed in the Local tab. Stored as `local.json` beside the app's other
/// stores. Everything else is found on disk each time.
#[derive(Debug, Default, Clone, Serialize, Deserialize, PartialEq)]
pub struct LocalSettings {
    #[serde(default)]
    pub model_folders: Vec<String>,
    #[serde(default)]
    pub engine_folders: Vec<String>,
    #[serde(default)]
    pub custom_servers: Vec<CustomServer>,
    /// Folders found by default that the owner asked not to scan.
    #[serde(default)]
    pub hidden_folders: Vec<String>,
    /// The last launch settings per llama.cpp engine (LT2).
    #[serde(default)]
    pub profiles: BTreeMap<String, LaunchProfile>,
    /// The owner lets Bob's runtime use the engines on this PC (LT3).
    #[serde(default)]
    pub link_enabled: bool,
    /// The model Bob uses by default through the link.
    #[serde(default)]
    pub link_model: Option<String>,
    /// Engines set up outside BoB, started by their own command (LT6-C).
    #[serde(default)]
    pub linked_engines: Vec<crate::local_linked::LinkedEngine>,
}

/// How BoB starts llama-server for one model.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct LaunchProfile {
    pub model: String,
    pub ctx: u32,
    /// Layers on the GPU (999 = all).
    pub ngl: i32,
    /// 0 = the first free port from 8100.
    #[serde(default)]
    pub port: u16,
    #[serde(default)]
    pub extra: String,
    #[serde(default)]
    pub mmproj: Option<String>,
    /// LT6-B: the common llama-server settings as fields; "extra" stays for the rest.
    #[serde(default)]
    pub opts: LaunchOptions,
}

/// llama-server settings with their own fields. None = llama-server's default.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct LaunchOptions {
    /// "on", "off" or "auto".
    pub flash_attn: Option<String>,
    /// KV cache types: f16, bf16, q8_0, q5_1, q5_0, q4_1, q4_0, iq4_nl.
    pub cache_k: Option<String>,
    pub cache_v: Option<String>,
    pub threads: Option<u32>,
    pub batch: Option<u32>,
    pub ubatch: Option<u32>,
    /// Requests served at once (each gets ctx / parallel).
    pub parallel: Option<u32>,
    /// MoE: keep the expert weights of the first N layers on the CPU.
    pub n_cpu_moe: Option<u32>,
    pub mlock: bool,
    pub no_mmap: bool,
    /// The model's own chat template (needed for tool calls). None = on.
    pub jinja: Option<bool>,
    /// -1 = unlimited thinking, 0 = off.
    pub reasoning_budget: Option<i32>,
    /// Default sampling for requests that do not set their own.
    pub temp: Option<f32>,
    pub top_p: Option<f32>,
    pub top_k: Option<u32>,
    pub min_p: Option<f32>,
    pub repeat_penalty: Option<f32>,
    pub presence_penalty: Option<f32>,
}

pub const CACHE_TYPES: &[&str] = &["f16", "bf16", "f32", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"];

impl LaunchOptions {
    /// The llama-server arguments for these settings. Refuses values llama-server would not take.
    pub fn args(&self) -> Result<Vec<String>, String> {
        let mut a: Vec<String> = Vec::new();
        let mut push = |flag: &str, v: String| { a.push(flag.to_string()); a.push(v); };
        if let Some(v) = &self.flash_attn {
            if !matches!(v.as_str(), "on" | "off" | "auto") { return Err("flash attention is on, off or auto".into()); }
            push("--flash-attn", v.clone());
        }
        for (flag, v) in [("--cache-type-k", &self.cache_k), ("--cache-type-v", &self.cache_v)] {
            if let Some(v) = v {
                if !CACHE_TYPES.contains(&v.as_str()) { return Err(format!("{v} is not a KV cache type ({})", CACHE_TYPES.join(", "))); }
                push(flag, v.clone());
            }
        }
        for (flag, v, max) in [("--threads", self.threads, 1024), ("--batch-size", self.batch, 1 << 20), ("--ubatch-size", self.ubatch, 1 << 20),
                               ("--parallel", self.parallel, 256), ("--n-cpu-moe", self.n_cpu_moe, 1024)] {
            if let Some(v) = v {
                if v == 0 && flag != "--n-cpu-moe" || v > max { return Err(format!("{flag} {v} is out of range")); }
                push(flag, v.to_string());
            }
        }
        if let Some(v) = self.reasoning_budget {
            if v < -1 { return Err("the reasoning budget is -1 (unlimited), 0 (off) or more".into()); }
            push("--reasoning-budget", v.to_string());
        }
        for (flag, v, lo, hi) in [("--temp", self.temp, 0.0, 5.0), ("--top-p", self.top_p, 0.0, 1.0), ("--min-p", self.min_p, 0.0, 1.0),
                                  ("--repeat-penalty", self.repeat_penalty, 0.0, 5.0), ("--presence-penalty", self.presence_penalty, -2.0, 2.0)] {
            if let Some(v) = v {
                if !v.is_finite() || v < lo || v > hi { return Err(format!("{flag} {v} is out of range ({lo} to {hi})")); }
                push(flag, format!("{}", (v * 1000.0).round() / 1000.0));
            }
        }
        if let Some(v) = self.top_k {
            if v > 100_000 { return Err(format!("--top-k {v} is out of range")); }
            push("--top-k", v.to_string());
        }
        if self.mlock { a.push("--mlock".into()); }
        if self.no_mmap { a.push("--no-mmap".into()); }
        a.push(if self.jinja == Some(false) { "--no-jinja".into() } else { "--jinja".into() });
        Ok(a)
    }
}

fn save_settings_file(settings: &LocalSettings) -> Result<(), String> {
    write_json(&settings_path()?, &serde_json::to_value(settings).unwrap())
}

pub(crate) fn write_json(path: &Path, value: &Value) -> Result<(), String> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    }
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, serde_json::to_vec_pretty(value).unwrap()).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, path).map_err(|e| e.to_string())
}

pub(crate) static FILE_LOCK: Mutex<()> = Mutex::new(());

/// Check and store settings (the caller holds FILE_LOCK).
pub fn save_settings(settings: LocalSettings) -> Result<(), String> {
    save_settings_file(&normalize(settings)?)
}

#[cfg(test)]
pub fn save_settings_for_test(settings: &LocalSettings) -> Result<(), String> {
    save_settings(settings.clone())
}

pub fn set_link(enabled: bool, model: Option<String>) -> Result<(), String> {
    let _g = FILE_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let mut s = load_settings();
    s.link_enabled = enabled;
    if let Some(m) = model {
        let m = m.trim().to_string();
        if m.len() > 300 || m.chars().any(|c| c.is_control()) {
            return Err("not a model id".into());
        }
        s.link_model = (!m.is_empty()).then_some(m);
    }
    save_settings_file(&s)
}

pub fn remember_profile(engine: &str, profile: &LaunchProfile) -> Result<(), String> {
    let _g = FILE_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let mut s = load_settings();
    s.profiles.insert(engine.to_string(), profile.clone());
    save_settings_file(&s)
}

fn results_path() -> Result<PathBuf, String> {
    Ok(data_root()?.join("local-results.json"))
}

pub fn load_tests() -> Vec<crate::local_run::TestResult> {
    results_path().ok().and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
        .and_then(|v| serde_json::from_value(v["tests"].clone()).ok())
        .unwrap_or_default()
}

/// Keeps the latest test per model and engine kind.
pub fn remember_test(result: &crate::local_run::TestResult) -> Result<(), String> {
    let _g = FILE_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let path = results_path()?;
    let mut all: Value = std::fs::read_to_string(&path).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or_else(|| json!({}));
    let mut tests = load_tests();
    tests.retain(|t| !(t.model == result.model && t.engine_kind == result.engine_kind));
    tests.push(result.clone());
    all["tests"] = serde_json::to_value(tests).unwrap();
    write_json(&path, &all)
}

pub(crate) fn data_root() -> Result<PathBuf, String> {
    if let Some(root) = std::env::var_os("BOB_PORTAL_DATA_ROOT") {
        return Ok(PathBuf::from(root));
    }
    if cfg!(windows) {
        return std::env::var_os("APPDATA").map(|a| PathBuf::from(a).join(crate::APP_DATA_DIR)).ok_or_else(|| "APPDATA is not set".into());
    }
    Ok(crate::ide::home_dir()?.join(".local/share/bob-app"))
}

fn settings_path() -> Result<PathBuf, String> {
    Ok(data_root()?.join("local.json"))
}

pub fn load_settings() -> LocalSettings {
    settings_path()
        .ok()
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or_default()
}

fn normalize(settings: LocalSettings) -> Result<LocalSettings, String> {
    let clean = |list: Vec<String>| -> Result<Vec<String>, String> {
        let mut seen = HashSet::new();
        let mut out = Vec::new();
        for item in list {
            let item = item.trim().to_string();
            if item.is_empty() {
                continue;
            }
            if !Path::new(&item).is_absolute() {
                return Err(format!("not a full folder path: {item}"));
            }
            if seen.insert(item.to_lowercase()) {
                out.push(item);
            }
        }
        Ok(out)
    };
    let mut servers = Vec::new();
    for s in settings.custom_servers {
        let url = s.url.trim().trim_end_matches('/').to_string();
        local_http::loopback_base(&url)?;
        let name = if s.name.trim().is_empty() { url.clone() } else { s.name.trim().chars().take(60).collect() };
        if !servers.iter().any(|x: &CustomServer| x.url == url) {
            servers.push(CustomServer { name, url });
        }
    }
    let mut linked: Vec<crate::local_linked::LinkedEngine> = Vec::new();
    for e in settings.linked_engines {
        let e = crate::local_linked::normalize(e)?;
        let id = crate::local_linked::id_for(&e.name);
        if linked.iter().any(|x| crate::local_linked::id_for(&x.name) == id) {
            return Err(format!("two linked engines are called {}", e.name));
        }
        linked.push(e);
    }
    Ok(LocalSettings {
        linked_engines: linked,
        model_folders: clean(settings.model_folders)?,
        engine_folders: clean(settings.engine_folders)?,
        hidden_folders: clean(settings.hidden_folders)?,
        custom_servers: servers,
        profiles: settings.profiles,
        link_enabled: settings.link_enabled,
        link_model: settings.link_model,
    })
}

// ── where things live on this PC ────────────────────────────────────────────

struct Places {
    home: PathBuf,
    local_app_data: Option<PathBuf>,
    path_dirs: Vec<PathBuf>,
    ollama_models: PathBuf,
    ollama_host: String,
    hf_hub: PathBuf,
}

impl Places {
    fn from_env() -> Result<Places, String> {
        let home = crate::ide::home_dir()?;
        let env = |k: &str| std::env::var_os(k).filter(|v| !v.is_empty());
        let hf_hub = env("HF_HUB_CACHE").map(PathBuf::from)
            .or_else(|| env("HF_HOME").map(|h| PathBuf::from(h).join("hub")))
            .unwrap_or_else(|| home.join(".cache").join("huggingface").join("hub"));
        let ollama_host = env("OLLAMA_HOST").and_then(|h| h.into_string().ok()).unwrap_or_default();
        Ok(Places {
            local_app_data: env("LOCALAPPDATA").map(PathBuf::from),
            path_dirs: env("PATH").map(|p| std::env::split_paths(&p).collect()).unwrap_or_default(),
            ollama_models: env("OLLAMA_MODELS").map(PathBuf::from).unwrap_or_else(|| home.join(".ollama").join("models")),
            ollama_host,
            hf_hub,
            home,
        })
    }

    fn exe(name: &str) -> String {
        if cfg!(windows) { format!("{name}.exe") } else { name.to_string() }
    }

    fn lmstudio_dir(&self) -> PathBuf {
        self.home.join(".lmstudio")
    }

    fn lmstudio_models(&self) -> PathBuf {
        std::fs::read_to_string(self.lmstudio_dir().join("settings.json")).ok()
            .and_then(|t| serde_json::from_str::<Value>(&t).ok())
            .and_then(|v| v["downloadsFolder"].as_str().map(PathBuf::from))
            .unwrap_or_else(|| self.lmstudio_dir().join("models"))
    }

    fn lmstudio_port(&self) -> u16 {
        std::fs::read_to_string(self.lmstudio_dir().join(".internal").join("http-server-config.json")).ok()
            .and_then(|t| serde_json::from_str::<Value>(&t).ok())
            .and_then(|v| v["port"].as_u64())
            .and_then(|p| u16::try_from(p).ok())
            .unwrap_or(1234)
    }

    fn ollama_url(&self) -> String {
        ollama_url_from(&self.ollama_host)
    }

    /// Engines BoB installs itself (LT5) go here.
    fn bob_engines(&self) -> Option<PathBuf> {
        self.local_app_data.as_ref().map(|d| d.join("BoB").join("engines"))
    }
}

/// "llama-server" -> "llama-server.exe" on Windows.
pub(crate) fn exe_name(name: &str) -> String {
    Places::exe(name)
}

/// OLLAMA_HOST may be "0.0.0.0", ":11500", "127.0.0.1:11434" or a full URL; the app always
/// talks to it on loopback.
pub fn ollama_url_from(host: &str) -> String {
    let h = host.trim().trim_start_matches("http://").trim_end_matches('/');
    let port = h.rsplit_once(':').and_then(|(_, p)| p.parse::<u16>().ok()).unwrap_or(11434);
    format!("http://127.0.0.1:{port}")
}

#[derive(Debug, Clone, Serialize)]
pub struct Folder {
    pub path: String,
    /// "lmstudio" | "huggingface" | "unsloth" | "bob" | "owner"
    pub source: &'static str,
    pub exists: bool,
    pub hidden: bool,
}

fn folders(places: &Places, settings: &LocalSettings) -> Vec<Folder> {
    let mut list: Vec<(PathBuf, &'static str)> = vec![
        (places.lmstudio_models(), "lmstudio"),
        (places.hf_hub.clone(), "huggingface"),
        (places.home.join(".unsloth").join("models"), "unsloth"),
    ];
    if let Some(d) = &places.local_app_data {
        list.push((d.join("BoB").join("models"), "bob"));
    }
    list.extend(settings.model_folders.iter().map(|f| (PathBuf::from(f), "owner")));
    let hidden: HashSet<String> = settings.hidden_folders.iter().map(|f| f.to_lowercase()).collect();
    let mut seen = HashSet::new();
    list.into_iter()
        .filter(|(p, _)| seen.insert(p.to_string_lossy().to_lowercase()))
        .map(|(p, source)| Folder {
            exists: p.is_dir(),
            hidden: hidden.contains(&p.to_string_lossy().to_lowercase()),
            path: p.to_string_lossy().into_owned(),
            source,
        })
        .collect()
}

// ── walking folders ─────────────────────────────────────────────────────────

fn walk(root: &Path, depth: usize, want: &dyn Fn(&Path) -> bool, out: &mut Vec<PathBuf>, skip_dir: &dyn Fn(&Path) -> bool) {
    if out.len() >= MAX_FILES {
        return;
    }
    let Ok(entries) = std::fs::read_dir(root) else { return };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(kind) = entry.file_type() else { continue };
        // Directory symlinks/junctions are not followed (loops); file symlinks are (the
        // Hugging Face cache links snapshot files to blobs).
        if kind.is_dir() {
            if depth > 0 && !skip_dir(&path) {
                walk(&path, depth - 1, want, out, skip_dir);
            }
        } else if want(&path) {
            out.push(path);
            if out.len() >= MAX_FILES {
                return;
            }
        }
    }
}

fn is_gguf(p: &Path) -> bool {
    p.extension().is_some_and(|e| e.eq_ignore_ascii_case("gguf"))
}

fn skip_noise(p: &Path) -> bool {
    let name = p.file_name().map(|n| n.to_string_lossy().to_lowercase()).unwrap_or_default();
    // The Hugging Face cache keeps the same bytes under blobs/ and snapshots/; read snapshots.
    matches!(name.as_str(), "blobs" | ".git" | "node_modules" | ".locks" | "__pycache__")
}

// ── GGUF models on disk ─────────────────────────────────────────────────────

type HeaderCache = HashMap<PathBuf, (u64, Option<SystemTime>, Result<GgufInfo, String>)>;
static HEADERS: Mutex<Option<HeaderCache>> = Mutex::new(None);

fn header(path: &Path, size: u64, modified: Option<SystemTime>) -> Result<GgufInfo, String> {
    if let Some((s, m, r)) = HEADERS.lock().unwrap().get_or_insert_with(HashMap::new).get(path) {
        if *s == size && *m == modified {
            return r.clone();
        }
    }
    let r = local_gguf::read_file(path).map_err(|e| e.to_string());
    HEADERS.lock().unwrap().get_or_insert_with(HashMap::new).insert(path.to_path_buf(), (size, modified, r.clone()));
    r
}

#[derive(Debug, Clone, Serialize)]
pub struct Model {
    /// The file's path (first part of a split model), or "ollama:<name>".
    pub id: String,
    pub name: String,
    pub file: Option<String>,
    pub folder: Option<String>,
    /// "gguf" | "ollama"
    pub source: &'static str,
    pub size_bytes: u64,
    pub parts: u32,
    pub missing_parts: bool,
    pub quant: Option<String>,
    pub architecture: Option<String>,
    pub size_label: Option<String>,
    pub title: Option<String>,
    pub context_length: Option<u64>,
    pub projector: bool,
    /// "chat" | "embedding" | "draft" (MTP heads and speculative drafts) | "projector"
    pub role: &'static str,
    pub error: Option<String>,
    /// Engine ids that can run it and, where the engine names models, the id it uses.
    pub runs_in: Vec<RunsIn>,
    /// Engine ids that have it loaded right now.
    pub loaded_in: Vec<String>,
}

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct RunsIn {
    pub engine: String,
    pub served_as: Option<String>,
}

fn path_key(p: &Path) -> String {
    std::fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf()).to_string_lossy().to_lowercase()
}

fn gguf_models(folders: &[Folder]) -> Vec<Model> {
    let mut files = Vec::new();
    for f in folders.iter().filter(|f| f.exists && !f.hidden) {
        walk(Path::new(&f.path), MAX_DEPTH, &is_gguf, &mut files, &skip_noise);
    }
    // One row per real file (symlinks and overlapping folders), split parts grouped.
    let mut seen = HashSet::new();
    let mut groups: BTreeMap<(String, String), Vec<(u32, u32, PathBuf, u64, Option<SystemTime>)>> = BTreeMap::new();
    for path in files {
        if !seen.insert(path_key(&path)) {
            continue;
        }
        let Ok(meta) = std::fs::metadata(&path) else { continue };
        let file = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let stem = file.strip_suffix(".gguf").or_else(|| file.strip_suffix(".GGUF")).unwrap_or(&file).to_string();
        let dir = path.parent().map(|d| d.to_string_lossy().into_owned()).unwrap_or_default();
        let (base, part, total) = match local_gguf::split_part(&stem) {
            Some((b, p, t)) => (b.to_string(), p, t),
            None => (stem.clone(), 1, 1),
        };
        groups.entry((dir, base)).or_default().push((part, total, path, meta.len(), meta.modified().ok()));
    }
    let mut out = Vec::new();
    for ((dir, base), mut parts) in groups {
        parts.sort_by_key(|p| p.0);
        let total = parts[0].1;
        let first = &parts[0];
        let info = if first.0 == 1 { header(&first.2, first.3, first.4) } else { Err("first part of the split model is missing".into()) };
        let file = first.2.file_name().unwrap_or_default().to_string_lossy().into_owned();
        let quant = local_gguf::quant_from_name(&file).or_else(|| info.as_ref().ok().and_then(|i| i.file_type.clone()));
        let (info, error) = match info {
            Ok(i) => (i, None),
            Err(e) => (GgufInfo::default(), Some(e)),
        };
        let role = model_role(&base, &info);
        out.push(Model {
            role,
            id: first.2.to_string_lossy().into_owned(),
            name: base,
            file: Some(file),
            folder: Some(dir),
            source: "gguf",
            size_bytes: parts.iter().map(|p| p.3).sum(),
            parts: total,
            missing_parts: parts.len() as u32 != total,
            quant,
            architecture: info.architecture,
            size_label: info.size_label,
            title: info.name,
            context_length: info.context_length,
            projector: info.projector,
            error,
            runs_in: Vec::new(),
            loaded_in: Vec::new(),
        });
    }
    out
}

// ── Ollama's own store ──────────────────────────────────────────────────────

fn ollama_blob(models: &Path, digest: &str) -> PathBuf {
    models.join("blobs").join(digest.replace(':', "-"))
}

/// manifests/<registry>/<namespace>/<model>/<tag> -> "model:tag" ("ns/model:tag" outside library).
pub fn ollama_name(rel: &[String]) -> Option<String> {
    let [_registry, ns, model, tag] = rel else { return None };
    Some(if ns == "library" { format!("{model}:{tag}") } else { format!("{ns}/{model}:{tag}") })
}

fn ollama_models(places: &Places) -> Vec<Model> {
    let root = &places.ollama_models;
    let mut out: Vec<Model> = Vec::new();
    for dir in ["manifests", "manifests-v2"] {
        let base = root.join(dir);
        let mut files = Vec::new();
        walk(&base, 4, &|_: &Path| true, &mut files, &|_: &Path| false);
        for f in files {
            let rel: Vec<String> = f.strip_prefix(&base).ok().map(|r| r.iter().map(|c| c.to_string_lossy().into_owned()).collect()).unwrap_or_default();
            let Some(name) = ollama_name(&rel) else { continue };
            if out.iter().any(|m| m.name == name) {
                continue;
            }
            let Some(manifest) = std::fs::read_to_string(&f).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()) else { continue };
            let layers = manifest["layers"].as_array().cloned().unwrap_or_default();
            let size: u64 = layers.iter().filter_map(|l| l["size"].as_u64()).sum();
            let weights = layers.iter().find(|l| l["mediaType"] == "application/vnd.ollama.image.model");
            let info = weights
                .and_then(|l| l["digest"].as_str())
                .map(|d| ollama_blob(root, d))
                .and_then(|p| std::fs::metadata(&p).ok().map(|m| (p, m)))
                .map(|(p, m)| header(&p, m.len(), m.modified().ok()));
            let (info, error) = match info {
                Some(Ok(i)) => (i, None),
                Some(Err(e)) => (GgufInfo::default(), Some(e)),
                None => (GgufInfo::default(), Some("weights file is missing".into())),
            };
            let role = model_role(&name, &info);
            out.push(Model {
                role,
                id: format!("ollama:{name}"),
                name: name.clone(),
                file: None,
                folder: Some(root.to_string_lossy().into_owned()),
                source: "ollama",
                size_bytes: size,
                parts: 1,
                missing_parts: false,
                quant: info.file_type.clone(),
                architecture: info.architecture,
                size_label: info.size_label,
                title: info.name,
                context_length: info.context_length,
                projector: info.projector,
                error,
                runs_in: vec![RunsIn { engine: "ollama".into(), served_as: Some(name) }],
                loaded_in: Vec::new(),
            });
        }
    }
    out
}

// ── engines ─────────────────────────────────────────────────────────────────

#[derive(Debug, Clone, Default, Serialize)]
pub struct Engine {
    pub id: String,
    /// "ollama" | "lmstudio" | "llamacpp" | "llamaswap" | "openai"
    pub kind: &'static str,
    pub label: String,
    pub path: Option<String>,
    pub version: Option<String>,
    pub url: Option<String>,
    pub installed: bool,
    pub running: bool,
    /// Ids the running engine serves (/v1/models or Ollama's tags).
    pub served: Vec<String>,
    pub loaded: Vec<String>,
    pub detail: Option<String>,
    /// llama-swap: model id -> GGUF path from its config.
    #[serde(skip)]
    pub swap_models: Vec<(String, Option<String>)>,
    /// BoB started it (LT2): it is BoB's child and stops when BoB closes.
    #[serde(default)]
    pub managed: bool,
    pub started_at: Option<String>,
    pub pid: Option<u32>,
    /// Why a BoB-started engine stopped by itself, with its last log line.
    pub exit: Option<String>,
    /// llama.cpp: the model file it was started with.
    pub model_path: Option<String>,
}


/// Engines on this PC with what BoB started laid over them, probed. Used by start/stop/test.
pub fn engines_now() -> Result<Vec<Engine>, String> {
    let places = Places::from_env()?;
    let settings = load_settings();
    let mut engines = detect_engines(&places, &settings);
    overlay_and_probe(&mut engines, &settings);
    Ok(engines)
}

fn overlay_and_probe(engines: &mut [Engine], settings: &LocalSettings) {
    for e in engines.iter_mut() {
        if let Some(v) = crate::local_run::managed_view(&e.id) {
            e.managed = v.exit.is_none();
            e.exit = v.exit;
            e.started_at = Some(v.started_at);
            e.pid = Some(v.pid);
            if e.kind == "llamacpp" {
                e.url = Some(v.url);
                e.model_path = settings.profiles.get(&e.id).map(|p| p.model.clone());
            }
        }
    }
    std::thread::scope(|s| {
        for e in engines.iter_mut() {
            if e.kind == "llamacpp" && !e.managed {
                continue;
            }
            s.spawn(move || probe(e));
        }
    });
}

fn find_exe(places: &Places, name: &str, extra_roots: &[PathBuf]) -> Vec<PathBuf> {
    let exe = Places::exe(name);
    let mut found = Vec::new();
    for dir in &places.path_dirs {
        let p = dir.join(&exe);
        if p.is_file() {
            found.push(p);
        }
    }
    for root in extra_roots {
        let mut hits = Vec::new();
        let want = |p: &Path| p.file_name().is_some_and(|n| n.to_string_lossy().eq_ignore_ascii_case(&exe));
        walk(root, 5, &want, &mut hits, &|p: &Path| skip_noise(p) || p.file_name().is_some_and(|n| n == "models" || n == "CMakeFiles"));
        found.extend(hits);
    }
    let mut seen = HashSet::new();
    found.retain(|p| seen.insert(path_key(p)));
    found
}

fn short_id(path: &Path) -> String {
    use sha2::Digest;
    let digest = sha2::Sha256::digest(path_key(path).as_bytes());
    digest.iter().take(4).map(|b| format!("{b:02x}")).collect()
}

/// "version: 9509 (8f0c1e2a)" from `llama-server --version`, cached per file.
static VERSIONS: Mutex<Option<HashMap<PathBuf, (Option<SystemTime>, Option<String>)>>> = Mutex::new(None);

fn llama_version(exe: &Path) -> Option<String> {
    let modified = std::fs::metadata(exe).ok().and_then(|m| m.modified().ok());
    if let Some((m, v)) = VERSIONS.lock().unwrap().get_or_insert_with(HashMap::new).get(exe) {
        if *m == modified {
            return v.clone();
        }
    }
    let v = run_quiet(exe, &["--version"], Duration::from_secs(5)).and_then(|text| parse_llama_version(&text));
    VERSIONS.lock().unwrap().get_or_insert_with(HashMap::new).insert(exe.to_path_buf(), (modified, v.clone()));
    v
}

pub fn parse_llama_version(text: &str) -> Option<String> {
    let line = text.lines().find(|l| l.trim_start().starts_with("version:"))?;
    let rest = line.trim_start().trim_start_matches("version:").trim();
    // Newer builds print "1.1.0-dev (build 12900, commit ...)": the build number is the precise one.
    if let Some(b) = rest.split("(build ").nth(1).map(|t| t.chars().take_while(char::is_ascii_digit).collect::<String>()).filter(|b| !b.is_empty()) {
        return Some(format!("b{b}"));
    }
    let n = rest.split_whitespace().next()?;
    // Release builds print the build number ("9509"); other builds print a version string.
    Some(if n.chars().all(|c| c.is_ascii_digit()) { format!("b{n}") } else { n.to_string() })
}

/// What a model file is for, from its header and name.
pub fn model_role(name: &str, info: &GgufInfo) -> &'static str {
    let lower = name.to_lowercase();
    let arch = info.architecture.as_deref().unwrap_or_default();
    if info.projector || lower.starts_with("mmproj") || lower.contains("-mmproj") {
        "projector"
    } else if info.pooling || lower.contains("embedding") || lower.contains("embed-") {
        "embedding"
    } else if lower.starts_with("mtp-") || lower.contains("-draft") || lower.contains("draft-")
        || arch == "dflash" || arch.ends_with("-assistant") || lower.starts_with("dflash-") || lower.starts_with("dspark-") || lower.contains("-dspark")
    {
        "draft"
    } else {
        "chat"
    }
}

fn run_quiet(exe: &Path, args: &[&str], timeout: Duration) -> Option<String> {
    let mut cmd = std::process::Command::new(exe);
    cmd.args(args).stdin(std::process::Stdio::null()).stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    let mut child = cmd.spawn().ok()?;
    let start = std::time::Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) if start.elapsed() < timeout => std::thread::sleep(Duration::from_millis(50)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
    let out = child.wait_with_output().ok()?;
    Some(format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr)))
}

/// The `models:` keys of a llama-swap config.yaml and the `-m` file each one runs.
/// A full YAML reader is not needed for the shape llama-swap documents.
pub fn llama_swap_models(yaml: &str) -> Vec<(String, Option<String>)> {
    let mut out: Vec<(String, Option<String>)> = Vec::new();
    let mut in_models = false;
    let mut key_indent = None;
    for line in yaml.lines() {
        let content = line.split(" #").next().unwrap_or(line);
        if content.trim().is_empty() || content.trim_start().starts_with('#') {
            continue;
        }
        let indent = content.len() - content.trim_start().len();
        if indent == 0 {
            in_models = content.trim_end() == "models:";
            key_indent = None;
            continue;
        }
        if !in_models {
            continue;
        }
        let t = content.trim();
        let is_key = t.ends_with(':') && key_indent.map_or(true, |k| indent == k);
        if is_key && key_indent.map_or(true, |k| indent <= k) {
            key_indent = Some(indent);
            out.push((t.trim_end_matches(':').trim_matches(['"', '\'']).to_string(), None));
            continue;
        }
        if let Some(last) = out.last_mut() {
            if last.1.is_none() {
                let words: Vec<&str> = t.split_whitespace().collect();
                if let Some(i) = words.iter().position(|w| *w == "-m" || *w == "--model") {
                    if let Some(p) = words.get(i + 1) {
                        let p = p.trim_matches(['"', '\'']);
                        if !p.contains("${") {
                            last.1 = Some(p.to_string());
                        }
                    }
                }
            }
        }
    }
    out
}

/// llama-server executables a llama-swap config names (in macros or commands).
pub fn llama_swap_servers(yaml: &str) -> Vec<String> {
    let mut out = Vec::new();
    for word in yaml.split_whitespace() {
        let w = word.trim_matches(['"', '\'', ',']);
        let lower = w.to_lowercase();
        if (lower.ends_with("llama-server.exe") || lower.ends_with("/llama-server")) && !w.contains("${") && !out.iter().any(|o: &String| o == w) {
            out.push(w.to_string());
        }
    }
    out
}

fn detect_engines(places: &Places, settings: &LocalSettings) -> Vec<Engine> {
    let mut engines = Vec::new();

    // Ollama
    let ollama_exe = places.local_app_data.as_ref().map(|d| d.join("Programs").join("Ollama").join(Places::exe("ollama"))).filter(|p| p.is_file())
        .or_else(|| find_exe(places, "ollama", &[]).into_iter().next());
    engines.push(Engine {
        id: "ollama".into(), kind: "ollama", label: "Ollama".into(),
        installed: ollama_exe.is_some(), path: ollama_exe.map(|p| p.to_string_lossy().into_owned()),
        version: None, url: Some(places.ollama_url()), running: false, served: vec![], loaded: vec![], detail: None, swap_models: vec![], ..Default::default()
    });

    // LM Studio
    let lms = places.lmstudio_dir().join("bin").join(Places::exe("lms"));
    engines.push(Engine {
        id: "lmstudio".into(), kind: "lmstudio", label: "LM Studio".into(),
        installed: lms.is_file(), path: lms.is_file().then(|| lms.to_string_lossy().into_owned()),
        version: None, url: Some(format!("http://127.0.0.1:{}", places.lmstudio_port())), running: false, served: vec![], loaded: vec![], detail: None, swap_models: vec![], ..Default::default()
    });

    // llama.cpp and llama-swap builds
    let mut roots: Vec<PathBuf> = settings.engine_folders.iter().map(PathBuf::from).collect();
    roots.push(places.home.join(".unsloth"));
    if let Some(d) = places.bob_engines() {
        roots.push(d);
    }
    let mut servers = find_exe(places, "llama-server", &roots);
    for swap in find_exe(places, "llama-swap", &roots) {
        if let Ok(text) = std::fs::read_to_string(swap.with_file_name("config.yaml")) {
            for p in llama_swap_servers(&text) {
                let p = PathBuf::from(p);
                if p.is_file() && !servers.iter().any(|s| path_key(s) == path_key(&p)) {
                    servers.push(p);
                }
            }
        }
    }
    for exe in servers {
        let version = llama_version(&exe);
        let folder = exe.parent().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default();
        engines.push(Engine {
            id: format!("llamacpp-{}", short_id(&exe)), kind: "llamacpp",
            label: format!("llama.cpp {}", version.clone().unwrap_or_default()).trim().to_string(),
            path: Some(exe.to_string_lossy().into_owned()), version, url: None, installed: true, running: false,
            served: vec![], loaded: vec![], detail: Some(folder), swap_models: vec![], ..Default::default()
        });
    }
    for exe in find_exe(places, "llama-swap", &roots) {
        let config = exe.with_file_name("config.yaml");
        let swap_models = std::fs::read_to_string(&config).map(|t| llama_swap_models(&t)).unwrap_or_default();
        engines.push(Engine {
            id: format!("llamaswap-{}", short_id(&exe)), kind: "llamaswap", label: "llama-swap".into(),
            path: Some(exe.to_string_lossy().into_owned()), version: None, url: Some("http://127.0.0.1:8080".into()),
            installed: true, running: false, served: vec![], loaded: vec![],
            detail: config.is_file().then(|| config.to_string_lossy().into_owned()), swap_models, ..Default::default()
        });
    }

    for l in &settings.linked_engines {
        engines.push(Engine {
            id: crate::local_linked::id_for(&l.name), kind: "linked", label: l.name.clone(), path: Some(l.exe.clone()), version: None,
            url: Some(crate::local_linked::url(l)), installed: Path::new(&l.exe).is_file(), detail: l.source.clone(), ..Default::default()
        });
    }

    for (i, s) in settings.custom_servers.iter().enumerate() {
        engines.push(Engine {
            id: format!("openai-{i}"), kind: "openai", label: s.name.clone(), path: None, version: None,
            url: Some(s.url.clone()), installed: true, running: false, served: vec![], loaded: vec![], detail: None, swap_models: vec![], ..Default::default()
        });
    }
    engines
}

fn ids(v: &Value, list: &str, field: &str) -> Vec<String> {
    v[list].as_array().map(|a| a.iter().filter_map(|m| m[field].as_str().map(str::to_string)).collect()).unwrap_or_default()
}

/// Ask a running engine what it serves. Only loopback URLs are ever asked.
fn probe(engine: &mut Engine) {
    let Some(url) = engine.url.clone() else { return };
    match engine.kind {
        "ollama" => {
            if let Ok(r) = local_http::get(&url, "/api/version", PROBE) {
                engine.running = r.status == 200;
                engine.version = r.json().and_then(|v| v["version"].as_str().map(str::to_string));
                if let Ok(t) = local_http::get(&url, "/api/tags", PROBE) {
                    engine.served = t.json().map(|v| ids(&v, "models", "name")).unwrap_or_default();
                }
                if let Ok(p) = local_http::get(&url, "/api/ps", PROBE) {
                    engine.loaded = p.json().map(|v| ids(&v, "models", "name")).unwrap_or_default();
                }
            }
        }
        "lmstudio" => {
            // LM Studio's own REST API says which models are loaded; /v1/models is the fallback.
            if let Ok(r) = local_http::get(&url, "/api/v0/models", PROBE).filter(|r| r.status == 200) {
                engine.running = true;
                if let Some(list) = r.json().and_then(|v| v["data"].as_array().cloned()) {
                    for m in list {
                        if m["type"].as_str().is_some_and(|t| t == "embeddings") {
                            continue;
                        }
                        let Some(id) = m["id"].as_str() else { continue };
                        engine.served.push(id.to_string());
                        if m["state"] == "loaded" {
                            engine.loaded.push(id.to_string());
                        }
                    }
                }
            } else if let Ok(r) = local_http::get(&url, "/v1/models", PROBE) {
                engine.running = r.status == 200;
                engine.served = r.json().map(|v| ids(&v, "data", "id")).unwrap_or_default();
            }
        }
        "linked" => {
            let health = load_settings().linked_engines.into_iter().find(|l| crate::local_linked::id_for(&l.name) == engine.id)
                .map(|l| l.health).unwrap_or_else(|| "/health".into());
            let up = local_http::get(&url, &health, PROBE).map(|r| r.status);
            if let Ok(r) = local_http::get(&url, "/v1/models", PROBE).filter(|r| r.status == 200) {
                engine.served = r.json().map(|v| ids(&v, "data", "id")).unwrap_or_default();
                engine.loaded = engine.served.clone();
                engine.running = true;
            }
            match up {
                Ok(200) => engine.running = true,
                // Listening but not ready: loading a model.
                Ok(503) => { engine.running = true; engine.version = Some("loading".into()); }
                _ => {}
            }
        }
        "llamaswap" => {
            if let Ok(r) = local_http::get(&url, "/v1/models", PROBE) {
                engine.running = r.status == 200;
                engine.served = r.json().map(|v| ids(&v, "data", "id")).unwrap_or_default();
                if let Ok(run) = local_http::get(&url, "/running", PROBE) {
                    engine.loaded = run.json().map(|v| ids(&v, "running", "model")).unwrap_or_default();
                }
            }
        }
        _ => {
            if let Ok(r) = local_http::get(&url, "/v1/models", PROBE) {
                engine.running = r.status == 200;
                engine.served = r.json().map(|v| ids(&v, "data", "id")).unwrap_or_default();
                engine.loaded = engine.served.clone();
            }
        }
    }
}

trait FilterOk<T> {
    fn filter(self, f: impl FnOnce(&T) -> bool) -> Result<T, String>;
}
impl<T> FilterOk<T> for Result<T, String> {
    fn filter(self, f: impl FnOnce(&T) -> bool) -> Result<T, String> {
        match self {
            Ok(v) if f(&v) => Ok(v),
            Ok(_) => Err("filtered".into()),
            Err(e) => Err(e),
        }
    }
}

/// Which engines can run which models, and which have them loaded.
fn link(models: &mut [Model], engines: &[Engine], lmstudio_models: &Path) {
    let lm_root = path_key(lmstudio_models);
    for m in models.iter_mut() {
        if m.source == "ollama" {
            let name = m.name.clone();
            let short = name.strip_suffix(":latest").unwrap_or(&name).to_string();
            if engines.iter().any(|e| e.kind == "ollama" && e.loaded.iter().any(|l| *l == name || *l == short)) {
                m.loaded_in.push("ollama".into());
            }
            continue;
        }
        if m.role == "projector" || m.error.is_some() || m.missing_parts {
            continue;
        }
        let key = path_key(Path::new(&m.id));
        for e in engines {
            match e.kind {
                "llamacpp" => {
                    // A running llama-server answers to the alias of the file it was started with.
                    let running_this = e.running && e.model_path.as_deref().is_some_and(|p| path_key(Path::new(p)) == key);
                    m.runs_in.push(RunsIn { engine: e.id.clone(), served_as: running_this.then(|| e.served.first().cloned()).flatten() });
                    if running_this {
                        m.loaded_in.push(e.id.clone());
                    }
                }
                "lmstudio" if key.starts_with(&lm_root) => {
                    // LM Studio names a model "publisher/repo" or by its file; match loosely.
                    let stem = m.name.to_lowercase();
                    let served = e.served.iter().find(|s| {
                        let s = s.to_lowercase();
                        stem.contains(s.rsplit('/').next().unwrap_or(&s)) || s.contains(&stem)
                    });
                    m.runs_in.push(RunsIn { engine: e.id.clone(), served_as: served.cloned() });
                    if served.is_some_and(|s| e.loaded.contains(s)) {
                        m.loaded_in.push(e.id.clone());
                    }
                }
                "llamaswap" => {
                    for (alias, path) in &e.swap_models {
                        if path.as_deref().is_some_and(|p| path_key(Path::new(p)) == key) {
                            m.runs_in.push(RunsIn { engine: e.id.clone(), served_as: Some(alias.clone()) });
                            if e.loaded.contains(alias) {
                                m.loaded_in.push(e.id.clone());
                            }
                        }
                    }
                }
                _ => {}
            }
        }
    }
}

pub fn snapshot() -> Result<Value, String> {
    let places = Places::from_env()?;
    let settings = load_settings();
    let folders = folders(&places, &settings);
    let mut engines = detect_engines(&places, &settings);
    overlay_and_probe(&mut engines, &settings);
    let mut models = gguf_models(&folders);
    models.extend(ollama_models(&places));
    link(&mut models, &engines, &places.lmstudio_models());
    models.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
    Ok(json!({
        "engines": engines,
        "models": models,
        "folders": folders,
        "settings": settings,
        "tests": load_tests(),
        "scanned_at": chrono::Utc::now().to_rfc3339(),
    }))
}

// ── commands ────────────────────────────────────────────────────────────────

/// Engines, models on disk and the folders scanned. Reads only; starts nothing.
#[tauri::command(async)]
pub fn local_snapshot(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    snapshot()
}

/// Replaces the Local tab's settings (folders, engine folders, servers) and returns a new snapshot.
#[tauri::command(async)]
pub fn local_settings_save(window: tauri::WebviewWindow, settings: LocalSettings) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    let mut settings = normalize(settings)?;
    {
        let _g = FILE_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        // Launch profiles and the link are written by their own actions, not by this form.
        let current = load_settings();
        settings.profiles = current.profiles;
        settings.link_enabled = current.link_enabled;
        settings.link_model = current.link_model;
        save_settings_file(&settings)?;
    }
    snapshot()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ollama_host_forms_all_reach_loopback() {
        assert_eq!(ollama_url_from(""), "http://127.0.0.1:11434");
        assert_eq!(ollama_url_from("0.0.0.0"), "http://127.0.0.1:11434");
        assert_eq!(ollama_url_from("0.0.0.0:11500"), "http://127.0.0.1:11500");
        assert_eq!(ollama_url_from("http://127.0.0.1:12000/"), "http://127.0.0.1:12000");
    }

    #[test]
    fn roles_keep_helpers_out_of_the_chat_list() {
        let info = |arch: &str| GgufInfo { architecture: Some(arch.into()), ..Default::default() };
        assert_eq!(model_role("Qwen3.6-35B-A3B-UD-IQ2_M", &info("qwen35moe")), "chat");
        assert_eq!(model_role("Qwen3-Embedding-4B-Q8_0", &info("qwen3")), "embedding");
        assert_eq!(model_role("x", &GgufInfo { pooling: true, ..info("bert") }), "embedding");
        assert_eq!(model_role("mtp-gemma-4-12b-it", &info("gemma4-assistant")), "draft");
        assert_eq!(model_role("Qwen3.5-0.8B-Qwen3.8-27B-Draft-Q4_K_M", &info("qwen35")), "draft");
        assert_eq!(model_role("dspark-Inkling-2-Mini-Q8_0", &info("dflash")), "draft");
        assert_eq!(model_role("mmproj-F16", &info("clip")), "projector");
        assert_eq!(model_role("Ternary-Bonsai-2.5-27B-Q2_0-mtp", &info("qwen35")), "chat");
    }

    #[test]
    fn ollama_manifest_paths_become_names() {
        let p = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(ollama_name(&p(&["registry.ollama.ai", "library", "qwen3", "4b"])).as_deref(), Some("qwen3:4b"));
        assert_eq!(ollama_name(&p(&["hf.co", "unsloth", "Qwen3-GGUF", "Q4_K_M"])).as_deref(), Some("unsloth/Qwen3-GGUF:Q4_K_M"));
        assert_eq!(ollama_name(&p(&["registry.ollama.ai", "library", "qwen3"])), None);
    }

    #[test]
    fn llama_server_version_line() {
        assert_eq!(parse_llama_version("ggml_cuda_init: found 1 CUDA devices\nversion: 9509 (8f0c1e2a)\nbuilt with MSVC").as_deref(), Some("b9509"));
        assert_eq!(parse_llama_version("version: 1.1.0-dev (unsloth)").as_deref(), Some("1.1.0-dev"));
        assert_eq!(parse_llama_version("version: 1.1.0-dev (build 12900, commit 441d04598)\nbuilt with Clang").as_deref(), Some("b12900"));
        assert_eq!(parse_llama_version("error: unknown argument"), None);
        assert_eq!(llama_swap_servers("macros:
  server: \"C:/a/llama-server.exe\"
  b: C:/b/llama-server.exe # x
  c: ${server}"), vec!["C:/a/llama-server.exe", "C:/b/llama-server.exe"]);
    }

    #[test]
    fn llama_swap_config_models_and_their_files() {
        let yaml = r#"
healthCheckTimeout: 600   # comment
macros:
  server: "C:/x/llama-server.exe"
models:
  # a comment
  "qwen3.6-35b-a3b-mtp":
    cmd: |
      ${server}
      -m C:/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf
      --host 127.0.0.1 --port ${PORT}
    ttl: 300
  gemma-4-12b:
    cmd: ${server} --model "C:/models/gemma.gguf" -c 8192
  templated:
    cmd: ${server} -m ${models}/a.gguf
groups:
  one:
    members: [a]
"#;
        assert_eq!(llama_swap_models(yaml), vec![
            ("qwen3.6-35b-a3b-mtp".to_string(), Some("C:/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf".to_string())),
            ("gemma-4-12b".to_string(), Some("C:/models/gemma.gguf".to_string())),
            ("templated".to_string(), None),
        ]);
    }

    #[test]
    fn settings_are_cleaned_and_servers_must_be_on_this_pc() {
        let s = normalize(LocalSettings {
            model_folders: vec!["  ".into(), abs("models"), abs("MODELS")],
            custom_servers: vec![CustomServer { name: "".into(), url: "http://127.0.0.1:5001/".into() }],
            ..Default::default()
        }).unwrap();
        assert_eq!(s.model_folders, vec![abs("models")]);
        assert_eq!(s.custom_servers, vec![CustomServer { name: "http://127.0.0.1:5001".into(), url: "http://127.0.0.1:5001".into() }]);
        assert!(normalize(LocalSettings { model_folders: vec!["relative".into()], ..Default::default() }).is_err());
        assert!(normalize(LocalSettings { custom_servers: vec![CustomServer { name: "x".into(), url: "http://10.0.0.5:8000".into() }], ..Default::default() }).is_err());
    }

    fn abs(name: &str) -> String {
        if cfg!(windows) { format!("C:\\{name}") } else { format!("/{name}") }
    }

    #[test]
    fn scans_folders_groups_split_files_and_links_engines() {
        let root = std::env::temp_dir().join(format!("bob-local-scan-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let models_dir = root.join("models").join("pub").join("repo");
        std::fs::create_dir_all(&models_dir).unwrap();
        let gguf = |arch: &str| {
            let mut b = b"GGUF".to_vec();
            b.extend(3u32.to_le_bytes()); b.extend(0u64.to_le_bytes()); b.extend(1u64.to_le_bytes());
            b.extend(20u64.to_le_bytes()); b.extend(b"general.architecture"); b.extend(8u32.to_le_bytes());
            b.extend((arch.len() as u64).to_le_bytes()); b.extend(arch.as_bytes());
            b
        };
        std::fs::write(models_dir.join("big-Q4_K_M-00001-of-00002.gguf"), gguf("llama")).unwrap();
        std::fs::write(models_dir.join("big-Q4_K_M-00002-of-00002.gguf"), b"rest").unwrap();
        std::fs::write(models_dir.join("small-UD-IQ2_M.gguf"), gguf("qwen3")).unwrap();
        std::fs::write(models_dir.join("mmproj-F16.gguf"), {
            gguf("clip")
        }).unwrap();
        std::fs::write(models_dir.join("broken.gguf"), b"nope").unwrap();
        std::fs::write(models_dir.join("readme.md"), b"x").unwrap();
        let folders = vec![Folder { path: root.join("models").to_string_lossy().into_owned(), source: "owner", exists: true, hidden: false }];
        let mut models = gguf_models(&folders);
        let names: Vec<_> = models.iter().map(|m| m.name.as_str()).collect();
        assert_eq!(names, vec!["big-Q4_K_M", "broken", "mmproj-F16", "small-UD-IQ2_M"]);
        let big = &models[0];
        assert_eq!((big.parts, big.missing_parts, big.size_bytes > 4), (2, false, true));
        assert_eq!(big.architecture.as_deref(), Some("llama"));
        assert_eq!(big.quant.as_deref(), Some("Q4_K_M"));
        assert!(models[1].error.is_some());
        assert!(models[2].projector);
        assert_eq!(models[2].role, "projector");
        assert_eq!(models[3].quant.as_deref(), Some("UD-IQ2_M"));

        let small_path = models[3].id.clone();
        let engines = vec![
            Engine { id: "llamacpp-1".into(), kind: "llamacpp", label: "llama.cpp".into(), path: None, version: None, url: None, installed: true, running: false, served: vec![], loaded: vec![], detail: None, swap_models: vec![], ..Default::default() },
            Engine { id: "llamaswap-1".into(), kind: "llamaswap", label: "llama-swap".into(), path: None, version: None, url: None, installed: true, running: true, served: vec!["s".into()], loaded: vec!["s".into()], detail: None, swap_models: vec![("s".into(), Some(small_path))], ..Default::default() },
        ];
        link(&mut models, &engines, &root.join("elsewhere"));
        assert_eq!(models[0].runs_in, vec![RunsIn { engine: "llamacpp-1".into(), served_as: None }]);
        assert!(models[1].runs_in.is_empty() && models[2].runs_in.is_empty(), "broken files and projectors run nowhere");
        assert_eq!(models[3].runs_in.len(), 2);
        assert_eq!(models[3].loaded_in, vec!["llamaswap-1".to_string()]);
        let _ = std::fs::remove_dir_all(&root);
    }
}

#[cfg(test)]
mod this_pc {
    /// `cargo test --lib this_pc -- --ignored --nocapture` prints what the Local tab would show.
    #[test]
    #[ignore]
    fn snapshot_of_this_pc() {
        let start = std::time::Instant::now();
        let snap = super::snapshot().unwrap();
        println!("{}", serde_json::to_string_pretty(&snap).unwrap());
        println!("took {:?}", start.elapsed());
    }
}
