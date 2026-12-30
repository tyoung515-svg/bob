//! Move, rename, copy, and put into the Recycle Bin, one file or thousands. Nothing is overwritten
//! and nothing is deleted for good: a taken name becomes "name (2)", and what goes to another drive
//! leaves its old place only after the copy was compared with it.
use crate::{
    pc::Request,
    pc_link::{plain, resolve, shown},
    pc_policy::{self, in_root},
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    ffi::OsStr,
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::{Component, Path, PathBuf, MAIN_SEPARATOR},
    sync::atomic::{AtomicBool, Ordering},
    time::{Duration, Instant, SystemTime},
};

/// What this app tells Bob it can do.
pub(crate) const CAN: &[&str] = &["files"];

const PATHS: usize = 200;
const LIST_LINES: usize = 10_000;
const LIST_BYTES: u64 = 8 * 1024 * 1024;
const TOLD: usize = 20;
const NAMED: usize = 8;
/// Bob waits 600 s for this step.
const TIME: Duration = Duration::from_secs(560);
/// What counting the contents of folders may cost before the question is shown.
const COUNTED: usize = 20_000;
const COUNT_TIME: Duration = Duration::from_secs(3);

const KEPT: &str = "This is a main folder of the PC. Bob does not move or delete it.";
const NO_BIN: &str = "This place has no Recycle Bin. Nothing was deleted.";
const LIST: &str = "The list could not be read. Write one full path per line.";
const GONE: &str = "It is not there.";
const LINK: &str = "This is a link to another place. Bob leaves links alone.";
const STOPPED: &str = "Stopped by the owner";
const TIME_OVER: &str = "There was no time left for it. Do the rest with another step.";

type Skipped = Vec<(String, String)>;

/// Why the whole step cannot be done. Nothing was touched.
#[derive(Debug)]
pub(crate) struct Fault { pub reason: String, pub skipped: Skipped, code: Option<&'static str> }
impl Fault {
    fn new(reason: &str) -> Self { Fault { reason: reason.into(), code: None, skipped: vec![] } }
    fn code(code: &'static str, reason: &str) -> Self { Fault { code: Some(code), ..Fault::new(reason) } }
    pub(crate) fn list() -> Self { Fault::code("files_list_unreadable", LIST) }
    /// What the answer says beside the reason.
    pub(crate) fn more(&self) -> Value {
        let mut more = told(&self.skipped);
        if let Some(code) = self.code { more["code"] = json!(code); }
        more["done"] = json!(0);
        more
    }
}
fn told(skipped: &Skipped) -> Value {
    json!({"skipped": skipped.iter().take(TOLD).map(|(path, why)| json!({"path": path, "why": why})).collect::<Vec<_>>(), "skipped_total": skipped.len()})
}
fn failed(reason: &str, more: Value) -> Value {
    let mut answer = more;
    answer["status"] = json!("failed");
    answer["reason"] = json!(reason);
    answer
}

pub(crate) struct Item { pub path: PathBuf, pub folder: bool }
/// What a step means on this PC now: real places, nothing twice.
pub(crate) struct Plan {
    pub action: String,
    pub items: Vec<Item>,
    pub to: Option<PathBuf>,
    pub list: Option<PathBuf>,
    /// A folder of the list holds a place with keys or passwords.
    pub store: bool,
    /// What the person agrees to. Another list, target or kind of file has another checksum.
    pub checksum: String,
    name: Option<String>,
    skipped: Skipped,
    size: Size,
}

/// Read the request, touch nothing. `start` and `home` give short paths their place.
pub(crate) fn look(args: &Value, start: &Path, home: &Path) -> Result<Plan, Fault> {
    let action = args["action"].as_str().filter(|a| matches!(*a, "move" | "copy" | "delete")).ok_or_else(|| Fault::new("Choose move, copy or delete."))?;
    let place = |key: &str| args[key].as_str().map(|raw| resolve(raw, start, home));
    let list = place("list").transpose().map_err(|_| Fault::list())?;
    let lines = match (&list, args["paths"].as_array()) {
        (Some(list), None) => lines(list)?,
        (None, Some(paths)) if (1..=PATHS).contains(&paths.len()) => paths.iter().filter_map(Value::as_str).map(String::from).collect(),
        _ => return Err(Fault::new("Give the files in paths (at most 200), or in list a text file with one full path per line.")),
    };
    let to = place("to").transpose().map_err(|why| Fault::new(&format!("The target folder cannot be used: {why}.")))?;
    let name = args["name"].as_str().map(String::from);
    match (action, &to, &name) {
        ("delete", None, None) => {}
        ("delete", ..) => return Err(Fault::new("A delete has no target and no new name.")),
        (_, None, None) => return Err(Fault::new("Say where to: a folder in to, or a new name in name.")),
        _ => {}
    }
    if let Some(name) = &name {
        if lines.len() != 1 { return Err(Fault::new("A new name is for one file or folder only.")); }
        if !usable_name(name) { return Err(Fault::new("This name cannot be used for a file on this PC.")); }
    }
    if to.as_ref().is_some_and(|to| to.to_str().is_none() || to.exists() && !to.is_dir()) { return Err(Fault::new("The target is not a folder.")); }

    let main = pc_policy::MainFolders::new(home, start);
    let (mut items, mut skipped, mut known, mut seen): (Vec<Item>, Skipped, HashMap<PathBuf, Result<PathBuf, String>>, HashSet<String>) = Default::default();
    for line in lines {
        match find(&line, start, home, &mut known) {
            Ok((path, meta)) => {
                if action != "copy" && main.holds(&path, &meta) {
                    return Err(Fault { skipped: vec![(shown(&plain(&path)), KEPT.into())], ..Fault::code("files_kept_place", KEPT) });
                }
                if meta.file_type().is_symlink() { skipped.push((line, LINK.into())); }
                else if !meta.is_dir() && !meta.is_file() { skipped.push((line, "This is no ordinary file.".into())); }
                else if path.file_name().is_none() { skipped.push((line, "A whole drive is too much for one step.".into())); }
                else if seen.insert(key(&path)) { items.push(Item { path, folder: meta.is_dir() }); }
            }
            Err(why) => skipped.push((line, why)),
        }
    }
    if action != "copy" && items.iter().any(|i| i.folder) {
        // A file whose folder goes too goes with it.
        let folders: HashSet<String> = items.iter().filter(|i| i.folder).map(|i| key(&i.path)).collect();
        items.retain(|item| {
            let alone = !item.path.ancestors().skip(1).any(|up| folders.contains(&key(up)));
            if !alone { skipped.push((plain(&item.path), "It lies in a folder of this list and goes with it.".into())); }
            alone
        });
    }
    if items.is_empty() {
        let first = skipped.first().map(|(_, why)| why.clone()).unwrap_or_else(|| "The list is empty.".into());
        return Err(Fault { reason: format!("Nothing was done. {first}"), code: None, skipped });
    }
    let checksum = crate::pc_sign::digest(json!([action, to, name, items.iter().map(|i| json!([i.path, i.folder])).collect::<Vec<_>>()]).to_string().as_bytes());
    let mut size = Size::upto(COUNTED);
    for item in &items { size.add(&item.path); }
    let store = size.store || items.iter().any(|i| i.folder && pc_policy::holds_store(&i.path, home));
    Ok(Plan { action: action.into(), items, to, list, store, checksum, name, skipped, size })
}

impl Plan {
    /// The folders this step takes from, brings to and reads its list from.
    pub(crate) fn places(&self) -> BTreeSet<PathBuf> {
        self.items.iter().filter_map(|i| i.path.parent()).chain(self.to.as_deref()).chain(self.list.as_deref().and_then(Path::parent)).map(Path::to_path_buf).collect()
    }
    /// What the person is asked, on the PC and on the phone.
    pub(crate) fn question(&self) -> String {
        let folders = self.items.iter().filter(|i| i.folder).count();
        let alone = self.items.len() - folders;
        let file = |n: u64| format!("{} {}", number(n), if n == 1 { "file" } else { "files" });
        let folder = format!("{} {}", number(folders as u64), if folders == 1 { "folder" } else { "folders" });
        let counted = if self.size.more { format!("more than {}", file(self.size.files)) } else { file(self.size.files) };
        let what = match (folders, alone) {
            (0, _) => format!("{} ({})", file(alone as u64), bytes(self.size.bytes)),
            (_, 0) => format!("{folder} with {counted} ({})", bytes(self.size.bytes)),
            _ => format!("{folder} and {}, together {counted} ({})", file(alone as u64), bytes(self.size.bytes)),
        };
        let called = |path: &Path| shown(&path.file_name().unwrap_or_default().to_string_lossy());
        let into = self.to.as_deref().map(|to| format!(" into {}", shown(&plain(to)))).unwrap_or_default();
        let new = self.name.as_deref().map(|name| format!(" as \"{}\"", shown(name))).unwrap_or_default();
        let mut text = match self.action.as_str() {
            "delete" => format!("Put {what} into the Recycle Bin? They can be restored."),
            "copy" => format!("Copy {what}{into}{new}?"),
            _ if self.to.is_none() => format!("Rename \"{}\"{}?", called(&self.items[0].path), new.replacen(" as ", " to ", 1)),
            _ => format!("Move {what}{into}{new}?"),
        };
        let from: BTreeSet<&Path> = self.items.iter().filter_map(|i| i.path.parent()).collect();
        let more = |all: usize, named: usize| if all > named { format!(" and {} more", number((all - named) as u64)) } else { String::new() };
        text += &format!("\nFrom: {}{}", from.iter().take(3).map(|p| shown(&plain(p))).collect::<Vec<_>>().join(", "), more(from.len(), 3));
        text += &format!("\nNames: {}{}", self.items.iter().take(NAMED).map(|i| called(&i.path) + if i.folder { "/" } else { "" }).collect::<Vec<_>>().join(", "), more(self.items.len(), NAMED));
        if !self.skipped.is_empty() { text += &format!("\n{} of the list cannot be used and {} left out.", number(self.skipped.len() as u64), if self.skipped.len() == 1 { "is" } else { "are" }); }
        text
    }
}

/// The text file with the paths. PowerShell writes UTF-16, others may put a mark in front.
fn lines(list: &Path) -> Result<Vec<String>, Fault> {
    let bad = |more: &str| Fault::code("files_list_unreadable", &format!("{LIST}{more}"));
    let mut bytes = vec![];
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    { use std::os::unix::fs::OpenOptionsExt; options.custom_flags(libc::O_NONBLOCK); }
    let file = options.open(list).ok().filter(|f| f.metadata().is_ok_and(|m| m.is_file())).ok_or_else(|| bad(""))?;
    file.take(LIST_BYTES + 1).read_to_end(&mut bytes).map_err(|_| bad(""))?;
    let text = match &bytes[..] {
        _ if bytes.len() as u64 > LIST_BYTES => return Err(bad(" At most 10,000 lines.")),
        [0xff, 0xfe, rest @ ..] => String::from_utf16(&rest.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect::<Vec<_>>()).map_err(|_| bad(""))?,
        _ => String::from_utf8(bytes).map_err(|_| bad(" Save the list as UTF-8."))?,
    };
    let text = text.trim_start_matches('\u{feff}');
    if text.contains('\0') { return Err(bad(" Save the list as UTF-8.")); }
    let all: Vec<String> = text.split('\n').map(|l| l.strip_suffix('\r').unwrap_or(l))
        .map(|l| if cfg!(windows) { l.trim().trim_matches('"') } else { l }).filter(|l| !l.trim().is_empty()).map(String::from).collect();
    if all.len() > LIST_LINES { return Err(bad(" At most 10,000 lines.")); }
    Ok(all)
}
/// The real place of one line. Links on the way are followed, a link at the end is not. `known`
/// keeps the folders, so that thousands of files in one folder cost one look each.
fn find(raw: &str, start: &Path, home: &Path, known: &mut HashMap<PathBuf, Result<PathBuf, String>>) -> Result<(PathBuf, fs::Metadata), String> {
    if raw.is_empty() || raw.len() > 4096 || raw.contains(['\0', '\n', '\r']) { return Err("This is no path.".into()); }
    let full = match raw.strip_prefix('~') {
        Some("") => home.to_path_buf(),
        Some(rest) if rest.starts_with(['/', MAIN_SEPARATOR]) => home.join(rest.trim_start_matches(['/', MAIN_SEPARATOR])),
        _ => PathBuf::from(plain(start)).join(raw),
    };
    let path = match (full.components().next_back(), full.parent()) {
        (Some(Component::Normal(name)), Some(parent)) => {
            if cfg!(windows) && pc_policy::odd_name(&name.to_string_lossy()) { return Err("Windows does not allow this name.".into()); }
            known.entry(parent.to_path_buf()).or_insert_with(|| resolve(&plain(parent), start, home)).clone()?.join(name)
        }
        _ => resolve(raw, start, home)?,
    };
    let meta = fs::symlink_metadata(&path).map_err(|e| reason(&e))?;
    if path.to_str().is_none() { return Err("Its name cannot be read as text.".into()); }
    // Windows: the name as it is written on the disk, not as the list writes it.
    #[cfg(windows)]
    let path = if meta.file_type().is_symlink() { path } else { fs::canonicalize(&path).map_err(|e| reason(&e))? };
    Ok((path, meta))
}
fn key(path: &Path) -> String { if cfg!(windows) { plain(path).to_lowercase() } else { path.to_string_lossy().into_owned() } }
fn usable_name(name: &str) -> bool {
    !name.trim().is_empty() && !matches!(name, "." | "..") && name.len() <= 255 && !name.contains('/') && !name.chars().any(char::is_control)
        && !(cfg!(windows) && (name.contains(['<', '>', ':', '"', '\\', '|', '?', '*']) || pc_policy::odd_name(name)))
}
fn reason(error: &io::Error) -> String {
    use io::ErrorKind::*;
    if cfg!(windows) && matches!(error.raw_os_error(), Some(32 | 33)) { return "Another program is using it.".into(); }
    match error.kind() {
        NotFound => GONE.into(),
        PermissionDenied => "This account may not change it.".into(),
        StorageFull | QuotaExceeded => "There is not enough room for it.".into(),
        ReadOnlyFilesystem => "This place can only be read.".into(),
        ResourceBusy | ExecutableFileBusy => "Another program is using it.".into(),
        InvalidFilename => "The name is too long or not allowed there.".into(),
        _ => format!("The PC could not do it ({error})."),
    }
}

/// How much something holds. Links inside are not followed.
#[derive(Default)]
struct Size { files: u64, bytes: u64, more: bool, store: bool, longest: usize, left: usize, until: Option<Instant> }
impl Size {
    fn upto(entries: usize) -> Size { Size { left: entries, until: Some(Instant::now() + COUNT_TIME), ..Size::default() } }
    fn add(&mut self, path: &Path) {
        let mut stack = vec![path.to_path_buf()];
        while let Some(path) = stack.pop() {
            let Ok(meta) = fs::symlink_metadata(&path) else { continue };
            if cfg!(windows) { self.longest = self.longest.max(plain(&path).encode_utf16().count()); }
            if !meta.is_dir() { self.files += 1; self.bytes += meta.len(); continue; }
            for entry in fs::read_dir(&path).into_iter().flatten().flatten() {
                // Files named one by one are always counted; what lies in folders only so far.
                if self.left == 0 || self.until.is_some_and(|until| Instant::now() > until) { self.more = true; return; }
                self.left -= 1;
                let name = entry.file_name().to_string_lossy().to_lowercase();
                self.store |= matches!(name.as_str(), ".ssh" | ".gnupg" | ".secrets" | ".password-store") || name.ends_with(".kdbx") || name.ends_with(".kdb");
                stack.push(entry.path());
            }
        }
    }
    /// The Recycle Bin of Windows has a limit, so there the size must be exact.
    fn of(path: &Path, exact: bool) -> Size {
        let mut size = if exact { Size { left: usize::MAX, ..Size::default() } } else { Size::upto(10 * COUNTED) };
        size.add(path);
        size
    }
}
fn number(n: u64) -> String {
    let digits = n.to_string();
    digits.char_indices().map(|(i, c)| if i > 0 && (digits.len() - i) % 3 == 0 { format!(",{c}") } else { c.to_string() }).collect()
}
fn bytes(n: u64) -> String {
    if n < 1000 { return format!("{n} {}", if n == 1 { "byte" } else { "bytes" }); }
    let mut value = n as f64 / 1024.0;
    for unit in ["KB", "MB", "GB"] {
        if value < 1000.0 { return if value < 10.0 { format!("{value:.1} {unit}") } else { format!("{value:.0} {unit}") }; }
        value /= 1024.0;
    }
    format!("{value:.1} TB")
}

/// One step under way, or one undo.
struct Run<'a> {
    cancel: &'a AtomicBool,
    until: Instant,
    done: u64,
    bytes: u64,
    skipped: Skipped,
    renamed: Vec<(String, String)>,
    /// For the person: what is where now.
    changed: Vec<Value>,
    /// Which number the next file with the same name gets, so that thousands of equal names stay quick.
    next: HashMap<String, u32>,
}
impl<'a> Run<'a> {
    fn new(cancel: &'a AtomicBool, skipped: Skipped) -> Self {
        Run { cancel, until: Instant::now() + TIME, done: 0, bytes: 0, skipped, renamed: vec![], changed: vec![], next: HashMap::new() }
    }
    fn over(&self) -> Option<&'static str> {
        if self.cancel.load(Ordering::SeqCst) { Some(STOPPED) } else if Instant::now() > self.until { Some(TIME_OVER) } else { None }
    }
    fn skip(&mut self, path: &Path, why: impl Into<String>) { self.skipped.push((plain(path), why.into())); }
    fn finished(&mut self, size: &Size, item: &Item, to: Option<&Path>) {
        self.done += 1;
        self.bytes += size.bytes;
        if self.changed.len() >= crate::pc_changed::NAMED { return; }
        let mut row = json!({"path": plain(to.unwrap_or(&item.path)), "folder": item.folder});
        if to.is_some() { row["from"] = json!(plain(&item.path)); }
        self.changed.push(row);
    }

    /// Do `act` with the first free name: "name", "name (2)", "name (3)".
    fn free_name(&mut self, dir: &Path, name: &str, folder: bool, mut act: impl FnMut(&Path) -> io::Result<()>) -> Result<PathBuf, String> {
        let same = key(&dir.join(name));
        let mut n = self.next.get(&same).copied().unwrap_or(1);
        loop {
            let to = dir.join(numbered(name, n, folder));
            match act(&to) {
                Ok(()) => { self.next.insert(same, n + 1); return Ok(to); }
                Err(e) if matches!(e.kind(), io::ErrorKind::AlreadyExists | io::ErrorKind::DirectoryNotEmpty) && n < 1_000_000 => n += 1,
                Err(e) => return Err(reason(&e)),
            }
        }
    }
    /// Move one file or folder and give back where it is now.
    fn shift(&mut self, from: &Path, dir: &Path, name: &str, folder: bool) -> Result<PathBuf, String> {
        let mut far = false;
        let moved = self.free_name(dir, name, folder, |to| rename_new(from, to, folder).inspect_err(|e| far = e.kind() == io::ErrorKind::CrossesDevices));
        if !far { return moved; }
        let temp = part(dir);
        let result = copy_tree(from, &temp, true, self).and_then(|copied| {
            let to = self.free_name(dir, name, folder, |to| rename_new(&temp, to, folder))?;
            Ok((copied, to))
        });
        let (copied, to) = result.inspect_err(|_| wipe(&temp, folder))?;
        if let Err(why) = remove_originals(&copied) {
            if !folder {
                // The file stays where it was, so the copy made just now goes again.
                let _ = fs::remove_file(&to);
                return Err(why);
            }
            self.skip(from, format!("It was copied to the new place, but part of it is still at the old one: {why}"));
        }
        Ok(to)
    }
    fn duplicate(&mut self, from: &Path, dir: &Path, name: &str, folder: bool) -> Result<PathBuf, String> {
        let temp = part(dir);
        copy_tree(from, &temp, false, self).and_then(|_| self.free_name(dir, name, folder, |to| rename_new(&temp, to, folder))).inspect_err(|_| wipe(&temp, folder))
    }
}
/// A copy under way has a name of its own, so that nobody takes half a file for a whole one.
fn part(dir: &Path) -> PathBuf { dir.join(format!(".bob-{}.part", uuid::Uuid::new_v4().simple())) }
/// Only for a copy that was made here a moment ago.
fn wipe(temp: &Path, folder: bool) { let _ = if folder { fs::remove_dir_all(temp) } else { fs::remove_file(temp) }; }

fn numbered(name: &str, n: u32, folder: bool) -> String {
    if n < 2 { return name.into(); }
    let end = Path::new(name).extension().filter(|_| !folder).map(|e| format!(".{}", e.to_string_lossy())).unwrap_or_default();
    let mut stem = name[..name.len() - end.len()].to_owned();
    let end = format!(" ({n}){end}");
    let long = |stem: &str| if cfg!(windows) { stem.encode_utf16().count() + end.encode_utf16().count() } else { stem.len() + end.len() };
    while long(&stem) > 255 && stem.pop().is_some() {}
    stem + &end
}

/// Rename, but never onto something: that is an "already exists" error.
#[cfg(windows)]
fn rename_new(from: &Path, to: &Path, _folder: bool) -> io::Result<()> {
    use windows_sys::Win32::Storage::FileSystem::MoveFileExW;
    // No flags: not over a file, not to another drive. Only the letter case of a name may change in place.
    if unsafe { MoveFileExW(wide(from.as_os_str()).as_ptr(), wide(to.as_os_str()).as_ptr(), 0) } != 0 { return Ok(()); }
    let error = io::Error::last_os_error();
    let taken = error.kind() == io::ErrorKind::PermissionDenied && key(from) != key(to) && fs::symlink_metadata(to).is_ok();
    Err(if taken { io::ErrorKind::AlreadyExists.into() } else { error })
}
#[cfg(unix)]
fn rename_new(from: &Path, to: &Path, folder: bool) -> io::Result<()> {
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::ffi::OsStrExt;
        let text = |p: &Path| std::ffi::CString::new(p.as_os_str().as_bytes()).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput));
        let (a, b) = (text(from)?, text(to)?);
        if unsafe { libc::syscall(libc::SYS_renameat2, libc::AT_FDCWD, a.as_ptr(), libc::AT_FDCWD, b.as_ptr(), libc::RENAME_NOREPLACE) } == 0 { return Ok(()); }
        let error = io::Error::last_os_error();
        match error.raw_os_error() {
            Some(libc::EEXIST) if only_case(from, to) => return fs::rename(from, to),
            Some(libc::EINVAL | libc::ENOSYS | libc::EOPNOTSUPP) => {}
            _ => return Err(error),
        }
    }
    reserved(from, to, folder)
}
/// For a drive that does not know the call above: take the free name first, then put the file there.
#[cfg(unix)]
fn reserved(from: &Path, to: &Path, folder: bool) -> io::Result<()> {
    if only_case(from, to) { return fs::rename(from, to); }
    if folder { fs::create_dir(to)?; } else { OpenOptions::new().write(true).create_new(true).open(to)?; }
    fs::rename(from, to).inspect_err(|_| { let _ = if folder { fs::remove_dir(to) } else { fs::remove_file(to) }; })
}
/// The new name is the old one in other letters, on a drive that takes both for the same.
#[cfg(unix)]
fn only_case(from: &Path, to: &Path) -> bool {
    use std::os::unix::fs::MetadataExt;
    let id = |p: &Path| fs::symlink_metadata(p).ok().map(|m| (m.dev(), m.ino()));
    let (Some(old), Some(new), Some(parent)) = (from.file_name(), to.file_name(), from.parent()) else { return false };
    from.parent() == to.parent() && old != new && old.to_string_lossy().to_lowercase() == new.to_string_lossy().to_lowercase() && id(from) == id(to)
        // Two names of one file (a hard link) are two files for the person.
        && fs::read_dir(parent).is_ok_and(|all| !all.flatten().any(|e| e.file_name() == new))
}

type Stamp = (u64, Option<SystemTime>);
fn stamp(meta: &fs::Metadata) -> Stamp { (meta.len(), meta.modified().ok()) }
/// What was copied, as it was then.
#[derive(Default)]
struct Copied { files: Vec<(PathBuf, Stamp)>, folders: Vec<PathBuf> }

fn copy_tree(from: &Path, to: &Path, compare: bool, run: &Run) -> Result<Copied, String> {
    let mut all = Copied::default();
    let mut folders = vec![];
    let mut stack = vec![(from.to_path_buf(), to.to_path_buf())];
    while let Some((a, b)) = stack.pop() {
        if let Some(why) = run.over() { return Err(why.into()); }
        let meta = fs::symlink_metadata(&a).map_err(|e| reason(&e))?;
        if meta.is_dir() {
            fs::create_dir(&b).map_err(|e| reason(&e))?;
            for entry in fs::read_dir(&a).map_err(|e| reason(&e))? {
                let entry = entry.map_err(|e| reason(&e))?;
                stack.push((entry.path(), b.join(entry.file_name())));
            }
            all.folders.push(a);
            folders.push((b, meta));
        } else {
            if meta.is_file() { copy_file(&a, &b, &meta, compare, run)?; }
            else if meta.file_type().is_symlink() { copy_link(&a, &b)?; }
            else { return Err("It holds something that is no ordinary file, so it stays where it is.".into()); }
            all.files.push((a, stamp(&meta)));
        }
    }
    for (folder, meta) in folders.iter().rev() { keep_looks(folder, meta); }
    Ok(all)
}
#[cfg(unix)]
fn copy_link(from: &Path, to: &Path) -> Result<(), String> {
    fs::read_link(from).and_then(|target| std::os::unix::fs::symlink(target, to)).map_err(|e| reason(&e))
}
#[cfg(windows)]
fn copy_link(_from: &Path, _to: &Path) -> Result<(), String> { Err("It holds a link to another place, so it stays where it is.".into()) }
/// The date and the rights of the original. A drive that keeps none is no reason to fail.
fn keep_looks(to: &Path, meta: &fs::Metadata) {
    #[cfg(unix)]
    {
        if let (Ok(file), Ok(changed)) = (File::open(to), meta.modified()) { let _ = file.set_times(fs::FileTimes::new().set_modified(changed)); }
        let _ = fs::set_permissions(to, meta.permissions());
    }
    #[cfg(windows)]
    let _ = (to, meta);
}
fn copy_file(from: &Path, to: &Path, meta: &fs::Metadata, compare: bool, run: &Run) -> Result<(), String> {
    let why = |e: io::Error| run.over().map(String::from).unwrap_or_else(|| reason(&e));
    copy_bytes(from, to, run).map_err(why)?;
    keep_looks(to, meta);
    if !compare { return Ok(()); }
    // On the other drive before it leaves this one. A read-only copy cannot be opened for this on Windows.
    if let Ok(file) = OpenOptions::new().read(true).write(cfg!(windows)).open(to) { file.sync_all().map_err(why)?; }
    if equal(from, to, run).map_err(why)? { Ok(()) } else { Err("The copy was not the same as the original, so it stays where it is.".into()) }
}
#[cfg(unix)]
fn copy_bytes(from: &Path, to: &Path, run: &Run) -> io::Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    let mut source = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(from)?;
    let mut target = OpenOptions::new().write(true).create_new(true).open(to)?;
    while io::copy(&mut Read::by_ref(&mut source).take(32 << 20), &mut target)? > 0 {
        if run.over().is_some() { return Err(io::ErrorKind::Interrupted.into()); }
    }
    Ok(())
}
#[cfg(windows)]
fn copy_bytes(from: &Path, to: &Path, run: &Run) -> io::Result<()> {
    use windows_sys::Win32::{Foundation::HANDLE, Storage::FileSystem::CopyFileExW};
    unsafe extern "system" fn going(_: i64, _: i64, _: i64, _: i64, _: u32, _: u32, _: HANDLE, _: HANDLE, run: *const core::ffi::c_void) -> u32 {
        u32::from(unsafe { &*(run as *const Run) }.over().is_some()) // 1 ends the copy and removes it
    }
    const FAIL_IF_EXISTS: u32 = 1;
    let done = unsafe { CopyFileExW(wide(from.as_os_str()).as_ptr(), wide(to.as_os_str()).as_ptr(), Some(going), run as *const Run as *const _, std::ptr::null_mut(), FAIL_IF_EXISTS) };
    if done == 0 { Err(io::Error::last_os_error()) } else { Ok(()) }
}
fn equal(a: &Path, b: &Path, run: &Run) -> io::Result<bool> {
    let (mut a, mut b) = (File::open(a)?, File::open(b)?);
    let (mut one, mut two) = (vec![0; 1 << 20], vec![0; 1 << 20]);
    loop {
        if run.over().is_some() { return Err(io::ErrorKind::Interrupted.into()); }
        let n = a.read(&mut one)?;
        if n == 0 { return Ok(b.read(&mut two[..1])? == 0); }
        match b.read_exact(&mut two[..n]) {
            Ok(()) if one[..n] == two[..n] => {}
            Err(e) if e.kind() != io::ErrorKind::UnexpectedEof => return Err(e),
            _ => return Ok(false),
        }
    }
}
/// Exactly what was copied and compared, and only when nobody changed it since. What came later stays.
fn remove_originals(copied: &Copied) -> Result<(), String> {
    let mut first = None;
    for (file, then) in &copied.files {
        let gone = match fs::symlink_metadata(file) {
            Ok(now) if stamp(&now) != *then => Err("It was changed meanwhile.".to_string()),
            Ok(_) => fs::remove_file(file).map_err(|e| reason(&e)),
            Err(e) => Err(reason(&e)),
        };
        if let Err(why) = gone { first.get_or_insert(why); }
    }
    for folder in copied.folders.iter().rev() {
        if let Err(e) = fs::remove_dir(folder) { first.get_or_insert(if e.kind() == io::ErrorKind::DirectoryNotEmpty { "Something is still in it.".into() } else { reason(&e) }); }
    }
    first.map_or(Ok(()), Err)
}

/// The person was asked already, for exactly this plan.
pub(crate) fn step(r: &Request, args: &Value, receipts: &Path, cancel: &AtomicBool) -> Value {
    let place = |key: &str| PathBuf::from(args[key].as_str().unwrap_or(""));
    let mut plan = match look(args, &place("start"), &place("home")) {
        Ok(plan) => plan,
        Err(fault) => return failed(&fault.reason, fault.more()),
    };
    if args["checksum"] != json!(plan.checksum) { return failed("The files or the list changed after they were looked at, so nothing was done. Try again.", json!({"done": 0})); }
    let mut run = Run::new(cancel, std::mem::take(&mut plan.skipped));
    let undo = if plan.action == "delete" { bin(&plan, &mut run); false } else {
        match carry(&plan, &receipts.join(format!("{}.moves", r.id)), &mut run) { Ok(undo) => undo, Err(why) => return failed(&why, told(&run.skipped)) }
    };
    let mut answer = told(&run.skipped);
    answer["done"] = json!(run.done);
    answer["bytes"] = json!(run.bytes);
    if !run.renamed.is_empty() { answer["renamed"] = run.renamed.iter().take(TOLD).map(|(path, to)| json!({"path": path, "to": to})).collect(); }
    if undo { answer["undo"] = json!("possible"); }
    if run.done > 0 {
        answer["changed"] = json!(run.changed);
        answer["changed_total"] = json!(run.done);
    }
    if cancel.load(Ordering::SeqCst) {
        answer["status"] = json!("stopped");
        answer["reason"] = json!(STOPPED);
    } else if run.done > 0 {
        answer["status"] = json!("done");
    } else {
        let first = run.skipped.first().map_or("", |(_, why)| why.as_str());
        if first == NO_BIN { answer["code"] = json!("files_no_bin"); }
        return failed(&if first == NO_BIN { NO_BIN.into() } else { format!("Nothing was done. {first}") }, answer);
    }
    answer
}

/// Move or copy everything of the plan. True: it can be undone. The way back is noted file by file,
/// so that it is there even after a crash.
fn carry(plan: &Plan, moves: &Path, run: &mut Run) -> Result<bool, String> {
    let moving = plan.action == "move";
    let mut log = if moving { Some(private(moves).map_err(|_| "The way back could not be noted, so nothing was moved.")?) } else { None };
    let mut note = |line: Value| log.as_mut().is_none_or(|log| log.write_all(format!("{line}\n").as_bytes()).is_ok());
    let made: Vec<PathBuf> = plan.to.iter().flat_map(|to| to.ancestors()).take_while(|p| !p.exists()).map(Path::to_path_buf).collect();
    for folder in &made { note(json!({"made": folder})); }
    if let Some(to) = &plan.to {
        if let Err(e) = fs::create_dir_all(to) {
            for folder in &made { let _ = fs::remove_dir(folder); }
            if moving { let _ = fs::remove_file(moves); }
            return Err(format!("The target folder could not be made. {}", reason(&e)));
        }
    }
    for (n, item) in plan.items.iter().enumerate() {
        if let Some(why) = run.over() {
            for item in &plan.items[n..] { run.skip(&item.path, why); }
            break;
        }
        let from = item.path.as_path();
        let (Some(old_dir), Some(old_name)) = (from.parent(), from.file_name().and_then(OsStr::to_str)) else { continue };
        let (dir, name) = (plan.to.as_deref().unwrap_or(old_dir), plan.name.as_deref().unwrap_or(old_name));
        if item.folder && inside_itself(dir, from) { run.skip(from, "A folder cannot go into itself."); continue; }
        if moving && dir == old_dir && name == old_name { run.skip(from, "It is there already."); continue; }
        let size = Size::of(from, false);
        let result = if moving { run.shift(from, dir, name, item.folder) } else { run.duplicate(from, dir, name, item.folder) };
        match result {
            Ok(to) => {
                if !note(json!({"from": from, "to": to})) {
                    // Without a note there is no way back, so this one goes back and the rest stays.
                    let _ = run.shift(&to, old_dir, old_name, item.folder);
                    for item in &plan.items[n..] { run.skip(&item.path, "The way back could not be noted."); }
                    break;
                }
                run.finished(&size, item, Some(&to));
                if to.file_name() != Some(OsStr::new(name)) { run.renamed.push((plain(from), plain(&to))); }
            }
            Err(why) => run.skip(from, run.over().map(String::from).unwrap_or(why)),
        }
    }
    if run.done == 0 {
        for folder in &made { let _ = fs::remove_dir(folder); }
        if moving { let _ = fs::remove_file(moves); }
    }
    Ok(moving && run.done > 0)
}
/// Also when the drive takes "Dir" and "dir" for the same.
fn inside_itself(dir: &Path, folder: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let id = |p: &Path| fs::metadata(p).ok().map(|m| (m.dev(), m.ino()));
        let own = id(folder);
        if dir.ancestors().any(|up| own.is_some() && id(up) == own) { return true; }
    }
    in_root(dir, folder)
}
fn private(path: &Path) -> io::Result<File> {
    if let Some(folder) = path.parent() { fs::create_dir_all(folder)?; }
    let mut options = OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    { use std::os::unix::fs::OpenOptionsExt; options.mode(0o600); }
    options.open(path)
}

/// Undo of a move: everything back where it was, the last one first. Also here nothing is
/// overwritten. Gives back how many are back, and what is not.
pub(crate) fn put_back(moves: &Path) -> Result<(u64, Skipped), String> {
    let text = fs::read_to_string(moves).map_err(|_| "The way back is no longer kept (14 days), so it cannot be undone.")?;
    let lines: Vec<Value> = text.lines().filter_map(|l| serde_json::from_str(l).ok()).collect();
    let never = AtomicBool::new(false);
    let mut run = Run::new(&never, vec![]);
    let mut left = vec![];
    // A folder that became a link meanwhile leads somewhere else.
    let real = |dir: &Path| fs::canonicalize(dir).is_ok_and(|real| plain(&real) == plain(dir));
    for line in lines.iter().rev() {
        let (Some(from), Some(to)) = (line["from"].as_str().map(PathBuf::from), line["to"].as_str().map(PathBuf::from)) else { continue };
        let (Some(dir), Some(name), Some(now)) = (from.parent(), from.file_name().and_then(OsStr::to_str), to.parent()) else { continue };
        let Ok(meta) = fs::symlink_metadata(&to) else { run.skip(&to, GONE); continue };
        let result = if !real(now) { Err("The place of this file changed.".to_string()) }
            else if let Err(e) = fs::create_dir_all(dir) { Err(reason(&e)) }
            else if !real(dir) { Err("The old place of this file changed.".to_string()) }
            else { run.shift(&to, dir, name, meta.is_dir()) };
        match result {
            Ok(_) => run.done += 1,
            Err(why) => { run.skip(&to, why); left.push(line); }
        }
    }
    let made: Vec<&Value> = lines.iter().filter(|l| l["made"].is_string()).collect();
    if left.is_empty() {
        for folder in made { let _ = fs::remove_dir(folder["made"].as_str().unwrap_or("")); }
        let _ = fs::remove_file(moves);
    } else if run.done > 0 {
        // What is not back yet can be tried again.
        let kept: String = made.into_iter().chain(left.into_iter().rev()).map(|l| format!("{l}\n")).collect();
        let temp = moves.with_extension("moves.tmp");
        let _ = private(&temp).and_then(|mut f| f.write_all(kept.as_bytes())).and_then(|_| fs::rename(&temp, moves));
    }
    Ok((run.done, run.skipped))
}

/// Everything of the plan into the Recycle Bin. Only what is really gone from its place counts.
fn bin(plan: &Plan, run: &mut Run) {
    let sizes: Vec<Size> = plan.items.iter().map(|i| Size::of(&i.path, cfg!(windows))).collect();
    #[cfg(windows)]
    let mut ready = windows::fits(&plan.items, &sizes, run);
    #[cfg(unix)]
    let mut ready: Vec<usize> = (0..plan.items.len()).collect();
    while !ready.is_empty() {
        if let Some(why) = run.over() {
            for n in ready { run.skip(&plan.items[n].path, why); }
            return;
        }
        // At most 500 at a time, and not more text than a command takes.
        let mut text = 0;
        let count = ready.iter().take(500).take_while(|n| { text += plan.items[**n].path.as_os_str().len() + 1; text < 64 * 1024 }).count().max(1);
        let group: Vec<usize> = ready.drain(..count).collect();
        let paths: Vec<&Path> = group.iter().map(|n| plan.items[*n].path.as_path()).collect();
        let mut why = trash(&paths, run).into_iter();
        for n in group {
            let path = &plan.items[n].path;
            if fs::symlink_metadata(path).is_err_and(|e| e.kind() == io::ErrorKind::NotFound) { run.finished(&sizes[n], &plan.items[n], None); }
            else { let why = why.next().unwrap_or_else(|| "The PC did not take it.".into()); run.skip(path, why); }
        }
    }
}
/// Why each file that is still there was not taken, in order.
#[cfg(unix)]
fn trash(paths: &[&Path], run: &Run) -> Vec<String> {
    use std::process::{Command, Stdio};
    let mut command = Command::new("gio");
    crate::pc_unix::clean_environment(&mut command);
    #[cfg(test)]
    command.env("XDG_DATA_HOME", tests::trash_home());
    let child = command.arg("trash").arg("--").args(paths).env("LC_ALL", "C.UTF-8").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped()).spawn();
    let Ok(mut child) = child else { return paths.iter().map(|_| NO_BIN.into()).collect() };
    let said = child.stderr.take().map(|mut pipe| std::thread::spawn(move || { let mut text = vec![]; let _ = pipe.read_to_end(&mut text); String::from_utf8_lossy(&text).into_owned() }));
    while let Ok(None) = child.try_wait() {
        if run.over().is_some() { let _ = child.kill(); let _ = child.wait(); break; }
        std::thread::sleep(Duration::from_millis(10));
    }
    let said = said.and_then(|t| t.join().ok()).unwrap_or_default();
    said.lines().filter(|l| l.starts_with("gio: ")).map(|line| {
        let has = |words: &[&str]| words.iter().any(|w| line.contains(w));
        if has(&["not supported", "trash directory", "trash folder"]) { NO_BIN.into() }
        else if has(&["Permission denied", "not permitted"]) { "This account may not change it.".into() }
        else if has(&["Read-only"]) { "This place can only be read.".into() }
        else { "The PC did not take it.".into() }
    }).collect()
}
#[cfg(windows)]
fn trash(paths: &[&Path], run: &Run) -> Vec<String> { windows::trash(paths, run) }

#[cfg(windows)]
fn wide(text: &OsStr) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    text.encode_wide().chain(Some(0)).collect()
}
#[cfg(windows)]
mod windows {
    use super::*;
    use windows_sys::Win32::{Storage::FileSystem::*, System::Com::*, UI::Shell::*};

    /// Longer paths are not taken into the Recycle Bin.
    const LONGEST: usize = 259;
    const FIXED: u32 = 3;

    #[link(name = "advapi32")]
    unsafe extern "system" {
        fn RegGetValueW(key: isize, path: *const u16, name: *const u16, flags: u32, kind: *mut u32, data: *mut core::ffi::c_void, size: *mut u32) -> i32;
    }
    fn setting(path: &str, name: &str) -> Option<u32> {
        const CURRENT_USER: isize = 0x8000_0001u32 as i32 as isize;
        const NUMBER: u32 = 0x10;
        let (mut value, mut size) = (0u32, 4u32);
        let code = unsafe { RegGetValueW(CURRENT_USER, wide(OsStr::new(path)).as_ptr(), wide(OsStr::new(name)).as_ptr(), NUMBER, std::ptr::null_mut(), (&mut value as *mut u32).cast(), &mut size) };
        (code == 0).then_some(value)
    }
    /// How much the Recycle Bin of a drive holds, or None when it has none. What is more would be
    /// deleted for good, so it is never given to Windows.
    fn room(root: &str) -> Option<u64> {
        let drive = wide(OsStr::new(root));
        if unsafe { GetDriveTypeW(drive.as_ptr()) } != FIXED { return None; }
        if setting(r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer", "NoRecycleFiles") == Some(1) { return None; }
        let mut volume = [0u16; 64];
        let known = unsafe { GetVolumeNameForVolumeMountPointW(drive.as_ptr(), volume.as_mut_ptr(), volume.len() as u32) } != 0;
        let volume = String::from_utf16_lossy(&volume);
        if let Some((from, to)) = volume.find('{').zip(volume.find('}')).filter(|_| known) {
            let path = format!(r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{}", &volume[from..=to]);
            if setting(&path, "NukeOnDelete") == Some(1) { return None; }
            if let Some(megabytes) = setting(&path, "MaxCapacity") { return Some(megabytes as u64 * 1024 * 1024); }
        }
        // Windows writes the size at the first use. Until then it is 5 percent of the drive or more.
        let mut total = 0u64;
        let read = unsafe { GetDiskFreeSpaceExW(drive.as_ptr(), std::ptr::null_mut(), &mut total, std::ptr::null_mut()) } != 0;
        Some(if read { total / 20 } else { 0 })
    }
    /// What the Recycle Bin takes and keeps. The rest is told as left out.
    pub(super) fn fits(items: &[Item], sizes: &[Size], run: &mut Run) -> Vec<usize> {
        let mut rooms: HashMap<String, Option<u64>> = HashMap::new();
        let mut ready = vec![];
        for (n, (item, size)) in items.iter().zip(sizes).enumerate() {
            let root = format!("{}\\", plain(&item.path).get(..2).unwrap_or("").to_uppercase());
            match rooms.entry(root.clone()).or_insert_with(|| room(&root)) {
                None => run.skip(&item.path, NO_BIN),
                Some(_) if size.longest > LONGEST => run.skip(&item.path, "Its path, or one inside it, is too long for the Recycle Bin."),
                Some(left) if size.bytes > *left => run.skip(&item.path, "The Recycle Bin of this drive has no room for it, so it would be gone for good."),
                Some(left) => { *left -= size.bytes; ready.push(n); }
            }
        }
        ready
    }
    pub(super) fn trash(paths: &[&Path], run: &Run) -> Vec<String> {
        let text: Vec<Vec<u16>> = paths.iter().map(|p| wide(OsStr::new(&plain(p)))).collect();
        let there = |n: usize| fs::symlink_metadata(paths[n]).is_ok();
        std::thread::scope(|scope| scope.spawn(|| {
            // The shell wants a thread of its own kind.
            let begun = unsafe { CoInitializeEx(std::ptr::null(), (COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) as u32) } >= 0;
            let mut why = vec![];
            if delete(&text.concat()).is_err() || (0..paths.len()).any(there) {
                // One file in use ends the whole call: the rest goes one by one.
                for n in 0..paths.len() {
                    if !there(n) { continue; }
                    let code = if run.over().is_some() { Err(0) } else { delete(&text[n]) };
                    if !there(n) { continue; }
                    why.push(match code {
                        Err(5 | 0x78) => "This account may not change it.".into(),
                        Err(32 | 33) => "Another program is using it.".into(),
                        _ => "Windows did not take it. It may be in use.".to_string(),
                    });
                }
            }
            if begun { unsafe { CoUninitialize(); } }
            why
        }).join().unwrap_or_default())
    }
    /// `paths`: each with a zero at its end.
    fn delete(paths: &[u16]) -> Result<(), i32> {
        let from: Vec<u16> = paths.iter().copied().chain(Some(0)).collect();
        // WANTNUKEWARNING: should Windows still want to delete for good, it asks the person first.
        let mut op = SHFILEOPSTRUCTW { wFunc: FO_DELETE, pFrom: from.as_ptr(),
            fFlags: (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING) as u16, ..Default::default() };
        match unsafe { SHFileOperationW(&mut op) } { 0 => Ok(()), code => Err(code) }
    }
}

#[cfg(test)]
#[path = "pc_files_tests.rs"]
pub(crate) mod tests;
