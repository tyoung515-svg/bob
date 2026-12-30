//! Workspace IDE, local side (owner decision 2026-11-02: "both, local first").
//!
//! Folders the owner opens on THIS PC: list, read, write, git status/diff, and
//! real terminals. Server project roots are not reachable from here; they come
//! through the broker once the server grows a files route.

use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;

use portable_pty::{native_pty_system, CommandBuilder, MasterPty, PtySize};
use serde::Serialize;
use tauri::{AppHandle, Emitter, State};

pub const TERM_EVENT: &str = "ide://term";
const MAX_READ: u64 = 4 * 1024 * 1024;

struct Term {
    master: Box<dyn MasterPty + Send>,
    writer: Box<dyn Write + Send>,
    child: Box<dyn portable_pty::Child + Send + Sync>,
    /// Dropped at the first size from the window: only then does the window hear the shell.
    held: Option<std::sync::mpsc::Sender<()>>,
}

#[derive(Default)]
pub struct IdeState {
    terms: Mutex<HashMap<String, Term>>,
}

#[derive(Serialize)]
pub struct Entry {
    name: String,
    path: String,
    dir: bool,
    size: u64,
}

#[derive(Serialize)]
pub struct FileText {
    path: String,
    content: String,
    binary: bool,
    too_large: bool,
    /// What these bytes are, to tell later whether the file is still the same.
    stamp: String,
    /// Size and time of the file: when they are the same, looking again needs no reading.
    seen: String,
}

#[derive(Serialize)]
pub struct Saved {
    saved: bool,
    /// The file as it is on the disk now. Not saved and None: it is no longer there.
    disk: Option<FileText>,
}

#[derive(serde::Deserialize)]
pub struct Known {
    path: String,
    stamp: String,
    seen: String,
}

#[derive(Serialize)]
pub struct Changed {
    path: String,
    disk: Option<FileText>,
}

#[derive(Serialize, Clone)]
struct TermFrame {
    id: String,
    data: Option<String>,
    exit: bool,
}

fn home_dir_from(home: Option<std::ffi::OsString>, userprofile: Option<std::ffi::OsString>) -> Result<PathBuf, String> {
    home.or(userprofile).map(PathBuf::from).ok_or_else(|| "home directory is not set".into())
}

pub(crate) fn home_dir() -> Result<PathBuf, String> {
    home_dir_from(
        std::env::var_os("HOME"),
        if cfg!(windows) { std::env::var_os("USERPROFILE") } else { None },
    )
}

fn absolute(path: &str) -> Result<PathBuf, String> {
    let expanded = if let Some(rest) = path.strip_prefix("~/") {
        home_dir()?.join(rest)
    } else {
        PathBuf::from(path)
    };
    if !expanded.is_absolute() {
        return Err(format!("not an absolute path: {path}"));
    }
    Ok(expanded)
}

/// The desktop's own folder chooser. None = the owner cancelled.
#[tauri::command(async)]
pub fn ide_pick_folder(window: tauri::WebviewWindow, ) -> Result<Option<String>, String> {
    crate::runtime::main_window(&window)?;
    pick_folder()
}

#[cfg(windows)]
fn pick_folder() -> Result<Option<String>, String> {
    use std::os::windows::process::CommandExt;
    use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
    let out = Command::new("powershell.exe")
        .args(["-NoProfile", "-STA", "-Command", r#"
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Open folder in Bob Workspace'
# Without an owner window the chooser can open behind Bob; a topmost owner keeps it in front.
$owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true; ShowInTaskbar = $false }
try {
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.SelectedPath)
    }
} finally { $dialog.Dispose(); $owner.Dispose() }
"#])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("cannot open folder chooser: {e}"))?;
    if !out.status.success() {
        return Err("Windows folder chooser failed; type the path instead".into());
    }
    let chosen = String::from_utf8_lossy(&out.stdout).trim().to_string();
    Ok((!chosen.is_empty()).then_some(chosen))
}

#[cfg(not(windows))]
fn pick_folder() -> Result<Option<String>, String> {
    let home = std::env::var("HOME").unwrap_or_else(|_| "/".into());
    let tries: [(&str, Vec<&str>); 2] = [
        ("kdialog", vec!["--getexistingdirectory", &home, "--title", "Open folder in Bob Workspace"]),
        ("zenity", vec!["--file-selection", "--directory", "--title=Open folder in Bob Workspace"]),
    ];
    for (program, args) in tries {
        match Command::new(program).args(&args).output() {
            Ok(out) if out.status.success() => {
                let chosen = String::from_utf8_lossy(&out.stdout).trim().to_string();
                return Ok(if chosen.is_empty() { None } else { Some(chosen) });
            }
            Ok(_) => return Ok(None),
            Err(_) => continue,
        }
    }
    Err("no folder chooser (kdialog or zenity) is installed; type the path instead".into())
}

#[tauri::command(async)]
pub fn ide_list_dir(window: tauri::WebviewWindow, path: String) -> Result<Vec<Entry>, String> {
    crate::runtime::main_window(&window)?;
    let root = absolute(&path)?;
    let mut entries: Vec<Entry> = std::fs::read_dir(&root)
        .map_err(|e| format!("cannot list {}: {e}", root.display()))?
        .filter_map(|item| item.ok())
        .filter(|item| item.file_name() != ".git")
        .map(|item| {
            let meta = item.metadata().ok();
            Entry {
                name: item.file_name().to_string_lossy().into_owned(),
                path: item.path().to_string_lossy().into_owned(),
                dir: meta.as_ref().map(|m| m.is_dir()).unwrap_or(false),
                size: meta.map(|m| m.len()).unwrap_or(0),
            }
        })
        .collect();
    entries.sort_by(|a, b| b.dir.cmp(&a.dir).then_with(|| a.name.to_lowercase().cmp(&b.name.to_lowercase())));
    Ok(entries)
}

/// Not the file's time: a copy or a restore can bring back an old one.
fn stamp(bytes: &[u8]) -> String {
    if bytes.len() as u64 > MAX_READ { return large(bytes.len() as u64); }
    crate::pc_sign::digest(bytes)
}
fn large(size: u64) -> String { format!("large-{size}") }

fn seen(meta: &std::fs::Metadata) -> String {
    let time = meta.modified().ok().and_then(|at| at.duration_since(std::time::UNIX_EPOCH).ok()).map_or(0, |at| at.as_nanos());
    format!("{}-{time}", meta.len())
}

/// The file as it is now. None = there is no such file.
fn on_disk(path: &str) -> Result<Option<FileText>, String> {
    let file = absolute(path)?;
    let read = || -> std::io::Result<FileText> {
        let meta = std::fs::metadata(&file)?;
        let mut text = FileText { path: path.into(), content: String::new(), binary: false, too_large: meta.len() > MAX_READ, stamp: large(meta.len()), seen: seen(&meta) };
        if text.too_large { return Ok(text); }
        let bytes = std::fs::read(&file)?;
        text.stamp = stamp(&bytes);
        match String::from_utf8(bytes) {
            Ok(content) if !content.contains('\0') => text.content = content,
            _ => text.binary = true,
        }
        Ok(text)
    };
    match read() {
        Ok(text) => Ok(Some(text)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(format!("cannot read {}: {e}", file.display())),
    }
}

/// Save only over the file that was opened. `known` None: there was none.
fn save_over(path: &str, content: &str, known: Option<&str>) -> Result<Saved, String> {
    let file = absolute(path)?;
    let mine = stamp(content.as_bytes());
    let disk = on_disk(path)?;
    let now = disk.as_ref().map(|d| d.stamp.as_str());
    if now != Some(mine.as_str()) {
        if now != known { return Ok(Saved { saved: false, disk }); }
        std::fs::write(&file, content).map_err(|e| format!("cannot save {}: {e}", file.display()))?;
    }
    // Read back: another program may have written in the same moment.
    let disk = on_disk(path)?;
    Ok(Saved { saved: disk.as_ref().is_some_and(|d| d.stamp == mine), disk })
}

/// Of these open files, the ones that are not as they were. One that cannot be read now is looked at again later.
fn changed(files: Vec<Known>) -> Vec<Changed> {
    files.into_iter().filter(|known| {
        let now = absolute(&known.path).ok().and_then(|file| std::fs::metadata(file).ok());
        now.is_none_or(|meta| seen(&meta) != known.seen)
    }).filter_map(|known| on_disk(&known.path).ok().map(|disk| Changed { path: known.path, disk }).filter(|now| {
        now.disk.as_ref().is_none_or(|disk| disk.stamp != known.stamp || disk.seen != known.seen)
    })).collect()
}

#[tauri::command(async)]
pub fn ide_read_file(window: tauri::WebviewWindow, path: String) -> Result<FileText, String> {
    crate::runtime::main_window(&window)?;
    on_disk(&path)?.ok_or_else(|| format!("cannot read {path}: there is no such file"))
}

#[tauri::command(async)]
pub fn ide_write_file(window: tauri::WebviewWindow, path: String, content: String, known: Option<String>) -> Result<Saved, String> {
    crate::runtime::main_window(&window)?;
    save_over(&path, &content, known.as_deref())
}

#[tauri::command(async)]
pub fn ide_files_changed(window: tauri::WebviewWindow, files: Vec<Known>) -> Result<Vec<Changed>, String> {
    crate::runtime::main_window(&window)?;
    Ok(changed(files))
}

#[derive(Serialize)]
pub struct GitStatus {
    repo: bool,
    branch: String,
    /// Path relative to the repo root -> porcelain XY code.
    changes: HashMap<String, String>,
    top: String,
    /// The folder that was asked for, as the names of its files begin.
    root: String,
    /// The same folder inside the repo, "" or "sub/folder/": the names in `changes` begin with it.
    prefix: String,
}

fn git(root: &Path, args: &[&str]) -> Option<String> {
    // quotepath=false: non-ASCII file names come back as text, not octal escapes.
    let mut cmd = Command::new("git");
    cmd.arg("-C").arg(root).args(["-c", "core.quotepath=false"]).args(args);
    // A GUI-subsystem app would otherwise flash a console window for every git call.
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    }
    let out = cmd.output().ok()?;
    out.status.success().then(|| String::from_utf8_lossy(&out.stdout).into_owned())
}

fn git_status(dir: &Path) -> GitStatus {
    let root = dir.to_string_lossy().into_owned();
    let Some(top) = git(dir, &["rev-parse", "--show-toplevel"]) else {
        return GitStatus { repo: false, branch: String::new(), changes: HashMap::new(), top: String::new(), root, prefix: String::new() };
    };
    let line = |args: &[&str]| git(dir, args).unwrap_or_default().trim_end_matches(['\r', '\n']).to_string();
    // -z: names with spaces or quotes come as they are. A moved file is followed by its old name.
    let listed = git(dir, &["status", "--porcelain=v1", "-uall", "-z"]).unwrap_or_default();
    let mut rows = listed.split('\0');
    let mut changes = HashMap::new();
    while let Some(row) = rows.next() {
        let (Some(code), Some(path)) = (row.get(..2), row.get(3..)) else { continue };
        changes.insert(path.to_string(), code.to_string());
        if code.contains(['R', 'C']) { rows.next(); }
    }
    GitStatus { repo: true, branch: line(&["branch", "--show-current"]), changes, top: top.trim().to_string(), root, prefix: line(&["rev-parse", "--show-prefix"]) }
}

#[tauri::command(async)]
pub fn ide_git_status(window: tauri::WebviewWindow, root: String) -> Result<GitStatus, String> {
    crate::runtime::main_window(&window)?;
    Ok(git_status(&absolute(&root)?))
}

/// The file as committed at HEAD, for a side-by-side diff. None = untracked or not a repo.
#[tauri::command(async)]
pub fn ide_git_head(window: tauri::WebviewWindow, path: String) -> Result<Option<String>, String> {
    crate::runtime::main_window(&window)?;
    let file = absolute(&path)?;
    let dir = file.parent().ok_or("no parent folder")?.to_path_buf();
    let name = file.file_name().ok_or("no file name")?.to_string_lossy().into_owned();
    // Git's revision paths use forward slashes even when the filesystem does not.
    #[cfg(windows)]
    let name = name.replace('\\', "/");
    Ok(git(&dir, &["show", &format!("HEAD:./{name}")]))
}

#[cfg(unix)]
fn login_shell() -> Option<String> {
    // SAFETY: getpwuid returns a pointer into static storage or null; it is read once, here.
    unsafe {
        let entry = libc::getpwuid(libc::getuid());
        if entry.is_null() || (*entry).pw_shell.is_null() {
            return None;
        }
        let shell = std::ffi::CStr::from_ptr((*entry).pw_shell).to_string_lossy().into_owned();
        (!shell.is_empty()).then_some(shell)
    }
}

#[cfg(windows)]
fn login_shell() -> Option<String> {
    if let Some(path) = std::env::var_os("PATH") {
        if let Some(pwsh) = std::env::split_paths(&path)
            .map(|dir| dir.join("pwsh.exe"))
            .find(|path| path.is_file())
        {
            return Some(pwsh.to_string_lossy().into_owned());
        }
    }
    let root = std::env::var_os("SystemRoot").unwrap_or_else(|| r"C:\Windows".into());
    Some(PathBuf::from(root).join(r"System32\WindowsPowerShell\v1.0\powershell.exe").to_string_lossy().into_owned())
}

#[cfg(not(any(unix, windows)))]
fn login_shell() -> Option<String> {
    None
}

#[tauri::command(async)]
pub fn ide_term_open(window: tauri::WebviewWindow, app: AppHandle, state: State<IdeState>, cwd: String, cols: u16, rows: u16) -> Result<String, String> {
    crate::runtime::main_window(&window)?;
    let dir = absolute(&cwd)?;
    let pair = native_pty_system()
        .openpty(PtySize { rows: rows.max(2), cols: cols.max(10), pixel_width: 0, pixel_height: 0 })
        .map_err(|e| format!("cannot open a terminal: {e}"))?;
    // The owner's login shell, not whatever $SHELL the launcher inherited: a
    // launch from a zsh tool shell otherwise opened zsh and its setup wizard.
    let mut cmd = match login_shell() {
        Some(shell) => {
            let mut built = CommandBuilder::new(&shell);
            built.env("SHELL", &shell);
            built
        }
        None => CommandBuilder::new_default_prog(),
    };
    cmd.cwd(&dir);
    // ConPTY/PowerShell detects its own terminal capabilities; keep Unix hints on Unix.
    #[cfg(not(windows))]
    {
        cmd.env("TERM", "xterm-256color");
        cmd.env("COLORTERM", "truecolor");
    }
    let child = pair.slave.spawn_command(cmd).map_err(|e| format!("cannot start the shell: {e}"))?;
    drop(pair.slave);
    let mut reader = pair.master.try_clone_reader().map_err(|e| e.to_string())?;
    let writer = pair.master.take_writer().map_err(|e| e.to_string())?;
    let (hold, heard) = std::sync::mpsc::channel::<()>();
    let id = uuid::Uuid::new_v4().simple().to_string();
    state
        .terms
        .lock()
        .map_err(|_| "terminal table poisoned")?
        .insert(id.clone(), Term { master: pair.master, writer, child, held: Some(hold) });
    let tid = id.clone();
    std::thread::spawn(move || {
        // Output sent before the window listens is lost, and a shell may wait for an answer to it.
        let _ = heard.recv_timeout(std::time::Duration::from_secs(5));
        let mut buf = [0u8; 8192];
        // Bytes of a UTF-8 sequence split across reads wait for the next read.
        let mut carry: Vec<u8> = Vec::new();
        loop {
            match reader.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    carry.extend_from_slice(&buf[..n]);
                    let valid = match std::str::from_utf8(&carry) {
                        Ok(_) => carry.len(),
                        Err(e) if e.error_len().is_none() => e.valid_up_to(),
                        Err(_) => carry.len(),
                    };
                    let text = String::from_utf8_lossy(&carry[..valid]).into_owned();
                    carry.drain(..valid);
                    let _ = app.emit(TERM_EVENT, TermFrame { id: tid.clone(), data: Some(text), exit: false });
                }
            }
        }
        let _ = app.emit(TERM_EVENT, TermFrame { id: tid, data: None, exit: true });
    });
    Ok(id)
}

#[tauri::command]
pub fn ide_term_write(window: tauri::WebviewWindow, state: State<IdeState>, id: String, data: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    let mut terms = state.terms.lock().map_err(|_| "terminal table poisoned")?;
    let term = terms.get_mut(&id).ok_or("terminal is closed")?;
    term.writer.write_all(data.as_bytes()).map_err(|e| e.to_string())?;
    term.writer.flush().map_err(|e| e.to_string())
}

#[tauri::command]
pub fn ide_term_resize(window: tauri::WebviewWindow, state: State<IdeState>, id: String, cols: u16, rows: u16) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    let mut terms = state.terms.lock().map_err(|_| "terminal table poisoned")?;
    let term = terms.get_mut(&id).ok_or("terminal is closed")?;
    term.held = None;
    term.master
        .resize(PtySize { rows: rows.max(2), cols: cols.max(10), pixel_width: 0, pixel_height: 0 })
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn ide_term_close(window: tauri::WebviewWindow, state: State<IdeState>, id: String) -> Result<(), String> {
    crate::runtime::main_window(&window)?;
    if let Some(mut term) = state.terms.lock().map_err(|_| "terminal table poisoned")?.remove(&id) {
        let _ = term.child.kill();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn home_resolution_prefers_home_then_userprofile() {
        assert_eq!(home_dir_from(Some("/home/owner".into()), Some("C:\\Users\\owner".into())).unwrap(), PathBuf::from("/home/owner"));
        assert_eq!(home_dir_from(None, Some("C:\\Users\\owner".into())).unwrap(), PathBuf::from("C:\\Users\\owner"));
        assert!(home_dir_from(None, None).is_err());
    }

    struct Folder(PathBuf);
    impl Folder {
        fn new() -> Self {
            let dir = std::env::temp_dir().join(format!("bob-ide-{}", uuid::Uuid::new_v4().simple()));
            std::fs::create_dir_all(&dir).unwrap();
            Folder(dir)
        }
        fn path(&self, name: &str) -> String { self.0.join(name).to_string_lossy().into_owned() }
    }
    impl Drop for Folder { fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); } }

    #[test]
    fn a_save_never_goes_over_a_change_it_has_not_seen() {
        let dir = Folder::new();
        let path = dir.path("budget.py");
        std::fs::write(&path, "rent = 1\r\n").unwrap();
        let opened = on_disk(&path).unwrap().unwrap();
        // Bob changes the file and it keeps its old time, as after a copy.
        let time = std::fs::metadata(&path).unwrap().modified().unwrap();
        std::fs::write(&path, "rent = 2\r\n").unwrap();
        std::fs::File::options().write(true).open(&path).unwrap().set_modified(time).unwrap();
        let answer = save_over(&path, "rent = 3\r\n", Some(&opened.stamp)).unwrap();
        assert!(!answer.saved);
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "rent = 2\r\n", "Bob's edit stays");
        let bobs = answer.disk.unwrap();
        assert_eq!(bobs.content, "rent = 2\r\n");
        // "Keep mine" goes over exactly the text that was shown.
        let kept = save_over(&path, "rent = 3\r\n", Some(&bobs.stamp)).unwrap();
        assert!(kept.saved);
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "rent = 3\r\n");
        assert!(save_over(&path, "rent = 4\n", Some(&kept.disk.unwrap().stamp)).unwrap().saved, "the next save goes on from there");
        // Both wrote the same: nothing to ask.
        assert!(save_over(&path, "rent = 4\n", Some(&opened.stamp)).unwrap().saved);
    }

    #[test]
    fn a_save_asks_when_the_file_is_gone_or_new() {
        let dir = Folder::new();
        let path = dir.path("notes.md");
        std::fs::write(&path, "one").unwrap();
        let opened = on_disk(&path).unwrap().unwrap();
        std::fs::remove_file(&path).unwrap();
        let answer = save_over(&path, "two", Some(&opened.stamp)).unwrap();
        assert!(!answer.saved && answer.disk.is_none() && !Path::new(&path).exists());
        assert!(save_over(&path, "two", None).unwrap().saved);
        assert!(!save_over(&path, "three", None).unwrap().saved, "a file that appeared meanwhile is not written over");
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "two");
        let long = "x".repeat(MAX_READ as usize + 1);
        let known = on_disk(&path).unwrap().unwrap().stamp;
        assert!(save_over(&path, &long, Some(&known)).unwrap().saved, "a text that grew over the limit is still saved");
    }

    #[test]
    fn open_files_that_changed_are_found() {
        let dir = Folder::new();
        let (a, b, c) = (dir.path("a.txt"), dir.path("b.txt"), dir.path("c.txt"));
        for path in [&a, &b, &c] { std::fs::write(path, "old").unwrap(); }
        let known = |path: &str| { let now = on_disk(path).unwrap().unwrap(); Known { path: path.into(), stamp: now.stamp, seen: now.seen } };
        let open = || vec![known(&a), known(&b), known(&c)];
        let before = open();
        assert!(changed(open()).is_empty());
        std::fs::write(&b, "new text").unwrap();
        std::fs::remove_file(&c).unwrap();
        let found = changed(before);
        assert_eq!(found.iter().map(|f| (f.path.as_str(), f.disk.as_ref().map(|d| d.content.as_str()))).collect::<Vec<_>>(), [(b.as_str(), Some("new text")), (c.as_str(), None)]);
    }

    #[test]
    fn changed_files_are_named_with_spaces_moves_and_from_a_folder_inside() {
        let dir = Folder::new();
        let run = |args: &[&str]| assert!(git(&dir.0, args).is_some(), "{args:?}");
        std::fs::create_dir_all(dir.0.join("shop/in side")).unwrap();
        for name in ["shop/a.py", "shop/in side/b c.py", "old name.txt"] { std::fs::write(dir.0.join(name), format!("{name}\n")).unwrap(); }
        run(&["init", "-q", "-b", "main"]);
        run(&["add", "-A"]);
        run(&["-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "first"]);
        run(&["mv", "old name.txt", "new name.txt"]);
        for name in ["shop/a.py", "shop/in side/b c.py", "shop/\u{e9}t\u{e9}.py"] { std::fs::write(dir.0.join(name), "2\n").unwrap(); }
        let status = git_status(&dir.0.join("shop"));
        assert_eq!((status.branch.as_str(), status.prefix.as_str(), status.root), ("main", "shop/", dir.path("shop")));
        let mut changes: Vec<_> = status.changes.iter().map(|(path, code)| (path.as_str(), code.as_str())).collect();
        changes.sort();
        assert_eq!(changes, [("new name.txt", "R "), ("shop/a.py", " M"), ("shop/in side/b c.py", " M"), ("shop/\u{e9}t\u{e9}.py", "??")]);
        assert_eq!(git_status(&dir.0).prefix, "");
    }
}
