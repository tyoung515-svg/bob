//! LT4: benches. A bench is one JSON file in `<data root>\benches\`; adding a bench is dropping
//! a file there. Kinds: `speed` (time to first token, prompt and generation speed), `exact`
//! (the answer contains / equals / matches), `json` (the answer parses and has the named keys),
//! `tool_call` (the model calls the right tool with arguments that parse and have the named
//! keys). Built-ins are copied in when the folder is first made. Results are kept per run in
//! `bench-results.json` with the engine's build and launch settings.

use crate::local_engines::{self, LaunchProfile};
use crate::local_http;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const BUILT_INS: &[(&str, &str)] = &[
    ("speed-short.json", include_str!("../benches/speed-short.json")),
    ("speed-long-prompt.json", include_str!("../benches/speed-long-prompt.json")),
    ("exact-basics.json", include_str!("../benches/exact-basics.json")),
    ("json-record.json", include_str!("../benches/json-record.json")),
    ("tool-call-basics.json", include_str!("../benches/tool-call-basics.json")),
];
const KINDS: &[&str] = &["speed", "exact", "json", "tool_call"];
const MAX_FILE: u64 = 1 << 20;
const MAX_PROMPTS: usize = 50;
const MAX_REPEAT: u32 = 10;
const MAX_TOKENS: u32 = 16384;
const KEEP_RESULTS: usize = 500;
const RUN_TIMEOUT: Duration = Duration::from_secs(600);

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BenchPrompt {
    pub messages: Vec<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_tokens: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tools: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expect: Option<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Bench {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub title: String,
    pub kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub description: Option<String>,
    #[serde(default = "one")]
    pub repeat: u32,
    pub prompts: Vec<BenchPrompt>,
    /// Extra request fields for every prompt (e.g. "temperature", "chat_template_kwargs").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub extra: Option<serde_json::Map<String, Value>>,
}
fn one() -> u32 {
    1
}

/// A file in the folder: the bench, or why it cannot be used.
#[derive(Debug, Clone, Serialize)]
pub struct BenchFile {
    pub file: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bench: Option<Bench>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Default)]
pub struct BenchResult {
    pub bench: String,
    pub bench_title: String,
    pub kind: String,
    pub model: String,
    pub served: String,
    pub engine_kind: String,
    pub engine_label: String,
    #[serde(default)]
    pub engine_version: Option<String>,
    #[serde(default)]
    pub profile: Option<LaunchProfile>,
    pub at: String,
    pub seconds: f64,
    /// exact / json / tool_call: prompts that passed out of total.
    #[serde(default)]
    pub passed: Option<u32>,
    pub total: u32,
    #[serde(default)]
    pub ttft_s: Option<f64>,
    #[serde(default)]
    pub tokens_per_s: Option<f64>,
    #[serde(default)]
    pub prompt_per_s: Option<f64>,
    #[serde(default)]
    pub prompt_tokens: Option<u64>,
    /// Speeds measured by the app's clock, not the engine's own timings.
    #[serde(default)]
    pub approx: bool,
    /// Why prompts failed, at most five.
    #[serde(default)]
    pub failures: Vec<String>,
    #[serde(default)]
    pub error: Option<String>,
}

// ── the folder ──────────────────────────────────────────────────────────────

pub fn folder() -> Result<PathBuf, String> {
    Ok(local_engines::data_root()?.join("benches"))
}

/// Makes the folder with the built-ins the first time; never overwrites the owner's files.
fn ensure_folder(dir: &Path) -> Result<(), String> {
    if dir.is_dir() {
        return Ok(());
    }
    std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    for (name, text) in BUILT_INS {
        std::fs::write(dir.join(name), text).map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// Puts back any built-in that is missing (the owner asked for it).
pub fn restore_built_ins() -> Result<usize, String> {
    let dir = folder()?;
    ensure_folder(&dir)?;
    let mut n = 0;
    for (name, text) in BUILT_INS {
        let path = dir.join(name);
        if !path.exists() {
            std::fs::write(path, text).map_err(|e| e.to_string())?;
            n += 1;
        }
    }
    Ok(n)
}

pub fn parse_bench(file: &str, text: &str) -> Result<Bench, String> {
    let mut b: Bench = serde_json::from_str(text).map_err(|e| format!("not a bench: {e}"))?;
    let stem = file.trim_end_matches(".json").to_string();
    if b.id.trim().is_empty() {
        b.id = stem.clone();
    }
    if b.title.trim().is_empty() {
        b.title = b.id.clone();
    }
    if !KINDS.contains(&b.kind.as_str()) {
        return Err(format!("kind must be one of {}", KINDS.join(", ")));
    }
    if b.prompts.is_empty() || b.prompts.len() > MAX_PROMPTS {
        return Err(format!("needs 1 to {MAX_PROMPTS} prompts"));
    }
    if b.repeat == 0 || b.repeat > MAX_REPEAT {
        return Err(format!("repeat must be 1 to {MAX_REPEAT}"));
    }
    for (i, p) in b.prompts.iter().enumerate() {
        let n = i + 1;
        if p.messages.is_empty() || p.messages.iter().any(|m| m["role"].as_str().is_none()) {
            return Err(format!("prompt {n}: messages need a role and content"));
        }
        if p.max_tokens.is_some_and(|t| t == 0 || t > MAX_TOKENS) {
            return Err(format!("prompt {n}: max_tokens must be 1 to {MAX_TOKENS}"));
        }
        let e = p.expect.as_ref();
        match b.kind.as_str() {
            "exact" => {
                let e = e.ok_or(format!("prompt {n}: an exact bench needs \"expect\""))?;
                if let Some(r) = e["regex"].as_str() {
                    regex::RegexBuilder::new(r).size_limit(1 << 20).build().map_err(|err| format!("prompt {n}: bad regex: {err}"))?;
                } else if e["contains"].as_str().is_none() && e["equals"].as_str().is_none() {
                    return Err(format!("prompt {n}: expect needs \"contains\", \"equals\" or \"regex\""));
                }
            }
            "json" => {
                if e.is_some_and(|e| !e["keys"].is_null() && !e["keys"].is_array()) {
                    return Err(format!("prompt {n}: \"keys\" must be a list"));
                }
            }
            "tool_call" => {
                if !p.tools.as_ref().is_some_and(Value::is_array) {
                    return Err(format!("prompt {n}: a tool_call bench needs \"tools\""));
                }
                if e.and_then(|e| e["tool"].as_str()).is_none() {
                    return Err(format!("prompt {n}: expect needs \"tool\""));
                }
            }
            _ => {}
        }
    }
    Ok(b)
}

pub fn list() -> Result<Vec<BenchFile>, String> {
    let dir = folder()?;
    ensure_folder(&dir)?;
    let mut out = Vec::new();
    let mut entries: Vec<_> = std::fs::read_dir(&dir).map_err(|e| e.to_string())?.flatten().collect();
    entries.sort_by_key(|e| e.file_name());
    for entry in entries {
        let name = entry.file_name().to_string_lossy().to_string();
        if !name.to_ascii_lowercase().ends_with(".json") || !entry.file_type().is_ok_and(|t| t.is_file()) {
            continue;
        }
        let parsed = if entry.metadata().map(|m| m.len()).unwrap_or(0) > MAX_FILE {
            Err("larger than 1 MB".to_string())
        } else {
            std::fs::read_to_string(entry.path()).map_err(|e| e.to_string()).and_then(|t| parse_bench(&name, &t))
        };
        match parsed {
            Ok(b) => out.push(BenchFile { file: name, bench: Some(b), error: None }),
            Err(e) => out.push(BenchFile { file: name, bench: None, error: Some(e) }),
        }
    }
    Ok(out)
}

// ── scoring ─────────────────────────────────────────────────────────────────

/// Words of fixed filler text for long-prompt benches: `{{filler:1500}}`.
pub fn expand(text: &str) -> String {
    const WORDS: &[&str] = &["the", "river", "carries", "silt", "from", "high", "valleys", "down", "to", "a", "wide", "delta", "where",
        "farmers", "plant", "rice", "and", "birds", "nest", "in", "reeds", "each", "spring", "floods", "renew", "soil", "while", "towns", "build", "levees"];
    let re = regex::Regex::new(r"\{\{filler:(\d{1,5})\}\}").unwrap();
    re.replace_all(text, |c: &regex::Captures| {
        let n: usize = c[1].parse().unwrap_or(0).min(20000);
        (0..n).map(|i| WORDS[(i * 7 + i / WORDS.len()) % WORDS.len()]).collect::<Vec<_>>().join(" ")
    }).into_owned()
}

/// The answer without any thinking the model wrote inline.
pub fn answer_text(content: &str) -> String {
    let re = regex::Regex::new(r"(?s)<think>.*?</think>").unwrap();
    let mut s = re.replace_all(content, "").into_owned();
    if let Some(i) = s.find("</think>") {
        s = s[i + 8..].to_string();
    }
    s.trim().to_string()
}

pub fn check_exact(answer: &str, expect: &Value) -> Result<(), String> {
    let ignore = expect["ignore_case"].as_bool().unwrap_or(false);
    let norm = |s: &str| if ignore { s.to_lowercase() } else { s.to_string() };
    let short: String = answer.chars().take(120).collect();
    if let Some(r) = expect["regex"].as_str() {
        let re = regex::RegexBuilder::new(r).case_insensitive(ignore).multi_line(false).size_limit(1 << 20).build().map_err(|e| e.to_string())?;
        return if re.is_match(answer) { Ok(()) } else { Err(format!("\"{short}\" does not match /{r}/")) };
    }
    if let Some(c) = expect["contains"].as_str() {
        return if norm(answer).contains(&norm(c)) { Ok(()) } else { Err(format!("\"{short}\" does not contain \"{c}\"")) };
    }
    if let Some(c) = expect["equals"].as_str() {
        let a = norm(answer);
        let a = a.trim().trim_end_matches('.');
        return if a == norm(c).trim() { Ok(()) } else { Err(format!("\"{short}\" is not \"{c}\"")) };
    }
    Err("nothing to check".into())
}

/// JSON in the answer, with or without a ```json fence.
pub fn parse_json_answer(answer: &str) -> Option<Value> {
    let t = answer.trim();
    let t = t.strip_prefix("```json").or_else(|| t.strip_prefix("```")).map(|s| s.trim_end().trim_end_matches("```")).unwrap_or(t).trim();
    serde_json::from_str(t).ok()
}

pub fn check_json(answer: &str, expect: Option<&Value>) -> Result<(), String> {
    let v = parse_json_answer(answer).ok_or_else(|| format!("not JSON: \"{}\"", answer.chars().take(80).collect::<String>()))?;
    let keys: Vec<&str> = expect.and_then(|e| e["keys"].as_array()).map(|k| k.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
    let missing: Vec<&str> = keys.iter().copied().filter(|k| v.get(k).is_none()).collect();
    if missing.is_empty() { Ok(()) } else { Err(format!("JSON without {}", missing.join(", "))) }
}

pub fn check_tool_call(message: &Value, expect: &Value) -> Result<(), String> {
    let want = expect["tool"].as_str().unwrap_or_default();
    let calls = message["tool_calls"].as_array().filter(|c| !c.is_empty())
        .ok_or_else(|| format!("no tool call; answered \"{}\"", message["content"].as_str().unwrap_or("").chars().take(80).collect::<String>()))?;
    let f = &calls[0]["function"];
    let name = f["name"].as_str().unwrap_or("");
    if name != want {
        return Err(format!("called {name}, not {want}"));
    }
    let args: Value = match &f["arguments"] {
        Value::String(s) => serde_json::from_str(s).map_err(|_| format!("{name}: arguments are not JSON"))?,
        v @ Value::Object(_) => v.clone(),
        _ => return Err(format!("{name}: no arguments")),
    };
    let missing: Vec<&str> = expect["args"].as_array().map(|a| a.iter().filter_map(Value::as_str).filter(|k| args.get(k).is_none()).collect()).unwrap_or_default();
    if missing.is_empty() { Ok(()) } else { Err(format!("{name} without {}", missing.join(", "))) }
}

/// Why an answer came back empty; thinking models can spend every token on thinking.
pub fn empty_answer(choice: &Value, max_tokens: Option<u32>) -> String {
    let m = &choice["message"];
    let thought = [m["reasoning_content"].as_str(), m["reasoning"].as_str()].iter().any(|t| t.is_some_and(|t| !t.trim().is_empty()));
    match (choice["finish_reason"].as_str(), thought) {
        (Some("length"), true) => format!("still thinking when it reached max_tokens ({}); give the prompt more tokens", max_tokens.map(|t| t.to_string()).unwrap_or("engine default".into())),
        (Some("length"), false) => "reached max_tokens before answering".into(),
        _ => "the answer was empty".into(),
    }
}

fn median(mut v: Vec<f64>) -> Option<f64> {
    if v.is_empty() {
        return None;
    }
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    Some(v[v.len() / 2])
}

// ── running ─────────────────────────────────────────────────────────────────

pub fn request_body(bench: &Bench, prompt: &BenchPrompt, served: &str, stream: bool) -> Value {
    let messages: Vec<Value> = prompt.messages.iter().map(|m| {
        let mut m = m.clone();
        if let Some(c) = m["content"].as_str() {
            m["content"] = json!(expand(c));
        }
        m
    }).collect();
    let mut body = json!({ "model": served, "messages": messages, "stream": stream, "temperature": 0 });
    if let Some(t) = prompt.max_tokens {
        body["max_tokens"] = json!(t);
    }
    if let Some(tools) = &prompt.tools {
        body["tools"] = tools.clone();
    }
    if stream {
        body["stream_options"] = json!({ "include_usage": true });
    }
    if let Some(extra) = &bench.extra {
        for (k, v) in extra {
            if !matches!(k.as_str(), "model" | "messages" | "stream") {
                body[k] = v.clone();
            }
        }
    }
    body
}

#[derive(Debug, Default, PartialEq)]
pub struct StreamStats {
    pub ttft: Option<f64>,
    pub tokens: Option<f64>,
    pub prompt_tokens: Option<u64>,
    pub engine_tps: Option<f64>,
    pub engine_pps: Option<f64>,
    pub done_at: f64,
    pub error: Option<String>,
}

/// Reads an SSE chat stream as it arrives: the clock starts when the request is sent.
pub struct SseReader {
    buf: Vec<u8>,
    start: Instant,
    pub stats: StreamStats,
}
impl SseReader {
    pub fn new(start: Instant) -> Self {
        Self { buf: Vec::new(), start, stats: StreamStats::default() }
    }
    pub fn feed(&mut self, data: &[u8]) {
        self.buf.extend_from_slice(data);
        while let Some(i) = self.buf.iter().position(|&b| b == b'\n') {
            let line: Vec<u8> = self.buf.drain(..=i).collect();
            let line = String::from_utf8_lossy(&line).trim().to_string();
            let Some(payload) = line.strip_prefix("data:").map(str::trim) else { continue };
            if payload == "[DONE]" {
                continue;
            }
            let Ok(v) = serde_json::from_str::<Value>(payload) else { continue };
            if let Some(msg) = v["error"]["message"].as_str().or_else(|| v["error"].as_str()) {
                self.stats.error = Some(msg.to_string());
            }
            let d = &v["choices"][0]["delta"];
            let text = [d["content"].as_str(), d["reasoning_content"].as_str(), d["reasoning"].as_str()];
            if self.stats.ttft.is_none() && text.iter().any(|t| t.is_some_and(|t| !t.is_empty())) {
                self.stats.ttft = Some(self.start.elapsed().as_secs_f64());
            }
            if let Some(n) = v["usage"]["completion_tokens"].as_f64() {
                self.stats.tokens = Some(n);
            }
            if let Some(n) = v["usage"]["prompt_tokens"].as_u64() {
                self.stats.prompt_tokens = Some(n);
            }
            if let Some(t) = v["timings"]["predicted_per_second"].as_f64() {
                self.stats.engine_tps = Some(t);
            }
            if let Some(t) = v["timings"]["prompt_per_second"].as_f64() {
                self.stats.engine_pps = Some(t);
            }
            if let Some(n) = v["timings"]["predicted_n"].as_f64() {
                self.stats.tokens.get_or_insert(n);
            }
        }
        self.stats.done_at = self.start.elapsed().as_secs_f64();
    }
    /// Generation speed: the engine's own timing when it reports one, else tokens after the
    /// first one over the time after the first one.
    pub fn speeds(&self) -> (Option<f64>, Option<f64>, bool) {
        let s = &self.stats;
        if let Some(t) = s.engine_tps {
            return (Some(t), s.engine_pps, false);
        }
        let gen = match (s.tokens, s.ttft) {
            (Some(n), Some(first)) if n > 1.0 && s.done_at > first => Some((n - 1.0) / (s.done_at - first)),
            _ => None,
        };
        let prompt = match (s.prompt_tokens, s.ttft) {
            (Some(n), Some(first)) if first > 0.0 => Some(n as f64 / first),
            _ => None,
        };
        (gen, prompt, true)
    }
}

fn round(v: Option<f64>, places: i32) -> Option<f64> {
    let f = 10f64.powi(places);
    v.map(|x| (x * f).round() / f)
}

pub fn run(engine_id: &str, served: &str, model_row: &str, bench_id: &str) -> Result<BenchResult, String> {
    let bench = list()?.into_iter().filter_map(|f| f.bench).find(|b| b.id == bench_id)
        .ok_or_else(|| format!("no bench {bench_id}; rescan the benches folder"))?;
    let (engine, url) = crate::local_run::running_engine(engine_id)?;
    let profile = (engine.kind == "llamacpp" && engine.managed).then(|| local_engines::load_settings().profiles.get(engine_id).cloned()).flatten();
    let started = Instant::now();
    let mut result = BenchResult {
        bench: bench.id.clone(), bench_title: bench.title.clone(), kind: bench.kind.clone(), model: model_row.to_string(), served: served.to_string(),
        engine_kind: engine.kind.to_string(), engine_label: engine.label.clone(), engine_version: engine.version.clone(), profile,
        at: chrono::Utc::now().to_rfc3339(), total: bench.prompts.len() as u32, ..Default::default()
    };
    if bench.kind == "speed" {
        let (mut ttft, mut tps, mut pps, mut approx, mut ptoks) = (vec![], vec![], vec![], false, None);
        for _ in 0..bench.repeat {
            for prompt in &bench.prompts {
                let body = serde_json::to_vec(&request_body(&bench, prompt, served, true)).unwrap();
                let t0 = Instant::now();
                let mut sse = SseReader::new(t0);
                let status = std::cell::Cell::new(0u16);
                let mut err_body = Vec::new();
                let r = local_http::stream(&url, "POST", "/v1/chat/completions", &body, RUN_TIMEOUT,
                    &mut |s, _| status.set(s),
                    &mut |d| { if status.get() == 200 { sse.feed(d) } else { err_body.extend_from_slice(d) } true });
                let status = status.get();
                if let Err(e) = r {
                    result.failures.push(e);
                    continue;
                }
                if status != 200 {
                    result.failures.push(format!("HTTP {status}: {}", String::from_utf8_lossy(&err_body).chars().take(200).collect::<String>()));
                    continue;
                }
                if let Some(e) = sse.stats.error.clone() {
                    result.failures.push(e);
                    continue;
                }
                let (g, p, a) = sse.speeds();
                approx |= a;
                ttft.extend(sse.stats.ttft);
                tps.extend(g);
                pps.extend(p);
                ptoks = ptoks.or(sse.stats.prompt_tokens);
            }
        }
        result.ttft_s = round(median(ttft), 2);
        result.tokens_per_s = round(median(tps), 1);
        result.prompt_per_s = round(median(pps), 0);
        result.prompt_tokens = ptoks;
        result.approx = approx;
        if result.tokens_per_s.is_none() && result.error.is_none() {
            result.error = Some(result.failures.first().cloned().unwrap_or_else(|| "the engine reported no speed".into()));
        }
    } else {
        let mut passed = 0;
        for (i, prompt) in bench.prompts.iter().enumerate() {
            let body = serde_json::to_vec(&request_body(&bench, prompt, served, false)).unwrap();
            let outcome = local_http::request(&url, "POST", "/v1/chat/completions", Some(&body), RUN_TIMEOUT).and_then(|resp| {
                let v: Value = serde_json::from_slice(&resp.body).unwrap_or(Value::Null);
                if resp.status != 200 {
                    let msg = v["error"]["message"].as_str().or_else(|| v["error"].as_str()).map(str::to_string)
                        .unwrap_or_else(|| String::from_utf8_lossy(&resp.body).chars().take(200).collect());
                    return Err(format!("HTTP {}: {msg}", resp.status));
                }
                let message = &v["choices"][0]["message"];
                let answer = answer_text(message["content"].as_str().unwrap_or(""));
                if answer.is_empty() && message["tool_calls"].as_array().is_none_or(|c| c.is_empty()) {
                    return Err(empty_answer(&v["choices"][0], prompt.max_tokens));
                }
                let empty = json!({});
                match bench.kind.as_str() {
                    "exact" => check_exact(&answer, prompt.expect.as_ref().unwrap_or(&empty)),
                    "json" => check_json(&answer, prompt.expect.as_ref()),
                    _ => check_tool_call(message, prompt.expect.as_ref().unwrap_or(&empty)),
                }
            });
            match outcome {
                Ok(()) => passed += 1,
                Err(e) => result.failures.push(format!("{}: {e}", i + 1)),
            }
        }
        result.passed = Some(passed);
    }
    result.failures.truncate(5);
    result.seconds = (started.elapsed().as_secs_f64() * 10.0).round() / 10.0;
    remember(&result)?;
    Ok(result)
}

fn results_path() -> Result<PathBuf, String> {
    Ok(local_engines::data_root()?.join("bench-results.json"))
}

pub fn load_results() -> Vec<BenchResult> {
    results_path().ok().and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|t| serde_json::from_str::<Vec<BenchResult>>(&t).ok()).unwrap_or_default()
}

fn remember(result: &BenchResult) -> Result<(), String> {
    let _g = local_engines::FILE_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let mut all = load_results();
    all.push(result.clone());
    let skip = all.len().saturating_sub(KEEP_RESULTS);
    let all: Vec<_> = all.into_iter().skip(skip).collect();
    local_engines::write_json(&results_path()?, &serde_json::to_value(all).unwrap())
}

fn view() -> Result<Value, String> {
    let dir = folder()?;
    Ok(json!({ "folder": dir.display().to_string(), "files": list()?, "results": load_results() }))
}

// ── commands ────────────────────────────────────────────────────────────────

#[tauri::command(async)]
pub fn local_benches(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    view()
}

#[tauri::command(async)]
pub fn local_bench_run(window: tauri::WebviewWindow, engine: String, served: String, model: String, bench: String) -> Result<BenchResult, String> {
    crate::runtime::main_window(&window)?;
    run(&engine, &served, &model, &bench)
}

#[tauri::command(async)]
pub fn local_benches_restore(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    restore_built_ins()?;
    view()
}

/// Opens the benches folder in Explorer, so the owner can add or edit a file.
#[tauri::command(async)]
pub fn local_benches_open(window: tauri::WebviewWindow) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    let dir = folder()?;
    ensure_folder(&dir)?;
    #[cfg(windows)]
    {
        std::process::Command::new("explorer.exe").arg(&dir).spawn().map_err(|e| e.to_string())?;
    }
    #[cfg(not(windows))]
    {
        std::process::Command::new("xdg-open").arg(&dir).spawn().map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_built_in_is_a_valid_bench_of_its_kind() {
        let mut kinds: Vec<String> = BUILT_INS.iter().map(|(f, t)| parse_bench(f, t).unwrap_or_else(|e| panic!("{f}: {e}")).kind).collect();
        kinds.sort();
        kinds.dedup();
        assert_eq!(kinds, vec!["exact", "json", "speed", "tool_call"]);
    }

    #[test]
    fn bad_files_say_why() {
        let e = |t: &str| parse_bench("x.json", t).unwrap_err();
        assert!(e("{").starts_with("not a bench"));
        assert!(e(r#"{"kind":"vibes","prompts":[{"messages":[{"role":"user","content":"x"}]}]}"#).contains("kind must be"));
        assert!(e(r#"{"kind":"exact","prompts":[{"messages":[{"role":"user","content":"x"}]}]}"#).contains("needs \"expect\""));
        assert!(e(r#"{"kind":"exact","prompts":[{"messages":[{"role":"user","content":"x"}],"expect":{"regex":"("}}]}"#).contains("bad regex"));
        assert!(e(r#"{"kind":"tool_call","prompts":[{"messages":[{"role":"user","content":"x"}],"expect":{"tool":"t"}}]}"#).contains("needs \"tools\""));
        assert!(e(r#"{"kind":"speed","repeat":99,"prompts":[{"messages":[{"role":"user","content":"x"}]}]}"#).contains("repeat"));
        let b = parse_bench("my-bench.json", r#"{"kind":"speed","prompts":[{"messages":[{"role":"user","content":"x"}]}]}"#).unwrap();
        assert_eq!((b.id.as_str(), b.title.as_str(), b.repeat), ("my-bench", "my-bench", 1));
    }

    #[test]
    fn answers_are_checked_without_inline_thinking() {
        assert_eq!(answer_text("<think>17*23 is...</think>\n391"), "391");
        assert_eq!(answer_text("half a thought</think> 391"), "391");
        assert!(check_exact("391", &json!({"regex": "\\b391\\b"})).is_ok());
        assert!(check_exact("The answer is 390", &json!({"regex": "\\b391\\b"})).unwrap_err().contains("does not match"));
        assert!(check_exact("canberra.", &json!({"contains": "Canberra", "ignore_case": true})).is_ok());
        assert!(check_exact("Canberra.", &json!({"equals": "Canberra"})).is_ok());
        assert!(check_exact("Sydney", &json!({"equals": "Canberra"})).is_err());
    }

    #[test]
    fn an_empty_answer_says_whether_thinking_ran_out() {
        let c = json!({"finish_reason": "length", "message": {"content": "", "reasoning_content": "Let me think..."}});
        assert!(empty_answer(&c, Some(1024)).starts_with("still thinking when it reached max_tokens (1024)"));
        assert_eq!(empty_answer(&json!({"finish_reason": "length", "message": {"content": ""}}), None), "reached max_tokens before answering");
        assert_eq!(empty_answer(&json!({"finish_reason": "stop", "message": {"content": ""}}), None), "the answer was empty");
    }

    #[test]
    fn json_and_tool_calls() {
        assert!(check_json("```json\n{\"a\":1,\"b\":[]}\n```", Some(&json!({"keys": ["a", "b"]}))).is_ok());
        assert_eq!(check_json("{\"a\":1}", Some(&json!({"keys": ["a", "b"]}))).unwrap_err(), "JSON without b");
        assert!(check_json("Sure! {\"a\":1}", None).unwrap_err().starts_with("not JSON"));
        let call = |name: &str, args: Value| json!({"content": null, "tool_calls": [{"type": "function", "function": {"name": name, "arguments": args}}]});
        let want = json!({"tool": "get_weather", "args": ["city"]});
        assert!(check_tool_call(&call("get_weather", json!("{\"city\":\"Lisbon\"}")), &want).is_ok());
        assert!(check_tool_call(&call("get_weather", json!({"city": "Lisbon"})), &want).is_ok());
        assert_eq!(check_tool_call(&call("search_web", json!("{}")), &want).unwrap_err(), "called search_web, not get_weather");
        assert_eq!(check_tool_call(&call("get_weather", json!("{}")), &want).unwrap_err(), "get_weather without city");
        assert!(check_tool_call(&json!({"content": "It is sunny."}), &want).unwrap_err().starts_with("no tool call"));
    }

    #[test]
    fn stream_timing_prefers_the_engine_and_falls_back_to_the_clock() {
        let start = Instant::now() - Duration::from_millis(500);
        let mut r = SseReader::new(start);
        r.feed(b"data: {\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}\n\ndata: {\"choices\":[{\"delta\":{\"con");
        assert_eq!(r.stats.ttft, None, "a role-only chunk is not a token");
        r.feed(b"tent\":\"Hi\"}}]}\n\ndata: {\"choices\":[],\"usage\":{\"completion_tokens\":41,\"prompt_tokens\":12}}\n\ndata: [DONE]\n\n");
        assert!(r.stats.ttft.unwrap() >= 0.5);
        assert_eq!((r.stats.tokens, r.stats.prompt_tokens), (Some(41.0), Some(12)));
        let (g, _, approx) = r.speeds();
        assert!(approx && g.is_some());
        r.feed(b"data: {\"choices\":[],\"timings\":{\"predicted_per_second\":111.6,\"prompt_per_second\":980.2,\"predicted_n\":41}}\n\n");
        assert_eq!(r.speeds(), (Some(111.6), Some(980.2), false));
        let mut e = SseReader::new(Instant::now());
        e.feed(b"data: {\"error\":{\"message\":\"context too long\"}}\n\n");
        assert_eq!(e.stats.error.as_deref(), Some("context too long"));
    }

    #[test]
    fn requests_expand_filler_and_keep_bench_extras_in_their_lane() {
        let b = parse_bench("x.json", r#"{"kind":"speed","extra":{"model":"evil","temperature":0.7,"chat_template_kwargs":{"enable_thinking":false}},
            "prompts":[{"messages":[{"role":"user","content":"{{filler:12}} end"}],"max_tokens":10}]}"#).unwrap();
        let body = request_body(&b, &b.prompts[0], "qwen3:4b", true);
        assert_eq!(body["model"], "qwen3:4b");
        assert_eq!(body["temperature"], 0.7);
        assert_eq!(body["chat_template_kwargs"]["enable_thinking"], false);
        assert_eq!(body["stream_options"]["include_usage"], true);
        let content = body["messages"][0]["content"].as_str().unwrap();
        assert_eq!(content.split_whitespace().count(), 13);
        assert!(content.ends_with(" end"));
        assert_eq!(median(vec![3.0, 1.0, 2.0]), Some(2.0));
    }

    #[test]
    fn the_folder_gets_built_ins_once_and_keeps_the_owners_changes() {
        let dir = std::env::temp_dir().join(format!("bob-bench-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        ensure_folder(&dir).unwrap();
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), BUILT_INS.len());
        std::fs::remove_file(dir.join("speed-short.json")).unwrap();
        ensure_folder(&dir).unwrap();
        assert!(!dir.join("speed-short.json").exists(), "a deleted built-in stays deleted");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}

#[cfg(test)]
mod this_pc {
    use super::*;

    /// Runs every built-in bench against a real llama-server with the Qwen3.5-9B model.
    /// `BOB_PORTAL_DATA_ROOT=<scratch> cargo test --lib local_bench::this_pc -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn built_ins_against_a_real_engine() {
        assert!(std::env::var_os("BOB_PORTAL_DATA_ROOT").is_some());
        let engines = local_engines::engines_now().unwrap();
        let llama = engines.iter().find(|e| e.kind == "llamacpp").unwrap().id.clone();
        let snap = local_engines::snapshot().unwrap();
        let want = std::env::var("LT_MODEL").unwrap_or_else(|_| "Qwen3.5-9B-UD-Q4_K_XL".into());
        let model = snap["models"].as_array().unwrap().iter().find(|m| m["name"] == want.as_str()).unwrap()["id"].as_str().unwrap().to_string();
        crate::local_run::start(&llama, Some(LaunchProfile { model: model.clone(), ctx: 16384, ngl: 999, port: 0, extra: "--jinja".into(), mmproj: None, opts: Default::default() })).unwrap();
        let served = crate::local_run::running_engine(&llama).unwrap().0.served.first().cloned().unwrap_or(want.clone());
        for f in list().unwrap() {
            let b = f.bench.unwrap();
            let r = run(&llama, &served, &model, &b.id);
            println!("{}: {}", b.id, serde_json::to_string(&r).unwrap());
        }
        crate::local_run::stop(&llama).unwrap();
    }
}
