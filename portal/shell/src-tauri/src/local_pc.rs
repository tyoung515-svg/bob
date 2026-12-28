//! LT5: the Local tab as a PC request (`pc.local`), so Bob's Assistant can use it through the
//! same approvals and signed receipts as every other PC action. One operation, an `action`:
//!
//! - `status`  read: engines, chat models on disk, live numbers, the link, benches, an install
//! - `start` / `stop` an engine, `test` a model, run a `bench`: reversible; they follow the PC mode
//! - `install` llama.cpp: always asks the owner on this PC (never automatic, never by phone)
//! - `link` (LT6-C): without `plugin`, read the OpenDeck engines BoB could link; with one, link it

use crate::local_engines::{self, LaunchProfile};
use serde_json::{json, Value};

pub const ACTIONS: &[&str] = &["status", "start", "stop", "test", "bench", "install", "link"];
const FIELDS: &[&str] = &["action", "engine", "model", "bench", "flavour", "plugin"];
const MAX_TEXT: usize = 1024;
const MAX_MODELS: usize = 60;
const MAX_BENCH_RESULTS: usize = 20;

pub fn action(args: &Value) -> &str {
    args["action"].as_str().unwrap_or("")
}

/// The same rules core checks before it stores a request.
pub fn validate(args: &Value) -> Result<(), String> {
    let o = args.as_object().ok_or("Local model arguments must be an object")?;
    if let Some(k) = o.keys().find(|k| !FIELDS.contains(&k.as_str())) {
        return Err(format!("Unknown local model argument: {k}"));
    }
    for (k, v) in o {
        let s = v.as_str().ok_or_else(|| format!("{k} must be text"))?;
        if s.is_empty() || s.len() > MAX_TEXT || s.chars().any(char::is_control) {
            return Err(format!("{k} is empty, too long or has control characters"));
        }
    }
    let a = action(args);
    let need: &[&str] = match a {
        "status" => &[],
        "start" | "stop" => &["engine"],
        "test" => &["engine", "model"],
        "bench" => &["engine", "model", "bench"],
        "install" => &["flavour"],
        "link" => &[],
        _ => return Err(format!("Unknown local model action; use one of {}", ACTIONS.join(", "))),
    };
    let allowed: &[&str] = match a {
        "status" => &["action"],
        "start" => &["action", "engine", "model"],
        "stop" => &["action", "engine"],
        "test" => &["action", "engine", "model"],
        "bench" => &["action", "engine", "model", "bench"],
        "link" => &["action", "plugin"],
        _ => &["action", "flavour"],
    };
    if let Some(k) = need.iter().find(|k| !o.contains_key(**k)) {
        return Err(format!("{a} needs {k}"));
    }
    if let Some(k) = o.keys().find(|k| !allowed.contains(&k.as_str())) {
        return Err(format!("{a} does not take {k}"));
    }
    Ok(())
}

pub fn is_read(args: &Value) -> bool {
    validate(args).is_ok() && (action(args) == "status" || action(args) == "link" && args.get("plugin").is_none())
}

/// Installing software always needs the owner at this PC.
pub fn always_ask(args: &Value) -> Option<&'static str> {
    if validate(args).is_err() {
        return Some("These local model arguments are not valid.");
    }
    (action(args) == "install").then_some("Installing an engine downloads and adds software to this PC. It always needs your approval here, even in PC yolo.")
}

/// The grant key for "Allow for this task": per action, so allowing tests does not allow installs.
pub fn action_key(args: &Value) -> String {
    format!("pc.local:{}", action(args))
}

// ── doing it ────────────────────────────────────────────────────────────────

fn models_of(snap: &Value) -> Vec<Value> {
    snap["models"].as_array().cloned().unwrap_or_default()
}

/// A model row by its id, file name or name, optionally one the engine can run.
fn find_model(snap: &Value, wanted: &str, engine: Option<&str>) -> Option<Value> {
    let lower = wanted.to_lowercase();
    let runs = |m: &Value| engine.is_none_or(|e| m["runs_in"].as_array().is_some_and(|r| r.iter().any(|x| x["engine"] == e)));
    let models = models_of(snap);
    models.iter().find(|m| m["id"] == wanted && runs(m))
        .or_else(|| models.iter().find(|m| m["name"].as_str().is_some_and(|n| n.to_lowercase() == lower) && runs(m)))
        .or_else(|| models.iter().find(|m| m["runs_in"].as_array().is_some_and(|r| r.iter().any(|x| x["served_as"] == wanted && engine.is_none_or(|e| x["engine"] == e)))))
        .cloned()
}

/// The row id a served model belongs to (for results), or the served name itself.
fn row_for_served(snap: &Value, engine: &str, served: &str) -> String {
    find_model(snap, served, Some(engine)).and_then(|m| m["id"].as_str().map(str::to_string)).unwrap_or_else(|| served.to_string())
}

pub fn profile_for(model: &Value, previous: Option<&LaunchProfile>) -> LaunchProfile {
    let path = model["id"].as_str().unwrap_or_default().to_string();
    if let Some(p) = previous.filter(|p| p.model == path) {
        return p.clone();
    }
    let ctx = model["context_length"].as_u64().map(|c| c.min(32768) as u32).unwrap_or(8192).max(512);
    LaunchProfile { model: path, ctx, ngl: 999, port: 0, extra: previous.map(|p| p.extra.clone()).unwrap_or_default(), mmproj: None, opts: Default::default() }
}

/// What Bob reads: short, never paths to secrets, well under the receipt limit.
pub fn summary(snap: &Value, telemetry: &Value, link: &Value, benches: &[Value], install: &Value) -> Value {
    let engines: Vec<Value> = snap["engines"].as_array().map(|a| a.iter().map(|e| json!({
        "id": e["id"], "kind": e["kind"], "label": e["label"], "installed": e["installed"], "running": e["running"],
        "started_by_bob": e["managed"], "url": e["url"], "serving": e["served"], "exit": e["exit"],
    })).collect()).unwrap_or_default();
    let tests = snap["tests"].as_array().cloned().unwrap_or_default();
    let chat: Vec<Value> = models_of(snap).into_iter().filter(|m| m["role"] == "chat").take(MAX_MODELS).map(|m| {
        let last = tests.iter().filter(|t| t["model"] == m["id"]).max_by_key(|t| t["at"].as_str().unwrap_or("").to_string());
        json!({
            "id": m["id"], "name": m["name"], "quant": m["quant"], "size_gb": m["size_bytes"].as_f64().map(|b| (b / 1e8).round() / 10.0),
            "context": m["context_length"], "runs_in": m["runs_in"], "loaded_in": m["loaded_in"],
            "last_test": last.map(|t| json!({ "ok": t["ok"], "tokens_per_s": t["tokens_per_s"], "error": t["error"], "at": t["at"] })),
        })
    }).collect();
    let total = models_of(snap).iter().filter(|m| m["role"] == "chat").count();
    json!({
        "engines": engines,
        "chat_models": chat,
        "chat_models_total": total,
        "gpus": telemetry["gpus"], "ram_used_gb": telemetry["ram_used_gb"], "ram_total_gb": telemetry["ram_total_gb"], "cpu": telemetry["cpu"],
        "engine_metrics": telemetry["engines"],
        "link_to_bob": { "enabled": link["enabled"], "running": link["running"], "models": link["models"], "default_model": link["default_model"] },
        "benches": benches,
        "install": install,
    })
}

pub fn perform(args: &Value) -> Result<Value, String> {
    validate(args)?;
    let a = action(args);
    let s = |k: &str| args[k].as_str().unwrap_or_default().to_string();
    match a {
        "status" => {
            let snap = local_engines::snapshot()?;
            let benches: Vec<Value> = crate::local_bench::list().unwrap_or_default().into_iter().filter_map(|f| f.bench)
                .map(|b| json!({ "id": b.id, "title": b.title, "kind": b.kind })).collect();
            let mut results = crate::local_bench::load_results();
            results.reverse();
            let recent: Vec<Value> = results.into_iter().take(MAX_BENCH_RESULTS).map(|r| json!({
                "bench": r.bench, "served": r.served, "engine": r.engine_label, "at": r.at, "passed": r.passed, "total": r.total,
                "tokens_per_s": r.tokens_per_s, "ttft_s": r.ttft_s, "error": r.error })).collect();
            let mut out = summary(&snap, &crate::local_run::telemetry(), &crate::local_relay::status(), &benches, &crate::local_install::status());
            out["recent_bench_results"] = json!(recent);
            Ok(json!({ "status": "done", "local": out }))
        }
        "start" => {
            let engine = s("engine");
            let snap = local_engines::snapshot()?;
            let kind = snap["engines"].as_array().and_then(|e| e.iter().find(|x| x["id"] == engine.as_str())).map(|e| e["kind"].clone())
                .ok_or_else(|| format!("No engine {engine} on this PC; read the status for engine ids"))?;
            let profile = if kind == "llamacpp" {
                let wanted = args["model"].as_str().ok_or("Starting llama.cpp needs a model (its id or name from the status)")?;
                let m = find_model(&snap, wanted, Some(&engine)).ok_or_else(|| format!("No model {wanted} that {engine} can run"))?;
                if m["role"] != "chat" {
                    return Err(format!("{wanted} is not a chat model"));
                }
                Some(profile_for(&m, local_engines::load_settings().profiles.get(&engine)))
            } else {
                None
            };
            crate::local_run::start(&engine, profile.clone())?;
            let after = local_engines::engines_now()?.into_iter().find(|e| e.id == engine);
            Ok(json!({ "status": "done", "engine": engine, "running": after.as_ref().map(|e| e.running), "url": after.as_ref().and_then(|e| e.url.clone()),
                "serving": after.map(|e| e.served).unwrap_or_default(), "profile": profile }))
        }
        "stop" => {
            crate::local_run::stop(&s("engine"))?;
            Ok(json!({ "status": "done", "engine": s("engine"), "running": false }))
        }
        "test" => {
            let snap = local_engines::snapshot()?;
            let (engine, served) = (s("engine"), s("model"));
            let r = crate::local_run::test(&engine, &served, &row_for_served(&snap, &engine, &served))?;
            Ok(json!({ "status": if r.ok { "done" } else { "failed" }, "test": r }))
        }
        "bench" => {
            let snap = local_engines::snapshot()?;
            let (engine, served) = (s("engine"), s("model"));
            let r = crate::local_bench::run(&engine, &served, &row_for_served(&snap, &engine, &served), &s("bench"))?;
            Ok(json!({ "status": "done", "bench": r }))
        }
        "link" => {
            let mut settings = local_engines::load_settings();
            let found = crate::local_linked::scan(&settings.linked_engines);
            let Some(plugin) = args["plugin"].as_str() else {
                let list: Vec<Value> = found.iter().map(|c| json!({
                    "plugin": c.plugin, "name": c.engine.as_ref().map(|e| e.name.clone()), "port": c.engine.as_ref().map(|e| e.port),
                    "engine": c.engine.as_ref().map(|e| crate::local_linked::id_for(&e.name)), "linked": c.linked,
                    "can_link": c.engine.is_some() && c.note.is_none() && c.exists && !c.linked,
                    "note": c.note.clone().or_else(|| (!c.exists && c.engine.is_some()).then(|| "its program is not on this PC".to_string())),
                })).collect();
                return Ok(json!({ "status": "done", "opendeck": list,
                    "note": "Link one with action link and its plugin. Linked engines are started and stopped like the others." }));
            };
            let c = found.into_iter().find(|c| c.plugin == plugin).ok_or_else(|| format!("No OpenDeck engine {plugin}; read the list with action link"))?;
            let id = c.engine.as_ref().map(|e| crate::local_linked::id_for(&e.name));
            if c.linked {
                return Ok(json!({ "status": "done", "engine": id, "note": "Already linked." }));
            }
            let engine = match (c.engine, c.note) {
                (Some(e), None) if c.exists => e,
                (_, Some(note)) => return Err(format!("{plugin} cannot be linked: {note}")),
                _ => return Err(format!("{plugin} cannot be linked: its program is not on this PC")),
            };
            let _g = local_engines::FILE_LOCK.lock().unwrap_or_else(|e| e.into_inner());
            settings.linked_engines.push(engine.clone());
            local_engines::save_settings(settings)?;
            Ok(json!({ "status": "done", "engine": id, "name": engine.name, "port": engine.port,
                "note": "Linked. Start it with action start and this engine id." }))
        }
        _ => {
            let offer = crate::local_install::offer()?;
            let p = crate::local_install::start(&offer.tag, &s("flavour"))?;
            Ok(json!({ "status": "done", "install": p,
                "note": "Installing in the background. Read the status for progress; the engine appears when it is done." }))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn arguments_are_checked_per_action() {
        assert!(validate(&json!({"action": "status"})).is_ok());
        assert!(validate(&json!({"action": "bench", "engine": "llamacpp-1", "model": "q", "bench": "speed-short"})).is_ok());
        assert!(validate(&json!({"action": "install", "flavour": "cuda-13.5"})).is_ok());
        assert_eq!(validate(&json!({"action": "status", "engine": "x"})).unwrap_err(), "status does not take engine");
        assert_eq!(validate(&json!({"action": "test", "engine": "x"})).unwrap_err(), "test needs model");
        assert!(validate(&json!({"action": "format_disk"})).unwrap_err().starts_with("Unknown local model action"));
        assert!(validate(&json!({"action": "stop", "engine": "x", "path": "C:/"})).unwrap_err().starts_with("Unknown local model argument"));
        assert!(validate(&json!({"action": "stop", "engine": 3})).is_err());
        assert!(validate(&json!({"action": "stop", "engine": "a\nb"})).is_err());
        assert!(validate(&json!({"action": "stop", "engine": "x".repeat(1025)})).is_err());
        assert!(validate(&json!([])).is_err());
    }

    #[test]
    fn only_status_is_a_read_and_install_always_asks() {
        assert!(is_read(&json!({"action": "status"})));
        assert!(!is_read(&json!({"action": "stop", "engine": "x"})));
        assert!(always_ask(&json!({"action": "install", "flavour": "cpu"})).is_some());
        assert!(always_ask(&json!({"action": "start", "engine": "ollama"})).is_none());
        assert!(always_ask(&json!({"action": "nope"})).is_some(), "invalid arguments never run automatically");
        assert_eq!(action_key(&json!({"action": "test"})), "pc.local:test");
    }

    fn snap() -> Value {
        json!({
            "engines": [{ "id": "llamacpp-1", "kind": "llamacpp", "label": "llama.cpp b12900", "installed": true, "running": true, "managed": true,
                "url": "http://127.0.0.1:8100", "served": ["Qwen3.5-9B-UD-Q4_K_XL"], "exit": null, "path": "C:\\secret\\llama-server.exe" }],
            "models": [
                { "id": "C:\\m\\Qwen3.5-9B-UD-Q4_K_XL.gguf", "name": "Qwen3.5-9B-UD-Q4_K_XL", "role": "chat", "quant": "UD-Q4_K_XL", "size_bytes": 5.97e9,
                  "context_length": 262144, "runs_in": [{ "engine": "llamacpp-1", "served_as": "Qwen3.5-9B-UD-Q4_K_XL" }], "loaded_in": ["llamacpp-1"] },
                { "id": "C:\\m\\bge-m3.gguf", "name": "bge-m3", "role": "embedding", "runs_in": [{ "engine": "llamacpp-1", "served_as": null }] },
            ],
            "tests": [{ "model": "C:\\m\\Qwen3.5-9B-UD-Q4_K_XL.gguf", "ok": true, "tokens_per_s": 111.6, "error": null, "at": "2026-12-01T10:00:00Z" }],
        })
    }

    #[test]
    fn the_status_is_short_and_has_what_bob_needs() {
        let out = summary(&snap(), &json!({"gpus": [{"name": "RTX"}], "cpu": 3, "engines": []}), &json!({"enabled": true, "models": []}), &[], &Value::Null);
        assert_eq!(out["engines"][0]["serving"][0], "Qwen3.5-9B-UD-Q4_K_XL");
        assert!(out["engines"][0].get("path").is_none(), "no executable paths");
        assert_eq!(out["chat_models"].as_array().unwrap().len(), 1, "embedding models are left out");
        assert_eq!(out["chat_models"][0]["size_gb"], 6.0);
        assert_eq!(out["chat_models"][0]["last_test"]["tokens_per_s"], 111.6);
        assert_eq!(out["link_to_bob"]["enabled"], true);
    }

    #[test]
    fn models_are_found_by_id_name_or_served_name_and_get_a_capped_profile() {
        let s = snap();
        let by_name = find_model(&s, "qwen3.5-9b-ud-q4_k_xl", Some("llamacpp-1")).unwrap();
        assert_eq!(by_name["id"], "C:\\m\\Qwen3.5-9B-UD-Q4_K_XL.gguf");
        assert!(find_model(&s, "Qwen3.5-9B-UD-Q4_K_XL", Some("ollama")).is_none());
        assert_eq!(row_for_served(&s, "llamacpp-1", "Qwen3.5-9B-UD-Q4_K_XL"), "C:\\m\\Qwen3.5-9B-UD-Q4_K_XL.gguf");
        assert_eq!(row_for_served(&s, "ollama", "qwen3:4b"), "qwen3:4b");
        let p = profile_for(&by_name, None);
        assert_eq!((p.ctx, p.ngl, p.port), (32768, 999, 0));
        let prev = LaunchProfile { model: p.model.clone(), ctx: 65536, ngl: 40, port: 8200, extra: "--jinja".into(), mmproj: None, opts: Default::default() };
        assert_eq!(profile_for(&by_name, Some(&prev)), prev, "the owner's last settings for this model");
        let other = LaunchProfile { model: "C:\\other.gguf".into(), ..prev.clone() };
        assert_eq!(profile_for(&by_name, Some(&other)).extra, "--jinja");
    }

    /// `cargo test --lib local_pc::tests::this_pc -- --ignored --nocapture`: the real status.
    #[test]
    #[ignore]
    fn this_pc_status_is_small() {
        let out = perform(&json!({"action": "status"})).unwrap();
        let bytes = serde_json::to_vec(&out).unwrap().len();
        println!("status {} bytes, {} engines, {} of {} chat models", bytes, out["local"]["engines"].as_array().unwrap().len(),
            out["local"]["chat_models"].as_array().unwrap().len(), out["local"]["chat_models_total"]);
        println!("{}", serde_json::to_string(&out["local"]["engines"]).unwrap().chars().take(600).collect::<String>());
        assert!(bytes < 96 * 1024, "{bytes} bytes");
    }

    /// LT_PC_ENGINE=<llama.cpp engine id> LT_PC_MODEL=<model name>: start, test, bench, stop.
    #[test]
    #[ignore]
    fn this_pc_start_test_bench_stop() {
        let (engine, model) = (std::env::var("LT_PC_ENGINE").unwrap(), std::env::var("LT_PC_MODEL").unwrap());
        let started = perform(&json!({"action": "start", "engine": engine, "model": model})).unwrap();
        println!("start {}", started);
        let served = started["serving"][0].as_str().unwrap_or(&model).to_string();
        let test = perform(&json!({"action": "test", "engine": engine, "model": served}));
        println!("test {:?}", test.as_ref().map(|t| t["test"].to_string()));
        let bench = perform(&json!({"action": "bench", "engine": engine, "model": served, "bench": "speed-short"}));
        println!("bench {:?}", bench.as_ref().map(|b| json!({"tps": b["bench"]["tokens_per_s"], "ttft": b["bench"]["ttft_s"], "error": b["bench"]["error"]}).to_string()));
        println!("stop {}", perform(&json!({"action": "stop", "engine": engine})).unwrap());
        assert!(test.unwrap()["status"] == "done");
        assert!(bench.is_ok());
    }

    /// BOB_PORTAL_DATA_ROOT=<scratch> cargo test --lib local_pc::tests::this_pc_link -- --ignored --nocapture
    #[test]
    #[ignore]
    fn this_pc_link_from_opendeck() {
        let list = perform(&json!({"action":"link"})).unwrap();
        println!("{}", serde_json::to_string_pretty(&list["opendeck"]).unwrap());
        let one = perform(&json!({"action":"link","plugin":"local.myengine.toggle"})).unwrap();
        println!("{one}");
        let again = perform(&json!({"action":"link","plugin":"local.myengine.toggle"})).unwrap();
        assert_eq!(again["note"], "Already linked.");
        let engines = local_engines::engines_now().unwrap();
        let e = engines.iter().find(|e| e.id == one["engine"].as_str().unwrap()).unwrap();
        println!("engine {} kind {} installed {} running {} url {:?}", e.id, e.kind, e.installed, e.running, e.url);
        assert!(perform(&json!({"action":"link","plugin":"local.displaymode.toggle"})).is_err());
    }
}
