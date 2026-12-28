//! LT5: BoB sets up an engine. llama.cpp is installed from its official GitHub releases into
//! `%LOCALAPPDATA%\BoB\engines\llama.cpp-<build>-<flavour>`; every zip is checked against the
//! sha256 digest GitHub publishes for it before it is unpacked. Ollama and LM Studio have
//! their own installers: BoB opens their official download pages.
//!
//! Downloads use Windows' own curl.exe and tar.exe from System32 (HTTPS only, redirects
//! too). Nothing is installed without the owner pressing Install (or confirming Bob's request).

use serde::Serialize;
use serde_json::{json, Value};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

const REPO: &str = "ggml-org/llama.cpp";
const RELEASES_URL: &str = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10";
pub const OLLAMA_PAGE: &str = "https://ollama.com/download/windows";
pub const LMSTUDIO_PAGE: &str = "https://lmstudio.ai/download";
const MAX_LISTING: usize = 8 << 20;

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Asset {
    pub name: String,
    pub url: String,
    pub size: u64,
    pub sha256: String,
}

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Flavour {
    /// "cuda-13.5", "vulkan", "cpu"
    pub id: String,
    pub label: String,
    pub assets: Vec<Asset>,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, PartialEq)]
pub struct Offer {
    pub tag: String,
    pub published_at: String,
    pub flavours: Vec<Flavour>,
    pub recommended: Option<String>,
    /// Builds BoB installed before (folder names).
    pub installed: Vec<String>,
}

fn system32(exe: &str) -> PathBuf {
    let root = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
    root.join("System32").join(exe)
}

fn hidden(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    cmd
}

pub(crate) fn curl() -> Command {
    let mut c = Command::new(system32("curl.exe"));
    c.args(["--fail", "--silent", "--show-error", "--location", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
        "--retry", "2", "--connect-timeout", "20", "-H", "User-Agent: BoB-local-engines"]);
    hidden(&mut c);
    c
}

pub fn engines_root() -> Result<PathBuf, String> {
    std::env::var_os("LOCALAPPDATA").map(|d| PathBuf::from(d).join("BoB").join("engines")).ok_or_else(|| "LOCALAPPDATA is not set".into())
}

// ── what is on offer ────────────────────────────────────────────────────────

fn asset_of(a: &Value, tag: &str) -> Option<Asset> {
    let name = a["name"].as_str()?.to_string();
    let url = a["browser_download_url"].as_str()?.to_string();
    // Only this repository's release downloads, for this build.
    if url != format!("https://github.com/{REPO}/releases/download/{tag}/{name}") {
        return None;
    }
    let sha = a["digest"].as_str()?.strip_prefix("sha256:")?.to_ascii_lowercase();
    if sha.len() != 64 || !sha.bytes().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    Some(Asset { name, url, size: a["size"].as_u64()?, sha256: sha })
}

/// The newest build with Windows x64 downloads. Assets without a published digest are left out.
pub fn parse_releases(v: &Value) -> Option<(String, String, Vec<Flavour>)> {
    let build = regex::Regex::new(r"^b\d{1,7}$").unwrap();
    for r in v.as_array()? {
        let tag = r["tag_name"].as_str().unwrap_or("");
        if !build.is_match(tag) || r["draft"].as_bool() == Some(true) {
            continue;
        }
        let assets: Vec<Asset> = r["assets"].as_array().map(|a| a.iter().filter_map(|x| asset_of(x, tag)).collect()).unwrap_or_default();
        let main = regex::Regex::new(&format!(r"^llama-{tag}-bin-win-(cuda-(\d+)\.(\d+)|vulkan|cpu)-x64\.zip$")).unwrap();
        let mut flavours = Vec::new();
        for a in &assets {
            let Some(c) = main.captures(&a.name) else { continue };
            let id = c[1].to_string();
            let mut parts = vec![a.clone()];
            let label = if let (Some(maj), Some(min)) = (c.get(2), c.get(3)) {
                let runtime = format!("cudart-llama-bin-win-cuda-{}.{}-x64.zip", maj.as_str(), min.as_str());
                let Some(rt) = assets.iter().find(|x| x.name == runtime) else { continue };
                parts.push(rt.clone());
                format!("NVIDIA CUDA {}.{}", maj.as_str(), min.as_str())
            } else if id == "vulkan" {
                "Vulkan (AMD, Intel, NVIDIA)".into()
            } else {
                "CPU only".into()
            };
            let size = parts.iter().map(|p| p.size).sum();
            flavours.push(Flavour { id, label, assets: parts, size });
        }
        if !flavours.is_empty() {
            flavours.sort_by_key(|f| (!f.id.starts_with("cuda"), f.id != "vulkan", std::cmp::Reverse(cuda_version(&f.id))));
            return Some((tag.to_string(), r["published_at"].as_str().unwrap_or("").to_string(), flavours));
        }
    }
    None
}

fn cuda_version(id: &str) -> (u32, u32) {
    id.strip_prefix("cuda-").and_then(|v| v.split_once('.')).map(|(a, b)| (a.parse().unwrap_or(0), b.parse().unwrap_or(0))).unwrap_or((0, 0))
}

/// "CUDA Version: 13.0" from nvidia-smi's banner: the newest CUDA the driver runs.
pub fn driver_cuda(banner: &str) -> Option<(u32, u32)> {
    // Older drivers print "CUDA Version: 13.0", newer ones "CUDA UMD Version: 13.5".
    let re = regex::Regex::new(r"CUDA(?: UMD)? Version:\s*(\d+)\.(\d+)").unwrap();
    re.captures(banner).map(|c| (c[1].parse().unwrap_or(0), c[2].parse().unwrap_or(0)))
}

/// NVIDIA: the newest CUDA build the driver can run. Otherwise Vulkan, then CPU.
pub fn recommend(flavours: &[Flavour], cuda: Option<(u32, u32)>) -> Option<String> {
    if let Some(max) = cuda {
        if let Some(f) = flavours.iter().filter(|f| f.id.starts_with("cuda-") && cuda_version(&f.id) <= max).max_by_key(|f| cuda_version(&f.id)) {
            return Some(f.id.clone());
        }
    }
    ["vulkan", "cpu"].iter().find(|id| flavours.iter().any(|f| f.id == **id)).map(|s| s.to_string())
}

fn nvidia_banner() -> Option<String> {
    let exe = crate::local_run::nvidia_smi_path()?;
    let mut cmd = Command::new(exe);
    hidden(&mut cmd).stdin(Stdio::null()).stderr(Stdio::null());
    cmd.output().ok().map(|o| String::from_utf8_lossy(&o.stdout).into_owned())
}

fn installed_builds() -> Vec<String> {
    let Ok(root) = engines_root() else { return vec![] };
    let mut out: Vec<String> = std::fs::read_dir(root).map(|r| r.flatten()
        .filter(|e| e.path().join(crate::local_engines::exe_name("llama-server")).is_file())
        .map(|e| e.file_name().to_string_lossy().into_owned()).collect()).unwrap_or_default();
    out.sort();
    out
}

pub fn offer() -> Result<Offer, String> {
    let out = curl().args(["-H", "Accept: application/vnd.github+json", RELEASES_URL]).stdin(Stdio::null()).output()
        .map_err(|e| format!("cannot run curl.exe: {e}"))?;
    if !out.status.success() {
        return Err(format!("cannot read llama.cpp releases: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    if out.stdout.len() > MAX_LISTING {
        return Err("the release list is too large".into());
    }
    let v: Value = serde_json::from_slice(&out.stdout).map_err(|_| "GitHub answered with something that is not a release list")?;
    let (tag, published_at, flavours) = parse_releases(&v).ok_or("no llama.cpp build with checked Windows downloads right now")?;
    let recommended = recommend(&flavours, nvidia_banner().as_deref().and_then(driver_cuda));
    Ok(Offer { tag, published_at, flavours, recommended, installed: installed_builds() })
}

// ── installing ──────────────────────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, Default)]
pub struct Progress {
    pub tag: String,
    pub flavour: String,
    /// downloading | checking | unpacking | done | failed | cancelled
    pub stage: String,
    pub file: Option<String>,
    pub done_bytes: u64,
    pub total_bytes: u64,
    pub path: Option<String>,
    pub error: Option<String>,
}

struct Job {
    progress: Arc<Mutex<Progress>>,
    cancel: Arc<AtomicBool>,
}

static JOB: Mutex<Option<Job>> = Mutex::new(None);

pub fn status() -> Value {
    match JOB.lock().unwrap().as_ref() {
        Some(j) => serde_json::to_value(j.progress.lock().unwrap().clone()).unwrap(),
        None => Value::Null,
    }
}

pub fn cancel() {
    if let Some(j) = JOB.lock().unwrap().as_ref() {
        j.cancel.store(true, Ordering::SeqCst);
    }
}

pub fn sha256_file(path: &Path) -> Result<String, String> {
    use sha2::{Digest, Sha256};
    let mut f = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = f.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    Ok(h.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

fn download(asset: &Asset, to: &Path, progress: &Arc<Mutex<Progress>>, base: u64, cancel: &AtomicBool) -> Result<(), String> {
    let part = to.with_extension("zip.part");
    let _ = std::fs::remove_file(&part);
    let mut child = curl().arg("--output").arg(&part).arg(&asset.url).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped())
        .spawn().map_err(|e| format!("cannot run curl.exe: {e}"))?;
    loop {
        if cancel.load(Ordering::SeqCst) {
            let _ = child.kill();
            let _ = child.wait();
            let _ = std::fs::remove_file(&part);
            return Err("cancelled".into());
        }
        let now = std::fs::metadata(&part).map(|m| m.len()).unwrap_or(0);
        progress.lock().unwrap().done_bytes = base + now.min(asset.size);
        if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
            if !status.success() {
                let mut err = String::new();
                if let Some(mut e) = child.stderr.take() {
                    let _ = e.read_to_string(&mut err);
                }
                let _ = std::fs::remove_file(&part);
                return Err(format!("download of {} failed: {}", asset.name, err.trim()));
            }
            break;
        }
        std::thread::sleep(Duration::from_millis(300));
    }
    progress.lock().unwrap().stage = "checking".into();
    let got = sha256_file(&part)?;
    if got != asset.sha256 {
        let _ = std::fs::remove_file(&part);
        return Err(format!("{} does not match the digest GitHub published for it; nothing was installed", asset.name));
    }
    std::fs::rename(&part, to).map_err(|e| e.to_string())
}

fn unpack(zip: &Path, into: &Path) -> Result<(), String> {
    let out = hidden(&mut Command::new(system32("tar.exe"))).arg("-xf").arg(zip).arg("-C").arg(into)
        .stdin(Stdio::null()).output().map_err(|e| format!("cannot run tar.exe: {e}"))?;
    if out.status.success() { Ok(()) } else { Err(format!("cannot unpack {}: {}", zip.display(), String::from_utf8_lossy(&out.stderr).trim())) }
}

/// The folder an install lands in: "llama.cpp-b12900-cuda-13.5".
pub fn target_name(tag: &str, flavour: &str) -> String {
    format!("llama.cpp-{tag}-{flavour}")
}

fn run_install(flavour: Flavour, tag: String, progress: Arc<Mutex<Progress>>, cancel: Arc<AtomicBool>) -> Result<PathBuf, String> {
    let root = engines_root()?;
    let dest = root.join(target_name(&tag, &flavour.id));
    if dest.join(crate::local_engines::exe_name("llama-server")).is_file() {
        return Ok(dest);
    }
    let downloads = root.join(".downloads");
    let partial = root.join(format!(".partial-{}", target_name(&tag, &flavour.id)));
    std::fs::create_dir_all(&downloads).map_err(|e| format!("cannot create {}: {e}", downloads.display()))?;
    let _ = std::fs::remove_dir_all(&partial);
    let mut files = Vec::new();
    let mut base = 0;
    for a in &flavour.assets {
        {
            let mut p = progress.lock().unwrap();
            p.stage = "downloading".into();
            p.file = Some(a.name.clone());
        }
        let file = downloads.join(&a.name);
        download(a, &file, &progress, base, &cancel)?;
        base += a.size;
        files.push(file);
    }
    progress.lock().unwrap().stage = "unpacking".into();
    std::fs::create_dir_all(&partial).map_err(|e| e.to_string())?;
    for f in &files {
        if let Err(e) = unpack(f, &partial) {
            let _ = std::fs::remove_dir_all(&partial);
            return Err(e);
        }
    }
    if !partial.join(crate::local_engines::exe_name("llama-server")).is_file() {
        let _ = std::fs::remove_dir_all(&partial);
        return Err("the download has no llama-server.exe; nothing was installed".into());
    }
    std::fs::rename(&partial, &dest).map_err(|e| e.to_string())?;
    for f in files {
        let _ = std::fs::remove_file(f);
    }
    Ok(dest)
}

/// Starts installing `flavour` of build `tag` in the background. The download list is read
/// again here: nothing the page sends is used as a URL.
pub fn start(tag: &str, flavour_id: &str) -> Result<Value, String> {
    let mut job = JOB.lock().unwrap();
    if job.as_ref().is_some_and(|j| matches!(j.progress.lock().unwrap().stage.as_str(), "downloading" | "checking" | "unpacking")) {
        return Err("an engine is already being installed".into());
    }
    let offer = offer()?;
    if offer.tag != tag {
        return Err(format!("llama.cpp {tag} is no longer the newest build ({} is); look again", offer.tag));
    }
    let flavour = offer.flavours.into_iter().find(|f| f.id == flavour_id).ok_or("that build is not offered for Windows")?;
    let progress = Arc::new(Mutex::new(Progress { tag: tag.into(), flavour: flavour.id.clone(), stage: "downloading".into(), total_bytes: flavour.size, ..Default::default() }));
    let cancel = Arc::new(AtomicBool::new(false));
    *job = Some(Job { progress: progress.clone(), cancel: cancel.clone() });
    drop(job);
    let tag = tag.to_string();
    std::thread::spawn(move || {
        let result = run_install(flavour, tag, progress.clone(), cancel);
        let mut p = progress.lock().unwrap();
        match result {
            Ok(path) => { p.stage = "done".into(); p.done_bytes = p.total_bytes; p.path = Some(path.display().to_string()); }
            Err(e) if e == "cancelled" => p.stage = "cancelled".into(),
            Err(e) => { p.stage = "failed".into(); p.error = Some(e); }
        }
    });
    Ok(status())
}

/// Opens an engine maker's own download page (fixed addresses only).
pub fn open_download_page(kind: &str) -> Result<(), String> {
    let url = match kind {
        "ollama" => OLLAMA_PAGE,
        "lmstudio" => LMSTUDIO_PAGE,
        _ => return Err("BoB installs llama.cpp itself; Ollama and LM Studio have download pages".into()),
    };
    open_url(url)
}

/// Open an https address in the default browser. Callers pass only fixed or validated addresses.
pub(crate) fn open_url(url: &str) -> Result<(), String> {
    if !url.starts_with("https://") || url.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("only https addresses are opened".into());
    }
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::Shell::ShellExecuteW;
        let wide: Vec<u16> = url.encode_utf16().chain(Some(0)).collect();
        let r = unsafe { ShellExecuteW(std::ptr::null_mut(), windows_sys::core::w!("open"), wide.as_ptr(), std::ptr::null(), std::ptr::null(), 1) };
        if r as isize <= 32 {
            return Err("cannot open the browser".into());
        }
    }
    #[cfg(not(windows))]
    {
        Command::new("xdg-open").arg(url).spawn().map_err(|e| e.to_string())?;
    }
    Ok(())
}

// ── commands ────────────────────────────────────────────────────────────────

#[tauri::command(async)]
pub fn local_engine_offer(window: tauri::WebviewWindow) -> Result<Offer, String> {
    crate::runtime::main_window(&window)?;
    offer()
}

#[tauri::command(async)]
pub fn local_engine_install(window: tauri::WebviewWindow, tag: String, flavour: String) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    start(&tag, &flavour)
}

#[tauri::command(async)]
pub fn local_engine_install_status(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    Ok(status())
}

#[tauri::command(async)]
pub fn local_engine_install_cancel(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    cancel();
    Ok(status())
}

#[tauri::command(async)]
pub fn local_engine_download_page(window: tauri::WebviewWindow, kind: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    open_download_page(&kind)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn asset(tag: &str, name: &str, size: u64) -> Value {
        json!({ "name": name, "size": size, "digest": format!("sha256:{}", "ab".repeat(32)),
            "browser_download_url": format!("https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{name}") })
    }

    fn listing() -> Value {
        let t = "b12900";
        json!([
            { "tag_name": "v1.1.0", "assets": [{ "name": "nightly-tag.txt" }] },
            { "tag_name": t, "published_at": "2026-12-01T14:18:39Z", "assets": [
                asset(t, "cudart-llama-bin-win-cuda-12.4-x64.zip", 391), asset(t, "cudart-llama-bin-win-cuda-13.5-x64.zip", 426),
                asset(t, "llama-b12900-bin-win-cpu-x64.zip", 25), asset(t, "llama-b12900-bin-win-cuda-12.4-x64.zip", 375),
                asset(t, "llama-b12900-bin-win-cuda-13.5-x64.zip", 234), asset(t, "llama-b12900-bin-win-cuda-13.5-arm64.zip", 221),
                asset(t, "llama-b12900-bin-win-vulkan-x64.zip", 40), asset(t, "llama-b12900-bin-win-sycl-x64.zip", 174),
                { "name": "llama-b12900-bin-win-hip-x64.zip", "size": 1, "browser_download_url": "https://github.com/ggml-org/llama.cpp/releases/download/b12900/llama-b12900-bin-win-hip-x64.zip" },
            ] },
        ])
    }

    #[test]
    fn the_newest_build_offers_cuda_with_its_runtime_vulkan_and_cpu() {
        let (tag, at, f) = parse_releases(&listing()).unwrap();
        assert_eq!((tag.as_str(), at.as_str()), ("b12900", "2026-12-01T14:18:39Z"));
        let ids: Vec<&str> = f.iter().map(|f| f.id.as_str()).collect();
        assert_eq!(ids, vec!["cuda-13.5", "cuda-12.4", "vulkan", "cpu"]);
        assert_eq!(f[0].assets.iter().map(|a| a.name.as_str()).collect::<Vec<_>>(),
            vec!["llama-b12900-bin-win-cuda-13.5-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip"]);
        assert_eq!((f[0].size, f[0].label.as_str()), (660, "NVIDIA CUDA 13.5"));
    }

    #[test]
    fn downloads_outside_the_release_or_without_a_digest_are_refused() {
        let t = "b1";
        let mut bad = asset(t, "llama-b1-bin-win-cpu-x64.zip", 1);
        bad["browser_download_url"] = json!("https://evil.example/llama-b1-bin-win-cpu-x64.zip");
        assert_eq!(asset_of(&bad, t), None);
        let mut nodigest = asset(t, "llama-b1-bin-win-cpu-x64.zip", 1);
        nodigest["digest"] = Value::Null;
        assert_eq!(asset_of(&nodigest, t), None);
        let mut short = asset(t, "llama-b1-bin-win-cpu-x64.zip", 1);
        short["digest"] = json!("sha256:abc");
        assert_eq!(asset_of(&short, t), None);
        // CUDA without its runtime zip is not offered.
        let only = json!([{ "tag_name": t, "assets": [asset(t, "llama-b1-bin-win-cuda-12.4-x64.zip", 1)] }]);
        assert_eq!(parse_releases(&only), None);
    }

    #[test]
    fn the_recommendation_follows_the_driver() {
        let (_, _, f) = parse_releases(&listing()).unwrap();
        assert_eq!(driver_cuda("| NVIDIA-SMI 590.12   Driver Version: 590.12   CUDA Version: 13.1 |"), Some((13, 1)));
        assert_eq!(driver_cuda("| NVIDIA-SMI 621.40   KMD Version: 621.40   CUDA UMD Version: 13.5 |"), Some((13, 5)));
        assert_eq!(recommend(&f, Some((13, 1))).as_deref(), Some("cuda-12.4"), "13.5 needs a newer driver");
        assert_eq!(recommend(&f, Some((13, 5))).as_deref(), Some("cuda-13.5"));
        assert_eq!(recommend(&f, Some((11, 8))).as_deref(), Some("vulkan"));
        assert_eq!(recommend(&f, None).as_deref(), Some("vulkan"));
        assert_eq!(target_name("b12900", "cuda-13.5"), "llama.cpp-b12900-cuda-13.5");
    }

    #[test]
    fn only_the_two_download_pages_open() {
        assert!(open_download_page("llamacpp").is_err());
        assert!(open_download_page("https://evil.example").is_err());
        assert!(OLLAMA_PAGE.starts_with("https://ollama.com/") && LMSTUDIO_PAGE.starts_with("https://lmstudio.ai/"));
    }

    #[test]
    fn file_digest() {
        let p = std::env::temp_dir().join(format!("bob-digest-{}", std::process::id()));
        std::fs::write(&p, b"abc").unwrap();
        assert_eq!(sha256_file(&p).unwrap(), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        std::fs::remove_file(p).unwrap();
    }
}

#[cfg(test)]
mod this_pc {
    use super::*;

    /// Reads the real offer from GitHub, installs the CPU build (25 MB) into LOCALAPPDATA,
    /// and checks the engine list finds it. `cargo test --lib local_install::this_pc -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn install_the_cpu_build_for_real() {
        let o = offer().unwrap();
        println!("offer {} {:?} recommended {:?} installed {:?}", o.tag, o.flavours.iter().map(|f| (&f.id, f.size / 1_000_000)).collect::<Vec<_>>(), o.recommended, o.installed);
        start(&o.tag, "cpu").unwrap();
        loop {
            let s = status();
            if !matches!(s["stage"].as_str(), Some("downloading" | "checking" | "unpacking")) {
                println!("final {s}");
                assert_eq!(s["stage"], "done");
                break;
            }
            std::thread::sleep(Duration::from_millis(500));
        }
        let engines = crate::local_engines::engines_now().unwrap();
        let found = engines.iter().find(|e| e.path.as_deref().is_some_and(|p| p.contains(&target_name(&o.tag, "cpu"))));
        println!("found {:?}", found.map(|e| (&e.label, &e.version)));
        assert!(found.is_some());
    }
}
