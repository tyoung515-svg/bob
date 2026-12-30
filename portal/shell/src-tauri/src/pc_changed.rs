//! Which files a command changed: a look at its folder before, and one after. Bob keeps no copy of
//! these files, so this is for the person to know, not a way back. A big folder, a slow one, or a
//! change in another folder: nothing is said, instead of a guess.
use crate::{pc_execute::SKIP_DIRS, pc_link::plain, pc_policy};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    sync::mpsc,
    time::{Duration, Instant, SystemTime},
};

const FILES: usize = 20_000;
const TIME: Duration = Duration::from_millis(400);
/// How many names one step keeps; the rest is a number.
pub(crate) const NAMED: usize = 50;

type Seen = BTreeMap<PathBuf, (u64, Option<SystemTime>)>;
pub(crate) struct Look { folder: PathBuf, seen: Seen }

/// None: the folder is too big or too slow to tell.
pub(crate) fn look(folder: &Path) -> Option<Look> {
    let (send, answer) = mpsc::channel();
    let from = folder.to_path_buf();
    // In a thread of its own: a network folder that hangs must not hold the command.
    std::thread::spawn(move || send.send(walk(&from, Instant::now() + TIME)));
    answer.recv_timeout(TIME + Duration::from_millis(100)).ok().flatten().map(|seen| Look { folder: folder.into(), seen })
}
fn walk(folder: &Path, until: Instant) -> Option<Seen> {
    let (mut seen, mut stack) = (Seen::new(), vec![folder.to_path_buf()]);
    while let Some(dir) = stack.pop() {
        // A folder that may not be read tells nothing, before and after.
        for entry in fs::read_dir(&dir).into_iter().flatten().flatten() {
            if Instant::now() > until || seen.len() + stack.len() > FILES { return None; }
            let (path, name) = (entry.path(), entry.file_name().to_string_lossy().to_lowercase());
            let Ok(meta) = entry.metadata() else { continue };
            // Places with keys and passwords are not even named.
            let told = plain(&path).replace('\\', "/").to_lowercase();
            if pc_policy::secret_store(&told) || pc_policy::sign_in_file(&path) { continue; }
            if !meta.is_dir() { seen.insert(path, (meta.len(), meta.modified().ok())); }
            else if !SKIP_DIRS.contains(&name.as_str()) && !name.ends_with("cache") { stack.push(path); }
        }
    }
    Some(seen)
}
impl Look {
    /// Look again, and note in `result` what is different.
    pub(crate) fn note(self, result: &mut Value) {
        let Some(mut now) = look(&self.folder) else { return };
        let mut all: BTreeMap<PathBuf, &str> = BTreeMap::new();
        for (path, was) in self.seen {
            match now.seen.remove(&path) {
                Some(is) if is == was => {}
                Some(_) => { all.insert(path, "changed"); }
                None => { all.insert(path, "deleted"); }
            }
        }
        all.extend(now.seen.into_keys().map(|path| (path, "new")));
        if all.is_empty() { return; }
        result["changed_total"] = json!(all.len());
        result["changed"] = all.iter().take(NAMED).map(|(path, what)| json!({"path": plain(path), "what": what})).collect();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_look_before_and_after_tells_what_a_command_changed() {
        let base = Path::new(env!("CARGO_MANIFEST_DIR")).join("target/test-files").join(uuid::Uuid::new_v4().to_string());
        for folder in ["src", ".git", "node_modules/x", ".ssh", "gone"] { fs::create_dir_all(base.join(folder)).unwrap(); }
        for file in ["src/a.txt", "src/same.txt", "gone/b.txt", ".git/index", "node_modules/x/i.js", ".ssh/id"] { fs::write(base.join(file), "1").unwrap(); }
        let tell = |act: &dyn Fn()| { let before = look(&base).unwrap(); act(); let mut result = json!({}); before.note(&mut result); result };
        assert_eq!(tell(&|| { fs::read(base.join("src/a.txt")).unwrap(); }), json!({}), "reading changes nothing");
        let result = tell(&|| {
            for file in ["src/a.txt", "new name.txt", ".git/index", "node_modules/x/i.js", ".ssh/id", "server.key", "client_secret.json"] { fs::write(base.join(file), "22").unwrap(); }
            fs::remove_dir_all(base.join("gone")).unwrap();
        });
        let row = |name: &str, what: &str| json!({"path": plain(&name.split('/').fold(base.clone(), |p, n| p.join(n))), "what": what});
        assert_eq!(result, json!({"changed_total": 3, "changed": [row("gone/b.txt", "deleted"), row("new name.txt", "new"), row("src/a.txt", "changed")]}));
        let many = tell(&|| for n in 0..NAMED + 30 { fs::write(base.join(format!("{n:03}")), "").unwrap(); });
        assert_eq!((many["changed_total"].as_u64(), many["changed"].as_array().unwrap().len()), (Some(80), NAMED));
        assert!(walk(&base, Instant::now() - Duration::from_secs(1)).is_none(), "no time: nothing is said");
        fs::remove_dir_all(&base).unwrap();
    }
}
