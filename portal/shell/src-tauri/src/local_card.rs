//! LT6-B: model cards. The Hugging Face repository of a model file comes from where it sits
//! (the HF cache's `models--org--name`, LM Studio's `models\org\name`) or from the GGUF's own
//! source fields. The card is the repository's README: from the HF snapshot when it was
//! downloaded with the weights, else from huggingface.co (kept in `<data root>\model-cards`).
//! Sampling settings the card states (temperature, top-p, ...) are offered in one click.

use crate::local_engines::LaunchOptions;
use regex::Regex;
use serde::Serialize;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::{Duration, SystemTime};

const MAX_CARD: usize = 1 << 20;
const FRESH: Duration = Duration::from_secs(7 * 24 * 3600);

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Card {
    pub repo: Option<String>,
    pub url: Option<String>,
    /// "snapshot", "saved" or "huggingface"; None when there is no card.
    pub source: Option<String>,
    pub text: String,
    pub license: Option<String>,
    pub base_model: Option<String>,
    pub suggested: LaunchOptions,
    /// The repository whose card the suggested settings came from, when not this one.
    pub suggested_from: Option<String>,
    pub note: Option<String>,
}

fn repo_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$").unwrap())
}

pub fn valid_repo(repo: &str) -> bool {
    repo_re().is_match(repo) && !repo.contains("..")
}

/// The repository a model file belongs to.
pub fn repo_for(model_path: &str, source_url: Option<&str>) -> Option<String> {
    let norm = model_path.replace('\\', "/");
    // Hugging Face cache: .../hub/models--org--name/snapshots/<rev>/file.gguf
    if let Some(seg) = norm.split('/').find(|s| s.starts_with("models--")) {
        let rest = &seg["models--".len()..];
        if let Some((org, name)) = rest.split_once("--") {
            let repo = format!("{org}/{name}");
            if valid_repo(&repo) {
                return Some(repo);
            }
        }
    }
    // LM Studio: .../models/<publisher>/<repo>/file.gguf
    let parts: Vec<&str> = norm.split('/').collect();
    if parts.len() >= 4 && parts[parts.len() - 4].eq_ignore_ascii_case("models") {
        let repo = format!("{}/{}", parts[parts.len() - 3], parts[parts.len() - 2]);
        if valid_repo(&repo) {
            return Some(repo);
        }
    }
    let src = source_url?.trim();
    let tail = src.strip_prefix("https://huggingface.co/").or_else(|| src.strip_prefix("http://huggingface.co/")).unwrap_or(src);
    let repo: String = tail.split('/').take(2).collect::<Vec<_>>().join("/");
    valid_repo(&repo).then_some(repo)
}

/// The README in the HF snapshot folder next to the file, if it was downloaded.
fn snapshot_readme(model_path: &str) -> Option<String> {
    let dir = Path::new(model_path).parent()?;
    if !model_path.replace('\\', "/").contains("/snapshots/") {
        return None;
    }
    read_capped(&dir.join("README.md"))
}

fn read_capped(path: &Path) -> Option<String> {
    let meta = std::fs::metadata(path).ok()?;
    if !meta.is_file() || meta.len() as usize > MAX_CARD {
        return None;
    }
    std::fs::read_to_string(path).ok()
}

fn cards_dir() -> Result<PathBuf, String> {
    Ok(crate::local_engines::data_root()?.join("model-cards"))
}

fn saved_path(repo: &str) -> Result<PathBuf, String> {
    Ok(cards_dir()?.join(format!("{}.md", repo.replace('/', "--"))))
}

fn fetch(repo: &str) -> Result<String, String> {
    let url = format!("https://huggingface.co/{repo}/raw/main/README.md");
    let out = crate::local_install::curl()
        .args(["--max-time", "25", "--max-filesize", &MAX_CARD.to_string(), &url])
        .output()
        .map_err(|e| format!("cannot run curl.exe: {e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr);
        return Err(if err.contains("404") { format!("{repo} has no model card on Hugging Face") }
                   else { format!("could not fetch the card for {repo}: {}", err.trim().chars().take(200).collect::<String>()) });
    }
    String::from_utf8(out.stdout).map_err(|_| "the card is not UTF-8 text".into())
}

/// YAML front matter (license, base_model) and the body without it.
pub fn split_front_matter(text: &str) -> (Option<String>, Option<String>, String) {
    let t = text.trim_start_matches('\u{feff}');
    let Some(rest) = t.strip_prefix("---") else { return (None, None, t.to_string()) };
    let Some(end) = rest.find("\n---") else { return (None, None, t.to_string()) };
    let (head, body) = (&rest[..end], &rest[end + 4..]);
    let field = |name: &str| -> Option<String> {
        let mut lines = head.lines();
        while let Some(l) = lines.next() {
            if let Some(v) = l.strip_prefix(&format!("{name}:")) {
                let v = v.trim().trim_matches(['"', '\'']);
                if !v.is_empty() {
                    return Some(v.chars().take(200).collect());
                }
                // A YAML list on the next lines: "- org/name"
                return lines.next().and_then(|n| n.trim().strip_prefix("- ")).map(|x| x.trim().trim_matches(['"', '\'']).to_string());
            }
        }
        None
    };
    (field("license"), field("base_model"), body.trim_start_matches(['\r', '\n']).to_string())
}

/// HTML in cards (badges, tables of images, centered divs) would show as raw tags: drop the tags.
pub fn plain(text: &str) -> String {
    static TAG: OnceLock<Regex> = OnceLock::new();
    static COMMENT: OnceLock<Regex> = OnceLock::new();
    let comment = COMMENT.get_or_init(|| Regex::new(r"(?s)<!--.*?-->").unwrap());
    let tag = TAG.get_or_init(|| Regex::new(r"(?i)</?[a-z][a-z0-9]*(\s[^<>]*)?/?>").unwrap());
    let t = comment.replace_all(text, "");
    let t = tag.replace_all(&t, "");
    let mut out = String::new();
    let mut blank = 0;
    for line in t.lines() {
        if line.trim().is_empty() {
            blank += 1;
            if blank > 1 { continue; }
        } else {
            blank = 0;
        }
        out.push_str(line.trim_end());
        out.push('\n');
    }
    out.trim().to_string()
}

/// Sampling settings a card states, such as "temperature=0.6, top_p=0.95, top_k=20".
pub fn suggested(text: &str) -> LaunchOptions {
    let lower = text.to_lowercase();
    let num = r"\s*(?:=|:|of|to|is|-)?\s*`?(-?[0-9]*\.?[0-9]+)";
    // Cards often list several sets (thinking, instruct, coding): take the value stated most often,
    // the first one on a tie.
    let find = |names: &str| -> Option<f32> {
        let re = Regex::new(&format!(r"(?:^|[^a-z0-9_-]){names}{num}")).ok()?;
        let mut seen: Vec<(String, usize)> = Vec::new();
        for c in re.captures_iter(&lower) {
            let v = c[1].to_string();
            match seen.iter_mut().find(|(x, _)| *x == v) {
                Some((_, n)) => *n += 1,
                None => seen.push((v, 1)),
            }
        }
        let best = seen.iter().map(|(_, n)| *n).max()?;
        seen.iter().find(|(_, n)| *n == best).and_then(|(v, _)| v.parse::<f32>().ok())
    };
    let mut o = LaunchOptions::default();
    o.temp = find(r"(?:temperature|temp)").filter(|v| (0.0..=2.0).contains(v));
    o.top_p = find(r"top[_ -]p").filter(|v| (0.0..=1.0).contains(v));
    o.top_k = find(r"top[_ -]k").filter(|v| (0.0..=1000.0).contains(v) && v.fract() == 0.0).map(|v| v as u32);
    o.min_p = find(r"min[_ -]p").filter(|v| (0.0..=1.0).contains(v));
    o.repeat_penalty = find(r"rep(?:eat|etition)[_ ]penalty").filter(|v| (0.5..=2.0).contains(v));
    o.presence_penalty = find(r"presence[_ ]penalty").filter(|v| (-2.0..=2.0).contains(v));
    o
}

fn build(repo: Option<String>, source: Option<&str>, raw: Option<String>, note: Option<String>) -> Card {
    let (license, base_model, body) = raw.as_deref().map(split_front_matter).unwrap_or((None, None, String::new()));
    let text = plain(&body);
    Card {
        url: repo.as_ref().map(|r| format!("https://huggingface.co/{r}")),
        repo,
        source: raw.as_ref().and(source.map(str::to_string)),
        suggested: suggested(&text),
        suggested_from: None,
        text,
        license,
        base_model,
        note,
    }
}

/// The card for a model file. `refresh` fetches again from Hugging Face. When the card states no
/// sampling settings (GGUF conversions often link to a guide instead), the base model's card is read.
pub fn card(model_path: &str, refresh: bool) -> Result<Card, String> {
    let mut c = card_inner(model_path, refresh)?;
    if c.suggested == LaunchOptions::default() {
        if let Some(base) = c.base_model.clone().filter(|b| valid_repo(b) && Some(b) != c.repo.as_ref()) {
            if let Ok((text, _)) = repo_text(&base, refresh) {
                let (_, _, body) = split_front_matter(&text);
                let s = suggested(&plain(&body));
                if s != LaunchOptions::default() {
                    c.suggested = s;
                    c.suggested_from = Some(base);
                }
            }
        }
    }
    Ok(c)
}

/// A repository's README: the saved copy when fresh, else from Hugging Face (kept).
fn repo_text(repo: &str, refresh: bool) -> Result<(String, &'static str), String> {
    let saved = saved_path(repo)?;
    let fresh = std::fs::metadata(&saved).and_then(|m| m.modified()).ok()
        .and_then(|t| SystemTime::now().duration_since(t).ok()).is_some_and(|age| age < FRESH);
    if !refresh && fresh {
        if let Some(text) = read_capped(&saved) {
            return Ok((text, "saved"));
        }
    }
    let text = fetch(repo)?;
    std::fs::create_dir_all(cards_dir()?).map_err(|e| format!("cannot keep the card: {e}"))?;
    std::fs::write(&saved, &text).map_err(|e| format!("cannot keep the card: {e}"))?;
    Ok((text, "huggingface"))
}

fn card_inner(model_path: &str, refresh: bool) -> Result<Card, String> {
    let path = Path::new(model_path);
    if !path.is_absolute() || !model_path.to_lowercase().ends_with(".gguf") || !path.is_file() {
        return Err("model cards are read for .gguf files on this PC".into());
    }
    let info = crate::local_gguf::read_file(path).ok();
    let repo = repo_for(model_path, info.as_ref().and_then(|i| i.source_url.as_deref()));
    if !refresh {
        if let Some(text) = snapshot_readme(model_path) {
            return Ok(build(repo, Some("snapshot"), Some(text), None));
        }
    }
    let Some(r) = repo.clone() else {
        return Ok(build(None, None, None, Some("BoB cannot tell which Hugging Face repository this file came from.".into())));
    };
    let saved = saved_path(&r)?;
    match repo_text(&r, refresh) {
        Ok((text, source)) => Ok(build(repo, Some(source), Some(text), None)),
        // Offline: an older saved copy is better than nothing.
        Err(e) => match read_capped(&saved) {
            Some(text) => Ok(build(repo, Some("saved"), Some(text), Some(format!("Showing the saved copy: {e}")))),
            None => Ok(build(repo, None, None, Some(e))),
        },
    }
}

#[tauri::command]
pub async fn local_model_card(window: tauri::WebviewWindow, model: String, refresh: bool) -> Result<Card, String> {
    crate::runtime::main_window(&window)?;
    tauri::async_runtime::spawn_blocking(move || card(&model, refresh)).await.map_err(|e| e.to_string())?
}

/// Open the model's page on huggingface.co (only that address shape).
#[tauri::command]
pub fn local_model_page(window: tauri::WebviewWindow, repo: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    if !valid_repo(&repo) {
        return Err("not a Hugging Face repository name".into());
    }
    crate::local_install::open_url(&format!("https://huggingface.co/{repo}"))
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_repository_comes_from_where_the_file_sits_or_what_it_says() {
        assert_eq!(repo_for(r"C:\Users\o\.cache\huggingface\hub\models--unsloth--Inkling-2-Mini-GGUF\snapshots\8078\Inkling-2-Mini-UD-IQ3_XXS.gguf", None).as_deref(), Some("unsloth/Inkling-2-Mini-GGUF"));
        assert_eq!(repo_for(r"C:\Users\o\.lmstudio\models\lmstudio-community\Qwen3-8B-GGUF\Qwen3-8B-Q4_K_M.gguf", None).as_deref(), Some("lmstudio-community/Qwen3-8B-GGUF"));
        assert_eq!(repo_for(r"D:\ai\loose.gguf", Some("https://huggingface.co/Qwen/Qwen3-8B")).as_deref(), Some("Qwen/Qwen3-8B"));
        assert_eq!(repo_for(r"D:\ai\loose.gguf", Some("Qwen/Qwen3-8B")).as_deref(), Some("Qwen/Qwen3-8B"));
        assert_eq!(repo_for(r"D:\ai\loose.gguf", Some("https://example.com/x")), None);
        assert_eq!(repo_for(r"D:\ai\loose.gguf", None), None);
        assert!(!valid_repo("../etc"));
        assert!(!valid_repo("a/b/c"));
        assert!(!valid_repo("a/.."));
    }

    #[test]
    fn front_matter_html_and_suggested_settings() {
        let raw = "---\nlicense: apache-2.0\nbase_model:\n- Qwen/Qwen3-8B\ntags: [x]\n---\n\n<div align=\"center\"><img src=\"x.png\"/></div>\n\n# Qwen3\n\n<!-- hidden -->\nFor thinking mode use `temperature=0.6`, `top_p=0.95`, top_k=20 and min_p = 0.\nRepetition penalty of 1.05.\n";
        let (license, base, body) = split_front_matter(raw);
        assert_eq!((license.as_deref(), base.as_deref()), (Some("apache-2.0"), Some("Qwen/Qwen3-8B")));
        let text = plain(&body);
        assert!(text.starts_with("# Qwen3") && !text.contains('<') && !text.contains("hidden"), "{text}");
        let s = suggested(&text);
        assert_eq!((s.temp, s.top_p, s.top_k, s.min_p, s.repeat_penalty), (Some(0.6), Some(0.95), Some(20), Some(0.0), Some(1.05)));
        assert_eq!(suggested("nothing here, temperature unknown"), LaunchOptions::default());
        assert_eq!(suggested("temperature 7").temp, None, "out of range is ignored");
        // The Qwen3.5 card: a speculative flag is not top-k; the most stated set wins.
        let qwen = "--speculative-eagle-topk 1
- thinking: `temperature=1.0, top_p=0.95, top_k=20, min_p=0.0, presence_penalty=1.5`
- coding: `temperature=0.6, top_p=0.95, top_k=20`
    temperature=1.0,
    presence_penalty=1.5,";
        let s = suggested(qwen);
        assert_eq!((s.temp, s.top_p, s.top_k, s.min_p, s.presence_penalty), (Some(1.0), Some(0.95), Some(20), Some(0.0), Some(1.5)));
    }

    #[test]
    fn launch_options_become_llama_server_flags() {
        let o = LaunchOptions { flash_attn: Some("on".into()), cache_k: Some("q8_0".into()), cache_v: Some("q8_0".into()), threads: Some(8),
            parallel: Some(2), n_cpu_moe: Some(0), no_mmap: true, reasoning_budget: Some(0), temp: Some(0.6), top_k: Some(20), ..Default::default() };
        assert_eq!(o.args().unwrap().join(" "), "--flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 --threads 8 --parallel 2 --n-cpu-moe 0 --reasoning-budget 0 --temp 0.6 --top-k 20 --no-mmap --jinja");
        assert_eq!(LaunchOptions::default().args().unwrap(), vec!["--jinja"]);
        assert_eq!(LaunchOptions { jinja: Some(false), ..Default::default() }.args().unwrap(), vec!["--no-jinja"]);
        assert!(LaunchOptions { cache_k: Some("q3".into()), ..Default::default() }.args().is_err());
        assert!(LaunchOptions { flash_attn: Some("yes".into()), ..Default::default() }.args().is_err());
        assert!(LaunchOptions { top_p: Some(1.5), ..Default::default() }.args().is_err());
        assert!(LaunchOptions { parallel: Some(0), ..Default::default() }.args().is_err());
    }

    /// `cargo test --lib local_card::tests::this_pc -- --ignored --nocapture` with LT_CARD_MODEL=<a .gguf path>.
    #[test]
    #[ignore]
    fn this_pc_card() {
        let c = card(&std::env::var("LT_CARD_MODEL").unwrap(), false).unwrap();
        println!("repo {:?} source {:?} license {:?} base {:?} note {:?}", c.repo, c.source, c.license, c.base_model, c.note);
        println!("suggested {:?} from {:?}", c.suggested, c.suggested_from);
        println!("{}", c.text.chars().take(800).collect::<String>());
    }
}
