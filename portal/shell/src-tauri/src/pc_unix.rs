//! Commands and facts on a Linux PC. A command runs in its own session, so that Stop ends
//! everything it started, and it never outlives Bob by accident.
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    fs::{self, File},
    io::{Read, Seek, SeekFrom},
    os::unix::process::CommandExt,
    path::Path,
    process::{Command, Stdio},
    sync::{atomic::{AtomicBool, Ordering}, Arc, Mutex, OnceLock},
    time::{Duration, Instant},
};

const HEAD: u64 = 4 * 1024;
const TAIL: u64 = 20 * 1024;
const OUTPUT_LIMIT: u64 = 256 * 1024 * 1024;

/// Commands of this run that may still have programs in them: session -> (chat, mark).
/// Every program a command starts inherits the mark, also one that leaves the session.
type Left = HashMap<i32, (String, String)>;
const MARK: &str = "BOB_PC_STEP";
fn sessions() -> &'static Mutex<Left> {
    static ALL: OnceLock<Mutex<Left>> = OnceLock::new();
    ALL.get_or_init(Default::default)
}

/// Bob's own variables, and what the app's package adds for itself, are not for other programs.
pub fn clean_environment(command: &mut Command) {
    let package = std::env::var("APPDIR").ok().filter(|p| !p.is_empty());
    for (name, value) in std::env::vars_os() {
        let (Some(key), Some(value)) = (name.to_str(), value.to_str()) else { continue };
        let own = key.starts_with("BOB_") || matches!(key, "APPDIR" | "APPIMAGE" | "ARGV0" | "OWD" | "CLAUDECODE");
        if own {
            command.env_remove(key);
        } else if let Some(package) = package.as_deref().filter(|p| value.contains(*p)) {
            let kept: Vec<_> = value.split(':').filter(|part| !part.contains(package)).collect();
            if kept.is_empty() { command.env_remove(key); } else { command.env(key, kept.join(":")); }
        }
    }
}
/// A session of its own. `tied`: the command ends when Bob is killed.
pub fn own_session(command: &mut Command, tied: bool) {
    unsafe {
        command.pre_exec(move || {
            if libc::setsid() < 0 { return Err(std::io::Error::last_os_error()); }
            #[cfg(target_os = "linux")]
            if tied { libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL); }
            #[cfg(not(target_os = "linux"))]
            let _ = tied;
            Ok(())
        });
    }
}
/// Programs of one command: in its session, or with its mark. The session number is the process
/// number of the command itself.
fn members(session: i32, mark: &str) -> Vec<i32> {
    let mark = format!("{MARK}={mark}");
    let marked = |folder: &Path| fs::read(folder.join("environ")).is_ok_and(|all| all.split(|b| *b == 0).any(|entry| entry == mark.as_bytes()));
    fs::read_dir("/proc").into_iter().flatten().flatten().filter_map(|entry| {
        let pid: i32 = entry.file_name().to_str()?.parse().ok()?;
        let stat = fs::read_to_string(entry.path().join("stat")).ok()?;
        let fields: Vec<&str> = stat.rsplit_once(')')?.1.split_whitespace().collect();
        (fields.first() != Some(&"Z") && (fields.get(3)?.parse::<i32>().ok()? == session || marked(&entry.path()))).then_some(pid)
    }).collect()
}
fn end_session(session: i32, mark: &str) {
    let signal = |kind| {
        let pids = members(session, mark);
        for pid in &pids { unsafe { libc::kill(*pid, kind); } }
        !pids.is_empty()
    };
    if !signal(libc::SIGTERM) { return; }
    for _ in 0..30 {
        std::thread::sleep(Duration::from_millis(50));
        if members(session, mark).is_empty() { return; }
    }
    signal(libc::SIGKILL);
}
/// The commands of an earlier run of Bob that still have programs in them, by the number of the step
/// they belong to, are ended. `known`: the step is one of this Bob. Gives back what could not be ended.
pub fn end_marked(known: &dyn Fn(&str) -> bool) -> std::collections::HashSet<String> {
    // Bob may have been started by a command of a Bob itself; that one is not left behind.
    let own = std::env::var(MARK).unwrap_or_default();
    let start = format!("{MARK}=");
    let found: std::collections::HashSet<String> = fs::read_dir("/proc").into_iter().flatten().flatten()
        .filter(|entry| entry.file_name().to_str().is_some_and(|name| name.bytes().all(|b| b.is_ascii_digit())))
        .filter_map(|entry| fs::read(entry.path().join("environ")).ok())
        .filter_map(|all| all.split(|b| *b == 0).find_map(|e| std::str::from_utf8(e).ok()?.strip_prefix(&start).map(String::from)))
        .filter(|id| *id != own && known(id)).collect();
    let threads: Vec<_> = found.into_iter().map(|id| std::thread::spawn(move || {
        end_session(-1, &id);
        for _ in 0..20 {
            if members(-1, &id).is_empty() { return None; }
            std::thread::sleep(Duration::from_millis(50));
        }
        Some(id)
    })).collect();
    threads.into_iter().filter_map(|t| t.join().ok().flatten()).collect()
}
/// Stop what commands left running, of one chat or of all.
pub fn stop_left(chat: Option<&str>) {
    let left: Vec<(i32, String)> = match sessions().lock() {
        Ok(mut all) => {
            let found: Vec<_> = all.iter().filter(|(_, (c, _))| chat.is_none_or(|chat| *c == chat)).map(|(s, (_, mark))| (*s, mark.clone())).collect();
            for (session, _) in &found { all.remove(session); }
            found
        }
        Err(_) => return,
    };
    let threads: Vec<_> = left.into_iter().map(|(session, mark)| std::thread::spawn(move || end_session(session, &mark))).collect();
    for thread in threads { let _ = thread.join(); }
}

/// The beginning and the end of a long output; the whole text stays in the file.
fn preview(path: &Path) -> (String, bool) {
    let Ok(mut file) = File::open(path) else { return (String::new(), false) };
    let size = file.metadata().map(|m| m.len()).unwrap_or(0);
    let mut bytes = vec![];
    if size <= HEAD + TAIL {
        let _ = file.take(HEAD + TAIL).read_to_end(&mut bytes);
        return (String::from_utf8_lossy(&bytes).into_owned(), false);
    }
    let _ = Read::by_ref(&mut file).take(HEAD).read_to_end(&mut bytes);
    let head = String::from_utf8_lossy(&bytes).into_owned();
    bytes.clear();
    let _ = file.seek(SeekFrom::Start(size - TAIL));
    let _ = file.take(TAIL).read_to_end(&mut bytes);
    (format!("{head}\n[... {} bytes left out here; the full output is in the file named with this result ...]\n{}",
        size - HEAD - TAIL, String::from_utf8_lossy(&bytes)), true)
}

pub fn run(id: &str, args: &Value, cwd: &Path, receipts: &Path, cancel: Arc<AtomicBool>) -> Result<Value, String> {
    let argv: Vec<&str> = args["argv"].as_array().filter(|a| !a.is_empty() && a.len() <= 64).ok_or("Invalid command")?
        .iter().map(|v| v.as_str().filter(|s| !s.contains('\0')).ok_or("Invalid command")).collect::<Result<_, _>>()?;
    let timeout = args["timeout_s"].as_u64().filter(|v| (1..=600).contains(v)).ok_or("Choose a timeout from 1 to 600 seconds")?;
    if !cwd.is_dir() { return Err("The folder for this command does not exist".into()); }
    fs::create_dir_all(receipts).map_err(|_| "Cannot create the folder for command output")?;
    let (stdout, stderr) = (receipts.join(format!("{id}.stdout")), receipts.join(format!("{id}.stderr")));
    let private = |path: &Path| {
        use std::os::unix::fs::OpenOptionsExt;
        fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(path).map_err(|_| "Cannot keep the command output")
    };
    let mut command = Command::new("bash");
    clean_environment(&mut command);
    own_session(&mut command, true);
    // The number of the step, so that the next run of Bob finds what a crash left behind.
    let mark = if id.len() == 32 { id.to_owned() } else { uuid::Uuid::new_v4().simple().to_string() };
    command.env(MARK, &mark);
    command.args(&argv).current_dir(cwd).stdin(Stdio::null()).stdout(private(&stdout)?).stderr(private(&stderr)?);
    let mut child = command.spawn().map_err(|_| "The command could not start (is bash installed?)")?;
    let session = child.id() as i32;
    if let Ok(mut all) = sessions().lock() { all.insert(session, (args["conversation"].as_str().unwrap_or("").to_owned(), mark.clone())); }
    let deadline = Instant::now() + Duration::from_secs(timeout);
    let mut nap = 5;
    let (status, code, reason) = loop {
        let too_long = [&stdout, &stderr].iter().any(|p| fs::metadata(p).is_ok_and(|m| m.len() > OUTPUT_LIMIT));
        if cancel.load(Ordering::SeqCst) || Instant::now() >= deadline || too_long {
            let stopped = cancel.load(Ordering::SeqCst);
            // Reap first: members() ignores a finished command, the kill below covers the rest.
            let waiting = std::thread::spawn(move || child.wait().is_ok());
            end_session(session, &mark);
            let _ = waiting.join();
            break if stopped { ("stopped", None, "Stopped by the owner".to_string()) }
                else if too_long { ("failed", None, "The command wrote more than 256 MB and was stopped".into()) }
                else { ("failed", None, format!("The command took longer than {timeout} second{} and was stopped", if timeout == 1 { "" } else { "s" })) };
        }
        match child.try_wait() {
            Ok(Some(status)) if status.success() => break ("done", Some(0), "The command finished".into()),
            Ok(Some(status)) => {
                use std::os::unix::process::ExitStatusExt;
                break ("failed", status.code(), match (status.code(), status.signal()) {
                    (Some(code), _) => format!("The command ended with error code {code}"),
                    (_, Some(signal)) => format!("The command was ended by signal {signal}"),
                    _ => "The command ended with an error".into(),
                });
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(nap)),
            Err(_) => break ("unknown", None, "Whether the command finished could not be seen".into()),
        }
        nap = (nap * 2).min(80);
    };
    let left = members(session, &mark).len();
    if left == 0 { if let Ok(mut all) = sessions().lock() { all.remove(&session); } }
    let ((out, out_cut), (err, err_cut)) = (preview(&stdout), preview(&stderr));
    let mut result = json!({"status": status, "exit_code": code, "reason": reason, "stdout": out, "stderr": err,
        "full_stdout_receipt": stdout, "full_stderr_receipt": stderr, "display_limit_bytes": HEAD + TAIL});
    if out_cut || err_cut { result["note"] = json!("Long output: beginning and end are shown. Read the full file with pc_read, offset and limit."); }
    if left > 0 { result["still_running"] = json!(format!("{left} program(s) of this command keep running in the background until Stop, or until Bob is closed.")); }
    Ok(result)
}

/// Processor, memory, graphics, disks and the system's name. Nothing that names a person.
pub fn hardware() -> Result<Value, String> {
    let read = |path: &str| fs::read_to_string(path).unwrap_or_default();
    let cpuinfo = read("/proc/cpuinfo");
    let field = |text: &str, key: &str| text.lines().find(|l| l.split(':').next().is_some_and(|k| k.trim() == key))
        .and_then(|l| l.split_once(':')).map(|(_, v)| v.trim().to_owned());
    let name = field(&cpuinfo, "model name").unwrap_or_else(|| "Processor".into());
    let threads = cpuinfo.lines().filter(|l| l.starts_with("processor")).count().max(1);
    let cores = field(&cpuinfo, "cpu cores").and_then(|v| v.parse::<usize>().ok()).unwrap_or(threads);
    let memory = read("/proc/meminfo");
    let kib = |key: &str| field(&memory, key).and_then(|v| v.split_whitespace().next()?.parse::<u64>().ok()).unwrap_or(0) * 1024;
    let release = read("/etc/os-release");
    let system = release.lines().find_map(|l| l.strip_prefix("PRETTY_NAME=")).map(|v| v.trim_matches('"').to_owned()).unwrap_or_else(|| "Linux".into());
    let kernel = read("/proc/sys/kernel/osrelease").trim().to_owned();
    let mut seen = std::collections::HashSet::new();
    let disks: Vec<Value> = read("/proc/mounts").lines().filter_map(|line| {
        let mut parts = line.split_whitespace();
        let (device, mount) = (parts.next()?, parts.next()?.replace("\\040", " "));
        if !device.starts_with("/dev/") || device.starts_with("/dev/loop") || !seen.insert(device.to_owned()) { return None; }
        let mut info: libc::statvfs = unsafe { std::mem::zeroed() };
        let path = std::ffi::CString::new(mount.clone()).ok()?;
        if unsafe { libc::statvfs(path.as_ptr(), &mut info) } != 0 { return None; }
        let block = info.f_frsize as u64;
        Some(json!({"drive": mount, "total_bytes": info.f_blocks as u64 * block, "free_bytes": info.f_bavail as u64 * block}))
    }).take(20).collect();
    let graphics: Vec<Value> = crate::local_run::gpu_facts();
    let gib = |v: u64| format!("{:.1} GiB", v as f64 / 1073741824.0);
    let (total, free) = (kib("MemTotal"), kib("MemAvailable"));
    if total == 0 { return Err("The hardware summary could not be read".into()); }
    let gpu = graphics.iter().map(|g| match g["dedicated_bytes"].as_u64() {
        Some(bytes) => format!("{} · {} dedicated", g["name"].as_str().unwrap_or("?"), gib(bytes)),
        None => g["name"].as_str().unwrap_or("?").to_owned(),
    }).collect::<Vec<_>>().join("; ");
    let shown = disks.iter().map(|d| format!("{} {} free / {} total", d["drive"].as_str().unwrap_or("?"), gib(d["free_bytes"].as_u64().unwrap_or(0)), gib(d["total_bytes"].as_u64().unwrap_or(0)))).collect::<Vec<_>>().join("; ");
    let summary = format!("Processor: {name} ({cores} cores / {threads} threads)\nMemory: {} free / {} total\nGraphics: {}\nDisks: {shown}\n{system} · kernel {kernel}",
        gib(free), gib(total), if gpu.is_empty() { "not read" } else { &gpu });
    Ok(json!({"status":"done","summary":summary,"stdout":summary,"exit_code":0,
        "hardware":{"processors":[{"name":name,"cores":cores,"threads":threads}],"memory":{"total_bytes":total,"free_bytes":free},
            "graphics":graphics,"disks":disks,"system":{"name":system,"kernel":kernel}}}))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn place() -> std::path::PathBuf {
        let root = std::env::temp_dir().join(format!("bob-pc-unix-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        fs::canonicalize(root).unwrap()
    }
    fn go(root: &Path, id: &str, text: &str, timeout: u64, cancel: Arc<AtomicBool>) -> Value {
        run(id, &json!({"argv":["-lc",text],"timeout_s":timeout,"conversation":root}), root, &root.join("receipts"), cancel).unwrap()
    }
    #[test]
    fn commands_report_output_errors_timeouts_and_long_text() {
        let root = place();
        let never = || Arc::new(AtomicBool::new(false));
        let ok = go(&root, "a", "echo hello; echo problem >&2; pwd", 10, never());
        assert_eq!((ok["status"].as_str(), ok["exit_code"].as_i64()), (Some("done"), Some(0)), "{ok}");
        assert_eq!(ok["stdout"], format!("hello\n{}\n", root.display()));
        assert_eq!(ok["stderr"], "problem\n");
        let bad = go(&root, "b", "exit 3", 10, never());
        assert_eq!((bad["status"].as_str(), bad["exit_code"].as_i64()), (Some("failed"), Some(3)));
        let slow = Instant::now();
        let late = go(&root, "c", "sleep 30", 1, never());
        assert_eq!(late["status"], "failed");
        assert!(late["reason"].as_str().unwrap().contains("longer than 1 second"), "{late}");
        assert!(slow.elapsed() < Duration::from_secs(5), "{:?}", slow.elapsed());
        let long = go(&root, "d", "for i in $(seq 1 20000); do echo line $i; done", 20, never());
        let shown = long["stdout"].as_str().unwrap();
        assert!(shown.starts_with("line 1\n") && shown.ends_with("line 20000\n") && shown.contains("left out here"));
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(fs::metadata(root.join("receipts/d.stdout")).unwrap().permissions().mode() & 0o777, 0o600);
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn stop_ends_the_command_with_everything_it_started() {
        let _alone = crate::pc_link::stop_test_alone();
        let root = place();
        let cancel = Arc::new(AtomicBool::new(false));
        let flag = cancel.clone();
        std::thread::spawn(move || { std::thread::sleep(Duration::from_millis(400)); flag.store(true, Ordering::SeqCst); });
        let started = Instant::now();
        let stopped = go(&root, "s", "sleep 41 & sleep 42; echo never", 60, cancel);
        assert_eq!(stopped["status"], "stopped", "{stopped}");
        assert!(started.elapsed() < Duration::from_secs(4));
        // A program left in the background ends with Stop, of its own chat only.
        let left = go(&root, "l", "sleep 43 >/dev/null 2>&1 & echo $!", 10, Arc::new(AtomicBool::new(false)));
        assert_eq!(left["status"], "done");
        assert!(left["still_running"].is_string(), "{left}");
        let pid: i32 = left["stdout"].as_str().unwrap().trim().parse().unwrap();
        let alive = || fs::read_to_string(format!("/proc/{pid}/stat")).is_ok_and(|s| !s.contains(") Z "));
        stop_left(Some("another chat"));
        assert!(alive());
        // One that left the session of its command is still found, reported and ended.
        let away = go(&root, "a", "setsid -f bash -c 'echo $$ > away.pid; exec sleep 44' >/dev/null 2>&1 </dev/null; sleep 0.3", 10, Arc::new(AtomicBool::new(false)));
        assert!(away["still_running"].is_string(), "{away}");
        let gone: i32 = fs::read_to_string(root.join("away.pid")).unwrap().trim().parse().unwrap();
        assert!(Path::new(&format!("/proc/{gone}")).exists());
        stop_left(root.to_str());
        assert!(!alive());
        assert!(!fs::read_to_string(format!("/proc/{gone}/stat")).is_ok_and(|s| !s.contains(") Z ")), "the program outlived Stop");
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn the_hardware_summary_has_the_same_shape_as_on_windows() {
        let value = hardware().unwrap();
        assert_eq!(value["status"], "done");
        assert!(value["hardware"]["memory"]["total_bytes"].as_u64().unwrap() > 0);
        assert!(value["summary"].as_str().unwrap().starts_with("Processor: "));
    }
}
