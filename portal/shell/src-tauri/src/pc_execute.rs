//! Effects on this PC, called only after a native claim and local permission check.
use crate::{
    pc_policy::{checked_path, in_root},
    pc_sign::digest,
};
use serde_json::{json, Value};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::{Duration, Instant},
};

fn guards(path: &Path, root: &Path) -> Result<Vec<File>, String> {
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        let mut handles = vec![];
        for ancestor in path.ancestors().filter(|p| p.exists() && in_root(p, root)) {
            let file = OpenOptions::new()
                .access_mode(0x80)
                .share_mode(1)
                .custom_flags(0x02000000 | 0x00200000)
                .open(ancestor)
                .map_err(|_| "Path is busy or cannot be held safely")?;
            use std::os::windows::fs::MetadataExt;
            let metadata = file
                .metadata()
                .map_err(|_| "Cannot inspect held directory")?;
            if !metadata.is_dir() || metadata.file_attributes() & 0x400 != 0 {
                return Err("Directory reparse points are refused".into());
            }
            handles.push(file);
        }
        Ok(handles)
    }
    #[cfg(not(windows))]
    {
        let _ = (path, root);
        Ok(vec![])
    }
}
fn read_file(path: &Path) -> Result<Vec<u8>, String> {
    read_file_capped(path, 128 * 1024)
}
/// Paged reads and edits may handle larger files than the whole-file read.
const PAGED_READ_BYTES: usize = 16 * 1024 * 1024;
const EDIT_BYTES: usize = 4 * 1024 * 1024;
fn read_file_capped(path: &Path, cap: usize) -> Result<Vec<u8>, String> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        options.custom_flags(0x00200000).share_mode(1);
    }
    #[cfg(unix)]
    {
        // A pipe would hold this step, and Stop with it, until somebody writes to it.
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NONBLOCK);
    }
    let mut file = options.open(path).map_err(|_| "File could not be opened")?;
    if !file.metadata().is_ok_and(|m| m.is_file()) {
        return Err("This is not an ordinary file (a folder, pipe, socket or device), so it cannot be read".into());
    }
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::*;
        let mut info = BY_HANDLE_FILE_INFORMATION::default();
        if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0
            || info.nNumberOfLinks != 1
            || info.dwFileAttributes & 0x400 != 0
        {
            return Err("Reparse points and multiply linked files are refused".into());
        }
    }
    let mut data = vec![];
    Read::by_ref(&mut file)
        .take(cap as u64 + 1)
        .read_to_end(&mut data)
        .map_err(|_| "File read failed")?;
    if data.len() > cap {
        return Err(if cap == 128 * 1024 {
            "File exceeds the 128 KiB whole-file read limit; read it in pages with offset and limit".into()
        } else {
            format!("File exceeds the {} MiB limit for this operation", cap / 1024 / 1024)
        });
    }
    Ok(data)
}
fn replace(source: &Path, target: &Path) -> Result<(), String> {
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Storage::FileSystem::*;
        let wide = |p: &Path| {
            p.as_os_str()
                .encode_wide()
                .chain(Some(0))
                .collect::<Vec<_>>()
        };
        if unsafe {
            MoveFileExW(
                wide(source).as_ptr(),
                wide(target).as_ptr(),
                MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
            )
        } == 0
        {
            return Err("Atomic Windows replacement failed".into());
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        // The new file keeps the mode of the old one (a script stays runnable).
        if let Ok(meta) = fs::metadata(target) {
            let _ = fs::set_permissions(source, meta.permissions());
        }
        fs::rename(source, target).map_err(|_| "Atomic replacement failed".into())
    }
}
pub fn execute(
    id: &str,
    operation: &str,
    args: &Value,
    root: &Path,
    receipts: &Path,
    cancel: Arc<AtomicBool>,
) -> Value {
    let started = Instant::now();
    let mut result = match perform(id, operation, args, root, receipts, cancel) {
        Ok(value) => value,
        Err(reason) => json!({"status":"failed","reason":reason,"exit_code":null}),
    };
    result["elapsed_ms"] = json!(started.elapsed().as_millis() as u64);
    result
}
fn perform(
    id: &str,
    operation: &str,
    args: &Value,
    root: &Path,
    receipts: &Path,
    cancel: Arc<AtomicBool>,
) -> Result<Value, String> {
    if cancel.load(Ordering::SeqCst) {
        return Ok(json!({"status":"stopped","reason":"Task stopped before dispatch"}));
    }
    if operation == "pc.info" {
        if !args.as_object().is_some_and(|o| o.is_empty()) { return Err("Hardware summary arguments must be an empty object".into()); }
        return hardware(id, receipts, cancel);
    }
    if operation == "pc.local" {
        // LT5: the Local tab's own functions; no folder, no shell.
        return crate::local_pc::perform(args);
    }
    if operation == "pc.open" {
        let raw = args["path"].as_str().ok_or("Missing open path")?;
        if raw.starts_with("https://") || raw.starts_with("http://") {
            if raw.len() > 4096 || raw.contains(['\0', '\r', '\n']) {
                return Err("Invalid URL".into());
            }
        } else {
            let path = checked_path(raw)?;
            if !in_root(&path, root) {
                return Err("Open is outside the native task folder".into());
            }
            // Windows would look for a program with a similar name.
            if !path.exists() { return Err("This file or folder is not there".into()); }
        }
        #[cfg(windows)]
        {
            use std::os::windows::ffi::OsStrExt;
            use windows_sys::Win32::UI::Shell::ShellExecuteW;
            let wide: Vec<u16> = std::ffi::OsStr::new(raw)
                .encode_wide()
                .chain(Some(0))
                .collect();
            let code = unsafe {
                ShellExecuteW(
                    std::ptr::null_mut(),
                    windows_sys::core::w!("open"),
                    wide.as_ptr(),
                    std::ptr::null(),
                    std::ptr::null(),
                    1,
                )
            } as usize;
            if code <= 32 {
                return Err("Windows could not open this result".into());
            }
            return Ok(
                json!({"status":"done","detail":"Windows accepted the default-app open request; app completion is not asserted."}),
            );
        }
        #[cfg(not(windows))]
        {
            hand_over("xdg-open", &[raw]).map_err(|missing| if missing { "This PC has no program to open files with (xdg-open)" } else { "No program on this PC could open this" })?;
            return Ok(json!({"status":"done","detail":"Handed to the default app of this PC. Whether it shows correctly was not checked."}));
        }
    }
    let raw = args[if operation == "pc.run" { "cwd" } else { "path" }]
        .as_str()
        .ok_or("Missing path")?;
    let path = checked_path(raw)?;
    if !in_root(&path, root) {
        return Err("Path is outside this agent's native task folder".into());
    }
    if operation == "pc.run" {
        return run(id, args, &path, receipts, cancel);
    }
    let parent = if operation == "pc.list" || operation == "pc.search" && path.is_dir() {
        path.as_path()
    } else {
        path.parent().ok_or("File has no parent")?
    };
    let _locks = guards(parent, root)?;
    // Resolve again after locking the ancestor directories.
    if checked_path(raw)? != path {
        return Err("Path changed during inspection".into());
    }
    match operation {
        "pc.read" if !args["offset"].is_null() || !args["limit"].is_null() => {
            let data = read_file_capped(&path, PAGED_READ_BYTES)?;
            let text = String::from_utf8_lossy(&data);
            let offset = args["offset"].as_u64().unwrap_or(1).max(1) as usize;
            let limit = args["limit"].as_u64().unwrap_or(crate::pc_text::MAX_LINES as u64) as usize;
            let (content, total, next) = crate::pc_text::read_lines(&text, offset, limit);
            Ok(json!({"status":"done","content":content,"total_lines":total,"next_offset":next,
                "sha256":digest(&data),"bytes":data.len()}))
        }
        "pc.search" => search(args, &path, root, &cancel),
        "pc.read" => {
            let data = read_file(&path)?;
            Ok(
                json!({"status":"done","content":String::from_utf8_lossy(&data),"sha256":digest(&data),"bytes":data.len()}),
            )
        }
        "pc.list" => {
            let mut entries = vec![];
            for entry in fs::read_dir(&path)
                .map_err(|_| "Directory cannot be listed")?
                .take(1001)
            {
                let entry = entry.map_err(|_| "Directory changed while listing")?;
                let kind = entry.file_type().map_err(|_| "Cannot read entry type")?;
                entries.push(json!({"name":entry.file_name().to_string_lossy(),"directory":kind.is_dir(),"symlink":kind.is_symlink()}));
            }
            let truncated = entries.len() > 1000;
            entries.truncate(1000);
            Ok(json!({"status":"done","entries":entries,"truncated":truncated}))
        }
        "pc.write" => {
            let content = args["content"].as_str().ok_or("Missing file content")?;
            if content.len() > 128 * 1024 {
                return Err("PC write exceeds 128 KiB".into());
            }
            let before = path.exists().then(|| read_file(&path)).transpose()?;
            if let Some(existing) = &before {
                if args["preimage_sha256"].as_str() != Some(digest(existing).as_str()) {
                    return Err("preimage_conflict: read the current file and request a fresh native approval".into());
                }
            } else if !args["preimage_sha256"].is_null() {
                return Err("preimage_conflict: expected file is absent".into());
            }
            // Parent creation stays inside the already reviewed task root.
            fs::create_dir_all(parent).map_err(|_| "Cannot create parent directories")?;
            atomic_write(raw, &path, parent, root, content.as_bytes(), &cancel)?;
            let mut answer = json!({"status":"done","sha256":digest(content.as_bytes()),"bytes":content.len()});
            told(&mut answer, &path, before.as_deref(), content);
            Ok(answer)
        }
        "pc.edit" => {
            if !path.is_file() {
                return Err("pc.edit changes an existing file; use pc.write to create one".into());
            }
            let data = read_file_capped(&path, EDIT_BYTES)?;
            let before = String::from_utf8(data).map_err(|_| "pc.edit only changes UTF-8 text files")?;
            let (after, strategy) = crate::pc_text::edit_args(&before, args)?;
            atomic_write(raw, &path, parent, root, after.as_bytes(), &cancel)?;
            let mut answer = json!({"status":"done","matched_by":strategy,"sha256":digest(after.as_bytes()),"bytes":after.len()});
            told(&mut answer, &path, Some(before.as_bytes()), &after);
            Ok(answer)
        }
        _ => Err("Unsupported PC operation".into()),
    }
}
/// For the person: what this step did to the file. A file that was no text has no lines to show.
fn told(answer: &mut Value, path: &Path, before: Option<&[u8]>, after: &str) {
    let mut row = json!({"path": crate::pc_link::plain(path), "what": if before.is_some() { "changed" } else { "new" }});
    if let Ok(old) = std::str::from_utf8(before.unwrap_or_default()) {
        let name = path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        let (diff, added, removed) = crate::pc_text::counted_diff(old, after, &name, 48 * 1024);
        answer["diff"] = json!(diff);
        row["added"] = json!(added);
        row["removed"] = json!(removed);
    }
    answer["changed"] = json!([row]);
    answer["changed_total"] = json!(1);
}
/// Start a program that goes on without Bob: in a session of its own and without the mark of a step,
/// so that neither Stop nor the end of the step ends it. The error says whether `program` is missing.
#[cfg(not(windows))]
pub(crate) fn hand_over(program: &str, args: &[&str]) -> Result<(), bool> {
    use std::process::{Command, Stdio};
    let mut command = Command::new(program);
    crate::pc_unix::clean_environment(&mut command);
    crate::pc_unix::own_session(&mut command, false);
    let mut child = command.args(args).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().map_err(|_| true)?;
    // It may stay as long as the program it starts. An error comes at once.
    for _ in 0..30 {
        match child.try_wait() {
            Ok(Some(status)) if status.success() => break,
            Ok(Some(_)) => return Err(false),
            _ => std::thread::sleep(Duration::from_millis(50)),
        }
    }
    std::thread::spawn(move || { let _ = child.wait(); });
    Ok(())
}
fn atomic_write(raw: &str, path: &Path, parent: &Path, root: &Path, bytes: &[u8], cancel: &AtomicBool) -> Result<(), String> {
    let _new_locks = guards(parent, root)?;
    if checked_path(raw)? != path {
        return Err("Parent changed during atomic-write preparation".into());
    }
    let temp = parent.join(format!(".bob-pc-{}.tmp", uuid::Uuid::new_v4()));
    let written = (|| {
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temp)
            .map_err(|_| "Cannot create atomic write")?;
        file.write_all(bytes)
            .and_then(|_| file.sync_all())
            .map_err(|_| "Cannot persist atomic write")?;
        if cancel.load(Ordering::SeqCst) {
            return Err("Task stopped before replacement".into());
        }
        replace(&temp, path)
    })();
    if written.is_err() {
        let _ = fs::remove_file(&temp);
    }
    written
}

/// Undo: put old bytes back over a file, whole or not at all.
pub(crate) fn put_back(path: &Path, bytes: &[u8]) -> Result<(), String> {
    // On Windows the checked path has another form than the one that was kept for this step.
    let raw = path.to_string_lossy();
    let path = checked_path(&raw)?;
    let parent = path.parent().ok_or("File has no parent")?;
    atomic_write(&raw, &path, parent, parent, bytes, &AtomicBool::new(false))
}
/// Programs a command left running in the background. On Windows the job object ends them.
pub(crate) fn stop_left(chat: Option<&str>) {
    #[cfg(not(windows))]
    crate::pc_unix::stop_left(chat);
    #[cfg(windows)]
    let _ = chat;
}

/// End what an earlier run of Bob left behind; gives back what could not be ended.
pub(crate) fn end_marked(known: &dyn Fn(&str) -> bool) -> std::collections::HashSet<String> {
    #[cfg(not(windows))]
    return crate::pc_unix::end_marked(known);
    #[cfg(windows)]
    { let _ = known; Default::default() }
}

/// Why this write or edit cannot be made on the file as it is now, if so.
pub(crate) fn cannot_apply(operation: &str, args: &Value) -> Option<String> {
    let path = checked_path(args["path"].as_str()?).ok()?;
    if operation == "pc.edit" {
        if !path.is_file() { return Some("pc.edit changes an existing file; use pc.write to create one".into()); }
        let data = match read_file_capped(&path, EDIT_BYTES) { Ok(data) => data, Err(why) => return Some(why) };
        let Ok(before) = String::from_utf8(data) else { return Some("pc.edit only changes UTF-8 text files".into()) };
        return crate::pc_text::edit_args(&before, args).err();
    }
    let expected = args["preimage_sha256"].as_str();
    if !path.exists() { return expected.map(|_| "preimage_conflict: expected file is absent".into()); }
    let now = match read_file(&path) { Ok(data) => digest(&data), Err(why) => return Some(why) };
    (expected != Some(now.as_str())).then(|| if expected.is_none() { "preimage_conflict: this file exists already. Read it, then write with its sha256 as preimage_sha256.".into() }
        else { "preimage_conflict: the file changed since you read it. Read it again, then write with its sha256 as preimage_sha256.".into() })
}

/// What a write would do: the new text, and the change when the file exists.
pub fn write_preview(args: &Value) -> Option<(Value, Option<String>)> {
    const SHOWN: usize = 24 * 1024;
    let path = checked_path(args["path"].as_str()?).ok()?;
    let text = args["content"].as_str()?;
    let mut end = text.len().min(SHOWN);
    while !text.is_char_boundary(end) { end -= 1; }
    let before = path.exists().then(|| read_file(&path).ok().and_then(|data| String::from_utf8(data).ok()));
    let name = path.file_name()?.to_string_lossy().to_string();
    let file = json!({"kind": if before.is_some() { "replaces" } else { "new" }, "bytes": text.len(), "text": &text[..end], "cut": end < text.len()});
    Some((file, before.flatten().map(|before| crate::pc_text::unified_diff(&before, text, &name, SHOWN))))
}

/// sha256 of the file an edit names, as it is now (None if it cannot be read).
pub fn file_digest(args: &Value) -> Option<String> {
    let path = checked_path(args["path"].as_str()?).ok()?;
    read_file_capped(&path, EDIT_BYTES).ok().map(|data| digest(&data))
}

/// The old preview of an edit for the approval card: the diff it would make now.
pub fn edit_preview(args: &Value) -> Option<String> {
    let path = checked_path(args["path"].as_str()?).ok()?;
    let data = read_file_capped(&path, EDIT_BYTES).ok()?;
    let before = String::from_utf8(data).ok()?;
    let name = path.file_name()?.to_string_lossy().to_string();
    Some(match crate::pc_text::edit_args(&before, args) {
        Ok((after, _)) => crate::pc_text::unified_diff(&before, &after, &name, 24 * 1024),
        Err(why) => format!("This edit would not apply to the file as it is now: {why}"),
    })
}

const SEARCH_FILES: usize = 20_000;
const SEARCH_FILE_BYTES: u64 = 2 * 1024 * 1024;
const SEARCH_OUTPUT: usize = 50 * 1024;
pub(crate) const SKIP_DIRS: [&str; 8] = [".git", "node_modules", "target", ".venv", "__pycache__", ".hg", ".svn", "dist-runtime"];

fn reparse_point(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        meta.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    {
        meta.file_type().is_symlink()
    }
}

/// Bounded search inside the task folder. Never follows links or junctions, skips build and
/// VCS folders, binary files and BoB's protected stores.
fn search(args: &Value, path: &Path, root: &Path, cancel: &AtomicBool) -> Result<Value, String> {
    let pattern = args["pattern"].as_str().ok_or("Missing search pattern")?;
    let literal = args["literal"].as_bool().unwrap_or(false);
    let insensitive = args["case_insensitive"].as_bool().unwrap_or(false);
    let source = if literal { regex::escape(pattern) } else { pattern.to_string() };
    let rx = regex::RegexBuilder::new(&source).case_insensitive(insensitive).size_limit(1 << 22).build()
        .map_err(|e| format!("Bad pattern: {e}"))?;
    let glob = match args["glob"].as_str() { Some(g) => Some(crate::pc_text::glob_regex(g)?), None => None };
    let mode = args["mode"].as_str().unwrap_or("content");
    if !matches!(mode, "content" | "files" | "count") {
        return Err("mode is content, files or count".into());
    }
    let context = args["context"].as_u64().unwrap_or(0).min(5) as usize;
    let offset = args["offset"].as_u64().unwrap_or(0) as usize;
    let limit = args["limit"].as_u64().unwrap_or(200).clamp(1, 2000) as usize;
    let base = if path.is_dir() { path.to_path_buf() } else { path.parent().unwrap_or(path).to_path_buf() };
    let mut stack = vec![path.to_path_buf()];
    let (mut files, mut skipped_large, mut skipped_binary) = (0usize, 0usize, 0usize);
    let mut truncated = false;
    let mut found = 0usize; // matches (content) or files (files) or files with matches (count)
    let mut total_matches = 0usize;
    let mut out = String::new();
    let emit = |line: String, out: &mut String| {
        if out.len() + line.len() + 1 > SEARCH_OUTPUT { return false; }
        out.push_str(&line);
        out.push('\n');
        true
    };
    let mut output_full = false;
    while let Some(dir_or_file) = stack.pop() {
        if cancel.load(Ordering::SeqCst) {
            return Ok(json!({"status":"stopped","reason":"Task stopped during search"}));
        }
        let meta = fs::symlink_metadata(&dir_or_file).map_err(|_| "Cannot inspect a search path")?;
        if reparse_point(&meta) || !in_root(&dir_or_file, root) {
            continue;
        }
        let lower = dir_or_file.to_string_lossy().replace('\\', "/").to_lowercase();
        if crate::pc_policy::secret_store(&format!("/{lower}")) || crate::pc_policy::sign_in_file(&dir_or_file) {
            continue;
        }
        if meta.is_dir() {
            let mut entries: Vec<_> = match fs::read_dir(&dir_or_file) {
                Ok(rd) => rd.filter_map(|e| e.ok()).map(|e| e.path()).collect(),
                Err(_) => continue,
            };
            entries.sort();
            for entry in entries.into_iter().rev() {
                let name = entry.file_name().map(|n| n.to_string_lossy().to_lowercase()).unwrap_or_default();
                if entry.is_dir() && SKIP_DIRS.contains(&name.as_str()) { continue; }
                stack.push(entry);
            }
            continue;
        }
        let rel = dir_or_file.strip_prefix(&base).unwrap_or(&dir_or_file).to_string_lossy().replace('\\', "/");
        if let Some(g) = &glob {
            let name = dir_or_file.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
            if !g.is_match(&rel) && !g.is_match(&name) { continue; }
        }
        files += 1;
        if files > SEARCH_FILES { truncated = true; break; }
        if meta.len() > SEARCH_FILE_BYTES { skipped_large += 1; continue; }
        let Ok(data) = read_file_capped(&dir_or_file, SEARCH_FILE_BYTES as usize) else { continue };
        if data[..data.len().min(8192)].contains(&0) { skipped_binary += 1; continue; }
        let text = String::from_utf8_lossy(&data);
        let lines: Vec<&str> = text.split('\n').map(|l| l.strip_suffix('\r').unwrap_or(l)).collect();
        let hits: Vec<usize> = lines.iter().enumerate().filter(|(_, l)| rx.is_match(l)).map(|(i, _)| i).collect();
        if hits.is_empty() { continue; }
        total_matches += hits.len();
        match mode {
            "files" | "count" => {
                if found >= offset && found < offset + limit && !output_full {
                    let line = if mode == "files" { rel.clone() } else { format!("{rel}:{}", hits.len()) };
                    output_full = !emit(line, &mut out);
                }
                found += 1;
            }
            _ => {
                let mut shown_to = 0usize;
                for &h in &hits {
                    if found >= offset && found < offset + limit && !output_full {
                        let from = h.saturating_sub(context).max(shown_to);
                        for c in from..h {
                            output_full |= !emit(format!("{rel}-{}-{}", c + 1, crate_clip(lines[c])), &mut out);
                        }
                        output_full |= !emit(format!("{rel}:{}:{}", h + 1, crate_clip(lines[h])), &mut out);
                        let to = (h + context + 1).min(lines.len());
                        for c in h + 1..to {
                            if !hits.contains(&c) {
                                output_full |= !emit(format!("{rel}-{}-{}", c + 1, crate_clip(lines[c])), &mut out);
                            }
                        }
                        shown_to = to;
                    }
                    found += 1;
                }
            }
        }
    }
    let shown = found.saturating_sub(offset).min(limit);
    let next = (offset + shown < found && !output_full).then_some(offset + shown);
    let unit = if mode == "content" { "matches" } else { "files" };
    let mut note = format!("[{found} {unit} ({total_matches} matching lines) in {} files searched", files.min(SEARCH_FILES));
    if shown < found { note.push_str(&format!("; showing {}-{}", offset + 1, offset + shown)); }
    if let Some(n) = next { note.push_str(&format!("; next offset {n}")); }
    if output_full { note.push_str("; output limit reached, narrow the search"); }
    if truncated { note.push_str(&format!("; stopped after {SEARCH_FILES} files, narrow the path or glob")); }
    if skipped_large > 0 { note.push_str(&format!("; {skipped_large} files over 2 MiB skipped")); }
    if skipped_binary > 0 { note.push_str(&format!("; {skipped_binary} binary files skipped")); }
    note.push(']');
    out.push_str(&note);
    Ok(json!({"status":"done","content":out,"matches":found,"next_offset":next,
        "truncated":truncated || output_full,"files_searched":files.min(SEARCH_FILES)}))
}
fn crate_clip(line: &str) -> String {
    if line.chars().count() <= 500 { line.to_string() } else { format!("{}…", line.chars().take(500).collect::<String>()) }
}

// Normalize only the execution copy, after policy/approval have inspected the request.
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct HardwareSummary {
    processors: Vec<Processor>, memory: HardwareMemory, graphics: Vec<Graphics>, disks: Vec<Disk>, windows: WindowsVersion,
}
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Processor { name: String, cores: u32, threads: u32 }
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct HardwareMemory { total_bytes: u64, free_bytes: u64 }
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Graphics { name: String, driver_version: String, dedicated_bytes: Option<u64>, used_bytes: Option<u64> }
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Disk { drive: String, total_bytes: u64, free_bytes: u64 }
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct WindowsVersion { version: String, build: String, edition: String }
fn hardware_result(text: &str) -> Result<Value, String> {
    let data: HardwareSummary = serde_json::from_str(text.trim_start_matches('\u{feff}').trim()).map_err(|_| "Windows hardware summary was incomplete")?;
    if data.processors.is_empty() || data.memory.total_bytes == 0 || data.windows.build.is_empty() {
        return Err("Windows hardware summary was incomplete".into());
    }
    let gib = |v: u64| format!("{:.1} GiB", v as f64 / 1073741824.0);
    let cpu = data.processors.iter().map(|p| format!("{} ({} cores / {} threads)", p.name, p.cores, p.threads)).collect::<Vec<_>>().join("; ");
    let gpu = data.graphics.iter().map(|g| format!("{} · {} dedicated · driver {}", g.name, g.dedicated_bytes.map(gib).unwrap_or("memory unavailable".into()), g.driver_version)).collect::<Vec<_>>().join("; ");
    let disks = data.disks.iter().map(|d| format!("{} {} free / {} total", d.drive, gib(d.free_bytes), gib(d.total_bytes))).collect::<Vec<_>>().join("; ");
    let summary = format!("Processor: {cpu}\nMemory: {} free / {} total\nGraphics: {gpu}\nDisks: {disks}\n{} · version {} · build {}", gib(data.memory.free_bytes), gib(data.memory.total_bytes), data.windows.edition, data.windows.version, data.windows.build);
    Ok(json!({"status":"done","hardware":data,"summary":summary,"stdout":summary,"exit_code":0}))
}
fn hardware(id: &str, receipts: &Path, cancel: Arc<AtomicBool>) -> Result<Value, String> {
    #[cfg(not(windows))]
    { let _ = (id, receipts, cancel); crate::pc_unix::hardware() }
    #[cfg(windows)]
    {
        // No request data enters the command, and the same job/timeout/cancel containment is used as pc.run.
        let system32 = PathBuf::from(std::env::var_os("SystemRoot").ok_or("Windows directory unavailable")?).join("System32");
        let result = run(id, &json!({"shell":"powershell","argv":["-Command",include_str!("pc_hardware.ps1")],"timeout_s":20}), &system32, receipts, cancel)?;
        if result["status"] != "done" {
            return Ok(json!({"status":result["status"],"reason":"Hardware summary could not complete within its native execution limits","exit_code":result["exit_code"]}));
        }
        let path = receipts.join(format!("{id}.stdout"));
        let mut bytes = Vec::new();
        File::open(path).map_err(|_| "Hardware receipt unavailable")?.take(128 * 1024).read_to_end(&mut bytes).map_err(|_| "Hardware receipt unavailable")?;
        hardware_result(&String::from_utf8_lossy(&bytes))
    }
}

fn shell_argv<'a>(shell: &str, argv: &'a [&'a str]) -> Result<&'a [&'a str], String> {
    let name = argv.first().and_then(|arg| arg.rsplit(['\\', '/']).next());
    let names: &[&str] = match shell {
        "powershell" => &["powershell", "powershell.exe", "pwsh", "pwsh.exe"],
        "cmd" => &["cmd", "cmd.exe"],
        _ => return Err("Choose PowerShell or cmd".into()),
    };
    let repeated =
        name.is_some_and(|name| names.iter().any(|shell| name.eq_ignore_ascii_case(shell)));
    let argv = if repeated { &argv[1..] } else { argv };
    if argv.is_empty() {
        return Err("Command argv is empty after removing the repeated shell name".into());
    }
    Ok(argv)
}

/// PowerShell writes in the PC's old code page, where Thai becomes "?" and "é" is no UTF-8, so the
/// script first sets UTF-8. cmd takes its text as it is: it does not know the \" that Rust writes.
/// Only the copy that runs changes, after it was checked and shown.
#[cfg(windows)]
fn windows_words(command: &mut std::process::Command, shell: &str, argv: &[&str]) {
    use std::os::windows::process::CommandExt;
    let mut value = false; // the word before takes a value, as in -ExecutionPolicy Bypass
    let mut own = true; // after -File, or after a script without -Command, the words are the script's
    let flag = |word: &&str| {
        let word = word.to_ascii_lowercase();
        if shell != "powershell" { return word == "/c"; }
        let is = |name: &str| word.len() > 1 && name.starts_with(&word);
        own = own && !is("-file") && (value || word.starts_with('-'));
        value = word.starts_with('-') && !["-no", "-s", "-m"].iter().any(|switch| word.starts_with(switch));
        own && is("-command")
    };
    let Some(at) = argv.iter().position(flag).filter(|at| at + 1 < argv.len()) else {
        command.args(argv);
        return;
    };
    let (before, words) = (&argv[..=at], &argv[at + 1..]);
    if shell == "powershell" {
        let first = words[0].trim_start().to_ascii_lowercase();
        // These two must stay the first words of a script.
        let set = if first.starts_with("param") || first.starts_with("using") { "" } else { "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);" };
        command.args(before).arg(format!("{set}{}", words[0])).args(&words[1..]);
        return;
    }
    let text = match words {
        [text] => (*text).to_owned(),
        _ => words.iter().map(|word| if word.contains([' ', '\t']) && !word.contains('"') { format!("\"{word}\"") } else { (*word).to_owned() })
            .collect::<Vec<_>>().join(" "),
    };
    command.args(&argv[..at]).raw_arg(format!("/s /c \"{text}\""));
}

fn run(
    id: &str,
    args: &Value,
    cwd: &Path,
    receipts: &Path,
    cancel: Arc<AtomicBool>,
) -> Result<Value, String> {
    #[cfg(not(windows))]
    if args["shell"] == "bash" { return crate::pc_unix::run(id, args, cwd, receipts, cancel); }
    use std::process::{Command, Stdio};
    let shell = args["shell"].as_str().ok_or("Choose PowerShell or cmd")?;
    let argv: Vec<&str> = args["argv"]
        .as_array()
        .filter(|a| !a.is_empty() && a.len() <= 64)
        .ok_or("Invalid command argv")?
        .iter()
        .map(|v| {
            v.as_str()
                .filter(|s| !s.contains('\0') && s.len() <= 8192)
                .ok_or("Invalid command argument")
        })
        .collect::<Result<_, _>>()?;
    let argv = shell_argv(shell, &argv)?;
    let timeout = args["timeout_s"]
        .as_u64()
        .filter(|v| *v >= 1 && *v <= 600)
        .ok_or("Choose a timeout from 1 to 600 seconds")?;
    #[cfg(windows)]
    let program = PathBuf::from(
        std::env::var_os("SystemRoot").ok_or("Windows directory unavailable")?,
    )
    .join(match shell {
        "powershell" => r"System32\WindowsPowerShell\v1.0\powershell.exe",
        // cmd also parses its executable command line: a forward slash in
        // argv[0] changes its interpretation even though CreateProcess accepts it.
        "cmd" => r"System32\cmd.exe",
        _ => return Err("Choose PowerShell or cmd".into()),
    });
    #[cfg(not(windows))]
    let program = {
        let _ = (shell, argv, timeout);
        return Err("This PC runs bash, not PowerShell or cmd".into());
        #[allow(unreachable_code)]
        PathBuf::new()
    };
    fs::create_dir_all(receipts).map_err(|_| "Cannot create native command receipt directory")?;
    let stdout = receipts.join(format!("{id}.stdout"));
    let stderr = receipts.join(format!("{id}.stderr"));
    let mut command = Command::new(program);
    command
        .current_dir(cwd)
        .stdin(Stdio::null())
        .stdout(File::create(&stdout).map_err(|_| "Cannot capture stdout")?)
        .stderr(File::create(&stderr).map_err(|_| "Cannot capture stderr")?);
    if shell == "powershell" {
        command.args(["-NoLogo", "-NoProfile", "-NonInteractive"]);
    } else {
        command.arg("/d");
    }
    #[cfg(not(windows))]
    command.args(argv);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        windows_words(&mut command, shell, argv);
        command.creation_flags(0x08000000);
    }
    let mut child = command
        .spawn()
        .map_err(|_| "Windows command could not start")?;
    #[cfg(windows)]
    let job = match crate::windows::owned_job(&child) {
        Ok(job) => job,
        Err(_) => {
            let _ = child.kill();
            let _ = child.wait();
            return Err("Windows command containment unavailable".into());
        }
    };
    let deadline = Instant::now() + Duration::from_secs(timeout);
    let (status, code, reason) = loop {
        if cancel.load(Ordering::SeqCst) || Instant::now() >= deadline {
            let stopped = cancel.load(Ordering::SeqCst);
            #[cfg(windows)]
            drop(job);
            let _ = child.kill();
            let reaped = child.wait().is_ok();
            break (
                if !reaped {
                    "unknown"
                } else if stopped {
                    "stopped"
                } else {
                    "failed"
                },
                None,
                if stopped {
                    "Task stopped"
                } else {
                    "Command timeout"
                },
            );
        }
        match child.try_wait() {
            Ok(Some(status)) => {
                break (
                    if status.success() { "done" } else { "failed" },
                    status.code(),
                    if status.success() {
                        "Command exited successfully"
                    } else {
                        "Command exited with an error"
                    },
                )
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(100)),
            Err(_) => {
                break (
                    "unknown",
                    None,
                    "Windows could not establish command completion",
                )
            }
        }
    };
    let preview = |p: &Path| {
        let mut bytes = vec![];
        if let Ok(file) = File::open(p) {
            let _ = file.take(8192).read_to_end(&mut bytes);
        }
        String::from_utf8_lossy(&bytes).into_owned()
    };
    Ok(
        json!({"status":status,"exit_code":code,"reason":reason,"stdout":preview(&stdout),"stderr":preview(&stderr),
        "full_stdout_receipt":stdout,"full_stderr_receipt":stderr,"display_limit_bytes":8192}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(unix)]
    #[test]
    fn a_program_handed_over_goes_on_alone() {
        assert_eq!([hand_over("bob-no-such-program", &[]), hand_over("false", &[]), hand_over("true", &[])], [Err(true), Err(false), Ok(())]);
        // It ends with neither Stop nor the step: it has a session of its own and no mark of a step.
        let note = std::env::temp_dir().join(format!("bob-alone-{}", uuid::Uuid::new_v4()));
        hand_over("sh", &["-c", "echo $$ > \"$0\"; exec sleep 20", note.to_str().unwrap()]).unwrap();
        let id: i32 = std::fs::read_to_string(&note).unwrap().trim().parse().unwrap();
        std::fs::remove_file(note).unwrap();
        stop_left(None);
        assert_eq!(unsafe { (libc::getsid(id), libc::kill(id, 0)) }, (id, 0));
        unsafe { libc::kill(id, libc::SIGKILL); }
    }
    #[test]
    fn hardware_summary_shape_rejects_forbidden_fields_and_empty_args_only() {
        let fixture = json!({"processors":[{"name":"Fixture CPU","cores":8,"threads":16}],
            "memory":{"total_bytes":34359738368u64,"free_bytes":17179869184u64},
            "graphics":[{"name":"Fixture GPU","driver_version":"1.2","dedicated_bytes":25769803776u64,"used_bytes":1073741824u64}],
            "disks":[{"drive":"C:","total_bytes":1099511627776u64,"free_bytes":549755813888u64}],
            "windows":{"version":"10.0","build":"26100","edition":"Windows 11"}});
        let result = hardware_result(&fixture.to_string()).unwrap();
        assert_eq!(result["status"], "done");
        assert_eq!(result["hardware"], fixture);
        assert!(result["summary"].as_str().unwrap().contains("24.0 GiB dedicated"));
        for forbidden in ["user_name","computer_name","serial_number","network_identifiers","installed_software"] {
            assert!(!result.to_string().contains(forbidden));
            let mut bad = fixture.clone(); bad[forbidden] = json!("forbidden");
            assert!(hardware_result(&bad.to_string()).is_err());
            let mut bad = fixture.clone(); bad["graphics"][0][forbidden] = json!("forbidden");
            assert!(hardware_result(&bad.to_string()).is_err());
        }
        let script = include_str!("pc_hardware.ps1");
        assert!(script.contains("HardwareInformation.qwMemorySize"));
        assert!(script.contains("--query-gpu=name,memory.total,memory.used,driver_version"));
        for forbidden in ["AdapterRAM", "SerialNumber", "UserName", "ComputerName", "Win32_Product", "Win32_Network"] { assert!(!script.contains(forbidden)); }
        let result = execute("info-invalid", "pc.info", &json!({"command":"anything"}), Path::new(""), Path::new(""), Arc::new(AtomicBool::new(false)));
        assert_eq!(result["status"], "failed");
        assert!(result["reason"].as_str().unwrap().contains("empty object"));
    }
    fn fb_root(tag: &str) -> (PathBuf, PathBuf) {
        let root = std::env::temp_dir().join(format!("bob-pc-{tag}-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let canonical = fs::canonicalize(&root).unwrap();
        (root, canonical)
    }
    fn fb_run(op: &str, args: Value, canonical: &Path, root: &Path) -> Value {
        execute("fb", op, &args, canonical, root, Arc::new(AtomicBool::new(false)))
    }
    #[test]
    fn paged_read_numbers_lines_and_reads_past_the_whole_file_limit() {
        let (root, canonical) = fb_root("paged");
        let path = root.join("big.txt");
        let text: String = (1..=30_000).map(|n| format!("row {n}\r\n")).collect();
        fs::write(&path, &text).unwrap();
        // Whole-file read keeps its 128 KiB limit and says how to page.
        let whole = fb_run("pc.read", json!({"path":path}), &canonical, &root);
        assert!(whole["reason"].as_str().unwrap().contains("offset and limit"), "{whole}");
        let page = fb_run("pc.read", json!({"path":path,"offset":29_999,"limit":5}), &canonical, &root);
        assert_eq!(page["status"], "done", "{page}");
        assert_eq!(page["content"], "29999|row 29999\n30000|row 30000\n[lines 29999-30000 of 30000; end]");
        assert_eq!(page["total_lines"], 30_000);
        assert!(page["next_offset"].is_null());
        let first = fb_run("pc.read", json!({"path":path,"limit":2}), &canonical, &root);
        assert_eq!(first["next_offset"], 3);
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn search_modes_globs_skips_and_paging() {
        let (root, canonical) = fb_root("search");
        fs::create_dir_all(root.join("src/deep")).unwrap();
        fs::create_dir_all(root.join("node_modules/x")).unwrap();
        fs::create_dir_all(root.join(".git")).unwrap();
        fs::write(root.join("src/main.rs"), "fn main() {\n    let needle = 1;\n    println!(\"a.b\");\n}\n").unwrap();
        fs::write(root.join("src/deep/lib.rs"), "// Needle here\npub fn x() {}\n").unwrap();
        fs::write(root.join("src/notes.md"), "needle in notes\n").unwrap();
        fs::write(root.join("node_modules/x/index.js"), "needle\n").unwrap();
        fs::write(root.join(".git/config"), "needle\n").unwrap();
        fs::write(root.join("src/blob.bin"), b"needle\0\0binary").unwrap();
        let run = |args: Value| fb_run("pc.search", args, &canonical, &root);
        let all = run(json!({"path":root,"pattern":"needle"}));
        assert_eq!(all["status"], "done", "{all}");
        let content = all["content"].as_str().unwrap();
        assert!(content.contains("src/main.rs:2:    let needle = 1;"), "{content}");
        assert!(content.contains("src/notes.md:1:needle in notes"));
        assert!(!content.contains("node_modules") && !content.contains(".git") && !content.contains("blob.bin"));
        assert!(content.contains("1 binary files skipped"), "{content}");
        assert_eq!(all["matches"], 2);
        let ci = run(json!({"path":root,"pattern":"needle","case_insensitive":true,"glob":"*.rs","mode":"files"}));
        assert_eq!(ci["matches"], 2, "{ci}");
        assert!(ci["content"].as_str().unwrap().starts_with("src/deep/lib.rs\nsrc/main.rs\n"), "{ci}");
        let count = run(json!({"path":root,"pattern":"needle","glob":"src/**/*.md","mode":"count"}));
        assert!(count["content"].as_str().unwrap().starts_with("src/notes.md:1\n"), "{count}");
        // Regex versus literal.
        let regex = run(json!({"path":root.join("src/main.rs"),"pattern":"a.b"}));
        assert_eq!(regex["matches"], 1, "{regex}");
        let rx_any = run(json!({"path":root,"pattern":"n..dle","glob":"*.md"}));
        assert_eq!(rx_any["matches"], 1);
        let literal = run(json!({"path":root,"pattern":"n..dle","literal":true}));
        assert_eq!(literal["matches"], 0);
        // Context lines and paging.
        let ctx = run(json!({"path":root.join("src/main.rs"),"pattern":"needle","context":1}));
        assert!(ctx["content"].as_str().unwrap().starts_with("main.rs-1-fn main() {\nmain.rs:2:    let needle = 1;\nmain.rs-3-"), "{ctx}");
        let page = run(json!({"path":root,"pattern":"needle","limit":1}));
        assert_eq!(page["next_offset"], 1, "{page}");
        let page2 = run(json!({"path":root,"pattern":"needle","limit":1,"offset":1}));
        assert!(page2["next_offset"].is_null() && page2["content"].as_str().unwrap().contains("showing 2-2"), "{page2}");
        assert_eq!(run(json!({"path":root,"pattern":"("}))["status"], "failed");
        // Outside the task folder and relative components are refused.
        assert_eq!(run(json!({"path":std::env::temp_dir(),"pattern":"x"}))["status"], "failed");
        assert_eq!(run(json!({"path":format!("{}/src/../..", root.display()),"pattern":"x"}))["status"], "failed");
        fs::remove_dir_all(root).unwrap();
    }
    #[cfg(windows)]
    #[test]
    fn search_never_follows_junctions() {
        let (root, canonical) = fb_root("junction");
        let (outside, _) = fb_root("junction-target");
        fs::write(outside.join("secret.txt"), "needle outside\n").unwrap();
        fs::write(root.join("inside.txt"), "needle inside\n").unwrap();
        let status = std::process::Command::new("cmd")
            .args(["/C", "mklink", "/J"]).arg(root.join("link")).arg(&outside)
            .output().unwrap();
        assert!(status.status.success(), "{status:?}");
        let found = fb_run("pc.search", json!({"path":root,"pattern":"needle"}), &canonical, &root);
        let content = found["content"].as_str().unwrap();
        assert!(content.contains("inside.txt") && !content.contains("outside"), "{content}");
        // Searching through the junction itself is refused by path checking.
        let through = fb_run("pc.search", json!({"path":root.join("link"),"pattern":"needle"}), &canonical, &root);
        assert_eq!(through["status"], "failed", "{through}");
        fs::remove_dir(root.join("link")).unwrap();
        fs::remove_dir_all(root).unwrap();
        fs::remove_dir_all(outside).unwrap();
    }
    #[test]
    fn edit_keeps_line_endings_reports_diff_and_refuses_ambiguity() {
        let (root, canonical) = fb_root("edit");
        let path = root.join("a.py");
        fs::write(&path, "def f():\r\n    x = 1   \r\n    return x\r\n").unwrap();
        let done = fb_run("pc.edit", json!({"path":path,"old":"x = 1\nreturn x","new":"x = 2\nreturn x"}), &canonical, &root);
        assert_eq!(done["status"], "done", "{done}");
        assert_eq!(done["matched_by"], "indentation");
        assert_eq!(fs::read_to_string(&path).unwrap(), "def f():\r\n    x = 2\r\n    return x\r\n");
        let diff = done["diff"].as_str().unwrap();
        assert!(diff.starts_with("--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,3 @@\n def f():\n-    x = 1   \n+    x = 2\n"), "{diff}");
        let exact = fb_run("pc.edit", json!({"path":path,"old":"x = 2","new":"x = 3"}), &canonical, &root);
        assert_eq!(exact["matched_by"], "exact", "{exact}");
        let twice = fb_run("pc.edit", json!({"path":path,"old":"x","new":"y"}), &canonical, &root);
        assert!(twice["reason"].as_str().unwrap().contains("matches 2 places"), "{twice}");
        let all = fb_run("pc.edit", json!({"path":path,"old":"x","new":"y","replace_all":true}), &canonical, &root);
        assert_eq!(all["status"], "done", "{all}");
        assert_eq!(fs::read_to_string(&path).unwrap(), "def f():\r\n    y = 3\r\n    return y\r\n");
        let missing = fb_run("pc.edit", json!({"path":root.join("new.txt"),"old":"a","new":"b"}), &canonical, &root);
        assert!(missing["reason"].as_str().unwrap().contains("use pc.write"), "{missing}");
        fs::write(root.join("latin1.txt"), b"caf\xe9\n").unwrap();
        let bad = fb_run("pc.edit", json!({"path":root.join("latin1.txt"),"old":"caf","new":"x"}), &canonical, &root);
        assert!(bad["reason"].as_str().unwrap().contains("UTF-8"), "{bad}");
        // The approval card preview is the diff the edit would make now.
        let preview = edit_preview(&json!({"path":path,"old":"y = 3","new":"y = 4"})).unwrap();
        assert!(preview.contains("-    y = 3\n+    y = 4\n"), "{preview}");
        assert!(edit_preview(&json!({"path":path,"old":"nope","new":"x"})).unwrap().contains("would not apply"));
        let leftovers: Vec<_> = fs::read_dir(&root).unwrap().filter_map(|e| e.ok())
            .filter(|e| e.file_name().to_string_lossy().ends_with(".tmp")).collect();
        assert!(leftovers.is_empty());
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn atomic_write_readback_preimage_and_scope() {
        let root = std::env::temp_dir().join(format!("bob-pc-files-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let canonical = fs::canonicalize(&root).unwrap();
        let path = root.join("nested/hello.txt");
        let cancel = Arc::new(AtomicBool::new(false));
        let first = json!({"path":path,"content":"first","preimage_sha256":null});
        let result = execute(
            "test",
            "pc.write",
            &first,
            &canonical,
            &root,
            cancel.clone(),
        );
        assert_eq!(result["status"], "done", "{result}");
        let read = execute(
            "read",
            "pc.read",
            &json!({"path":path}),
            &canonical,
            &root,
            cancel.clone(),
        );
        assert_eq!(read["content"], "first");
        let conflict = execute(
            "edit",
            "pc.write",
            &json!({"path":path,"content":"bad","preimage_sha256":null}),
            &canonical,
            &root,
            cancel.clone(),
        );
        assert_eq!(conflict["status"], "failed");
        let edited = execute(
            "edit",
            "pc.write",
            &json!({"path":path,"content":"second","preimage_sha256":read["sha256"]}),
            &canonical,
            &root,
            cancel.clone(),
        );
        assert_eq!(edited["status"], "done", "{edited}");
        assert_eq!(fs::read_to_string(path).unwrap(), "second");
        let outside = execute(
            "outside",
            "pc.read",
            &json!({"path":std::env::temp_dir().join("outside")}),
            &canonical,
            &root,
            cancel,
        );
        assert_eq!(outside["status"], "failed");
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn command_argv_skips_only_one_matching_shell_name() {
        for name in [
            "powershell",
            "PowerShell.EXE",
            "pwsh",
            "PWSH.exe",
            r"C:\Program Files\PowerShell\7\pwsh.exe",
            "C:/Windows/PowerShell.EXE",
        ] {
            let argv = [name, "-NoProfile", "-Command", "$c=1; Write-Output $c"];
            assert_eq!(shell_argv("powershell", &argv).unwrap(), &argv[1..]);
        }
        for name in [
            "cmd",
            "CMD.EXE",
            r"C:\Windows\System32\cmd.exe",
            "C:/Windows/CmD",
        ] {
            let argv = [name, "/C", "echo fixture"];
            assert_eq!(shell_argv("cmd", &argv).unwrap(), &argv[1..]);
        }
        for (shell, argv) in [
            ("powershell", vec!["-Command", "$c=1"]),
            ("powershell", vec!["cmd", "/C", "echo fixture"]),
            ("cmd", vec!["powershell", "-Command", "$c=1"]),
            ("cmd", vec!["mycmd.exe", "/C", "echo fixture"]),
            ("powershell", vec!["pwsh.exe -Command", "echo fixture"]),
        ] {
            assert_eq!(shell_argv(shell, &argv).unwrap(), argv.as_slice());
        }
        let twice = ["powershell", "pwsh", "-Command", "$c=1"];
        assert_eq!(shell_argv("powershell", &twice).unwrap(), &twice[1..]);
        for (shell, argv) in [
            ("powershell", vec!["pwsh"]),
            ("cmd", vec!["CMD.EXE"]),
            ("cmd", vec![]),
        ] {
            assert!(shell_argv(shell, &argv).unwrap_err().contains("empty"));
        }
    }

    #[cfg(windows)]
    #[test]
    #[ignore = "Live hardware integration requires Windows CIM/WMI access; restricted sandboxes deny it"]
    fn windows_hardware_summary_uses_contained_fixed_command() {
        let root = std::env::temp_dir().join(format!("bob-pc-hardware-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let result = execute("hardware", "pc.info", &json!({}), Path::new(""), &root, Arc::new(AtomicBool::new(false)));
        assert_eq!(result["status"], "done", "{result}");
        assert!(result["hardware"]["processors"].as_array().is_some_and(|p| !p.is_empty()));
        assert!(result["hardware"]["memory"]["total_bytes"].as_u64().unwrap() > 0);
        assert!(result["hardware"]["graphics"].is_array());
        assert!(result["hardware"]["disks"].is_array());
        assert!(!result["hardware"]["windows"]["build"].as_str().unwrap().is_empty());
        fs::remove_dir_all(root).unwrap();
    }
    #[cfg(windows)]
    #[test]
    fn windows_repeated_shell_keeps_script_variables_literal() {
        let root = std::env::temp_dir().join(format!("bob-pc-argv-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let canonical = fs::canonicalize(&root).unwrap();
        for (id, shell, argv, expected) in [
            (
                "ps",
                "powershell",
                vec![
                    "PowerShell.EXE",
                    "-NoProfile",
                    "-Command",
                    "$c=41; Write-Output ($c + 1)",
                ],
                "42",
            ),
            (
                "cmd",
                "cmd",
                vec![r"C:\Windows\System32\CMD.EXE", "/C", "echo fixture"],
                "fixture",
            ),
        ] {
            let result = execute(
                id,
                "pc.run",
                &json!({"shell":shell,"argv":argv,"cwd":root,"timeout_s":10}),
                &canonical,
                &root,
                Arc::new(AtomicBool::new(false)),
            );
            assert_eq!(result["status"], "done", "{result}");
            assert_eq!(result["stdout"].as_str().unwrap().trim(), expected);
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn windows_commands_keep_full_output_nonzero_timeout_and_stop_distinct() {
        let root = std::env::temp_dir().join(format!("bob-pc-command-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let canonical = fs::canonicalize(&root).unwrap();
        let args = |script: &str, timeout: u64| json!({"shell":"powershell","argv":["-Command",script],"cwd":root,"timeout_s":timeout});
        let result = execute(
            "success",
            "pc.run",
            &args("Write-Output ('x' * 12000)", 10),
            &canonical,
            &root,
            Arc::new(AtomicBool::new(false)),
        );
        assert_eq!(result["status"], "done", "{result}");
        assert_eq!(result["exit_code"], 0);
        assert!(result["stdout"].as_str().unwrap().len() <= 8192);
        assert!(fs::metadata(root.join("success.stdout")).unwrap().len() > 12000);
        let failed = execute(
            "failed",
            "pc.run",
            &args("exit 7", 10),
            &canonical,
            &root,
            Arc::new(AtomicBool::new(false)),
        );
        assert_eq!(failed["status"], "failed");
        assert_eq!(failed["exit_code"], 7);
        let cmd = execute(
            "cmd-failed",
            "pc.run",
            &json!({"shell":"cmd","argv":["/C","exit","7"],"cwd":root,"timeout_s":10}),
            &canonical,
            &root,
            Arc::new(AtomicBool::new(false)),
        );
        assert_eq!(cmd["status"], "failed", "{cmd}");
        assert_eq!(cmd["exit_code"], 7, "{cmd}");
        let timed = execute(
            "timed",
            "pc.run",
            &args("Start-Sleep -Seconds 5", 1),
            &canonical,
            &root,
            Arc::new(AtomicBool::new(false)),
        );
        assert_eq!(timed["status"], "failed");
        assert_eq!(timed["reason"], "Command timeout");
        let cancel = Arc::new(AtomicBool::new(false));
        let trigger = cancel.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(300));
            trigger.store(true, Ordering::SeqCst);
        });
        let stopped = execute(
            "stopped",
            "pc.run",
            &args("Start-Sleep -Seconds 5", 10),
            &canonical,
            &root,
            cancel,
        );
        assert_eq!(stopped["status"], "stopped");
        fs::remove_dir_all(root).unwrap();
    }
}
