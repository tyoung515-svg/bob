use super::*;
#[cfg(unix)]
use std::os::unix::fs::{symlink, MetadataExt, PermissionsExt};

fn files() -> PathBuf { Path::new(env!("CARGO_MANIFEST_DIR")).join("target/test-files") }
/// No test ever touches the Recycle Bin of the person at this PC. Windows has only that one, so there `empty_bin` cleans up.
#[cfg(unix)]
pub(crate) fn trash_home() -> PathBuf {
    let home = files().join("trash-home");
    fs::create_dir_all(&home).unwrap();
    fs::canonicalize(home).unwrap()
}
struct Place { base: PathBuf, home: PathBuf, tree: PathBuf }
impl Place {
    fn at(root: PathBuf) -> Self {
        let base = root.join(uuid::Uuid::new_v4().to_string());
        fs::create_dir_all(base.join("home/tree")).unwrap();
        fs::create_dir_all(base.join("home/Documents")).unwrap();
        let home = fs::canonicalize(base.join("home")).unwrap();
        Place { base, tree: home.join("tree"), home }
    }
    fn new() -> Self { Place::at(files()) }
    fn write(&self, name: &str, text: &str) -> PathBuf {
        let path = self.tree.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, text).unwrap();
        path
    }
    fn read(&self, name: &str) -> String { fs::read_to_string(self.tree.join(name)).unwrap_or_else(|_| "nothing".into()) }
    fn moves(&self) -> PathBuf { self.base.join("receipts").join(format!("{}.moves", "a".repeat(32))) }
    fn stopped(&self, args: Value, cancel: &AtomicBool) -> Value {
        let r: Request = serde_json::from_value(json!({"id": "a".repeat(32), "task_id": "b".repeat(32), "operation": "pc.files", "args": args, "args_sha256": "", "expires_at": 0.0, "lane": "", "owner": "", "agent": "",
            "principal": "", "conversation_id": "", "credential_epoch": 0})).unwrap();
        let mut full = args.clone();
        for (key, value) in [("start", plain(&self.tree)), ("home", plain(&self.home))] { full[key] = json!(value); }
        full["checksum"] = json!(look(&args, &self.tree, &self.home).map(|p| p.checksum).unwrap_or_default());
        step(&r, &full, &self.base.join("receipts"), cancel)
    }
    fn go(&self, args: Value) -> Value { self.stopped(args, &AtomicBool::new(false)) }
    fn names(&self, folder: &str) -> Vec<String> {
        let mut all: Vec<String> = fs::read_dir(self.tree.join(folder)).into_iter().flatten().flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect();
        all.sort();
        all
    }
}
impl Drop for Place {
    fn drop(&mut self) {
        empty_bin(self.base.file_name().unwrap().to_str().unwrap());
        let _ = fs::remove_dir_all(&self.base);
    }
}
/// Take the made-up files of one test out of the bin of the tests. Gives back how many there were.
#[cfg(unix)]
pub(crate) fn empty_bin(mark: &str) -> usize {
    let bin = trash_home().join("Trash");
    fs::read_dir(bin.join("info")).into_iter().flatten().flatten().filter(|e| fs::read_to_string(e.path()).is_ok_and(|text| text.contains(mark))).map(|entry| {
        let file = bin.join("files").join(entry.path().file_stem().unwrap());
        let _ = if file.is_dir() { fs::remove_dir_all(&file) } else { fs::remove_file(&file) };
        let _ = fs::remove_file(entry.path());
    }).count()
}
/// The same on Windows. Beside each thing "$Rname" in the bin lies a note "$Iname" with its old place; only new notes are read.
#[cfg(windows)]
pub(crate) fn empty_bin(mark: &str) -> usize {
    static BIN: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();
    let bin = BIN.get_or_init(|| {
        let told = std::process::Command::new("whoami").args(["/user", "/fo", "csv", "/nh"]).output().unwrap();
        let person = String::from_utf8_lossy(&told.stdout).trim().trim_matches('"').rsplit('"').next().unwrap().to_string();
        PathBuf::from(format!(r"{}\$Recycle.Bin\{person}", &plain(&files())[..2]))
    });
    let new = |e: &fs::DirEntry| e.metadata().and_then(|m| m.modified()).is_ok_and(|at| at.elapsed().is_ok_and(|t| t < Duration::from_secs(3600)));
    fs::read_dir(bin).into_iter().flatten().flatten().filter(|e| e.file_name().to_string_lossy().starts_with("$I") && new(e)).filter(|note| {
        let text: Vec<u16> = fs::read(note.path()).unwrap_or_default().chunks_exact(2).map(|b| u16::from_le_bytes([b[0], b[1]])).collect();
        if !String::from_utf16_lossy(&text).contains(mark) { return false; }
        let thing = bin.join(note.file_name().to_string_lossy().replacen("$I", "$R", 1));
        let _ = if thing.is_dir() { fs::remove_dir_all(&thing) } else { fs::remove_file(&thing) };
        fs::remove_file(note.path()).is_ok() && !thing.exists()
    }).count()
}
fn whys(answer: &Value) -> Vec<&str> { answer["skipped"].as_array().unwrap().iter().map(|s| s["why"].as_str().unwrap()).collect() }

#[test]
fn a_taken_name_gets_a_number_and_nothing_is_overwritten() {
    let p = Place::new();
    for (file, text) in [("a/x.txt", "a"), ("b/x.txt", "b"), ("c/x.txt", "c"), ("to/x.txt", "mine"), ("to/x (3).txt", "three"), ("a/dir.v1/f", "1"), ("to/dir.v1/f", "old"), ("a/.rc", "r"), ("to/.rc", "R")] { p.write(file, text); }
    let done = p.go(json!({"action": "move", "paths": ["a/x.txt", "b/x.txt", "c/x.txt", "a/dir.v1", "a/.rc"], "to": "to"}));
    assert_eq!((done["status"].as_str(), done["done"].as_u64(), done["bytes"].as_u64(), done["skipped_total"].as_u64(), done["undo"].as_str()), (Some("done"), Some(5), Some(5), Some(0), Some("possible")), "{done}");
    assert_eq!(p.names("to"), [".rc", ".rc (2)", "dir.v1", "dir.v1 (2)", "x (2).txt", "x (3).txt", "x (4).txt", "x (5).txt", "x.txt"]);
    for (file, text) in [("to/x.txt", "mine"), ("to/x (2).txt", "a"), ("to/x (3).txt", "three"), ("to/x (4).txt", "b"), ("to/x (5).txt", "c"), ("to/dir.v1/f", "old"), ("to/dir.v1 (2)/f", "1"), ("to/.rc", "R")] { assert_eq!(p.read(file), text, "{file}"); }
    assert_eq!(done["renamed"].as_array().unwrap().len(), 5);
    // Undo: the owner made a new a/x.txt meanwhile, and it stays.
    p.write("a/x.txt", "new");
    assert_eq!(put_back(&p.moves()).unwrap(), (5, vec![]));
    for (file, text) in [("a/x.txt", "new"), ("a/x (2).txt", "a"), ("b/x.txt", "b"), ("c/x.txt", "c"), ("a/dir.v1/f", "1"), ("a/.rc", "r"), ("to/x.txt", "mine"), ("to/x (3).txt", "three")] { assert_eq!(p.read(file), text, "{file}"); }
    assert_eq!(p.names("to"), [".rc", "dir.v1", "x (3).txt", "x.txt"]);
    assert!(put_back(&p.moves()).is_err());
}
#[test]
fn numbers_keep_the_ending_and_the_length() {
    assert_eq!([numbered("a.txt", 1, false), numbered("a.txt", 2, false), numbered("a.b", 2, true), numbered("a", 12, false), numbered("a.tar.gz", 2, false)], ["a.txt", "a (2).txt", "a.b (2)", "a (12)", "a.tar (2).gz"]);
    let long = numbered(&format!("{}.jpeg", "ä".repeat(125)), 2, false);
    assert!(if cfg!(windows) { long.encode_utf16().count() } else { long.len() } <= 255 && long.ends_with("ä (2).jpeg"), "{long}");
    assert_eq!((number(1), number(999), number(1240), number(1234567)), ("1".into(), "999".into(), "1,240".into(), "1,234,567".into()));
    assert_eq!((bytes(1), bytes(999), bytes(1024), bytes(3 << 20), bytes(3_328_599_654), bytes(5 << 40)), ("1 byte".into(), "999 bytes".into(), "1.0 KB".into(), "3.0 MB".into(), "3.1 GB".into(), "5.0 TB".into()));
}
#[test]
fn copy_rename_and_new_folders() {
    let p = Place::new();
    p.write("a.txt", "one");
    p.write("dir/deep/f.txt", "f");
    let copied = p.go(json!({"action": "copy", "paths": ["a.txt", "dir"], "to": "new/more"}));
    assert_eq!((copied["done"].as_u64(), &copied["undo"]), (Some(2), &Value::Null), "{copied}");
    assert_eq!([p.read("a.txt"), p.read("new/more/a.txt"), p.read("dir/deep/f.txt"), p.read("new/more/dir/deep/f.txt")], ["one", "one", "f", "f"]);
    assert_eq!(p.go(json!({"action": "copy", "paths": ["a.txt"], "to": "."}))["done"], 1);
    assert_eq!(p.read("a (2).txt"), "one");
    // A copy that is a rename too, a rename in place, and one with other letters only.
    assert_eq!(p.go(json!({"action": "copy", "paths": ["a.txt"], "name": "b.txt"}))["done"], 1);
    assert_eq!(p.go(json!({"action": "move", "paths": ["b.txt"], "name": "B.txt"}))["done"], 1);
    assert_eq!(p.names("."), ["B.txt", "a (2).txt", "a.txt", "dir", "new"]);
    let taken = p.go(json!({"action": "move", "paths": ["B.txt"], "name": "a.txt"}));
    assert!(taken["renamed"][0]["to"].as_str().unwrap().ends_with("a (3).txt"), "{taken}");
    for bad in ["", " ", ".", "..", "x/y", "a\nb", &"x".repeat(256)] { assert_eq!(p.go(json!({"action": "move", "paths": ["a.txt"], "name": bad}))["status"], "failed", "{bad}"); }
    assert_eq!(p.read("a.txt"), "one");
    // An undone move takes its new folders away again, unless something else is in them.
    p.go(json!({"action": "move", "paths": ["a.txt"], "to": "x/y"}));
    put_back(&p.moves()).unwrap();
    assert!(!p.tree.join("x").exists() && p.read("a.txt") == "one");
    p.go(json!({"action": "move", "paths": ["a.txt"], "to": "x/y"}));
    p.write("x/y/mine", "m");
    put_back(&p.moves()).unwrap();
    assert_eq!([p.read("x/y/mine"), p.read("a.txt")], ["m", "one"]);
}
#[test]
fn what_makes_no_sense_changes_nothing() {
    let p = Place::new();
    p.write("dir/f", "f");
    p.write("a.txt", "a");
    for args in [json!({"action": "burn", "paths": ["a.txt"]}), json!({"action": "move", "paths": ["a.txt"]}), json!({"action": "move", "paths": [], "to": "x"}), json!({"action": "move", "to": "x"}),
        json!({"action": "delete", "paths": ["a.txt"], "to": "x"}), json!({"action": "move", "paths": ["a.txt"], "list": "a.txt", "to": "x"}), json!({"action": "move", "paths": ["a.txt", "dir"], "name": "x"}),
        json!({"action": "move", "paths": ["dir"], "to": "a.txt"}), json!({"action": "move", "paths": ["dir"], "to": "dir/inner"}), json!({"action": "copy", "paths": ["dir"], "to": "dir"}),
        json!({"action": "move", "paths": ["nothing.txt"], "to": "x"}), json!({"action": "move", "paths": ["a.txt"], "to": "."}), json!({"action": "delete", "paths": ["a\nb"]}), json!({"action": "delete", "paths": [""]})] {
        let answer = p.go(args.clone());
        assert_eq!((answer["status"].as_str(), answer["done"].as_u64()), (Some("failed"), Some(0)), "{args} {answer}");
        assert!(answer["reason"].as_str().is_some_and(|r| r.len() > 10), "{answer}");
        assert_eq!(p.names("."), ["a.txt", "dir"], "{args}");
        assert!(!p.moves().exists());
    }
    // One of several is not there: the rest is done and it is said.
    let some = p.go(json!({"action": "move", "paths": ["a.txt", "gone.txt", "dir/f", "dir"], "to": "x"}));
    assert_eq!((some["done"].as_u64(), whys(&some)), (Some(2), vec![GONE, "It lies in a folder of this list and goes with it."]), "{some}");
    assert_eq!(p.read("x/dir/f"), "f");
}
#[test]
fn main_folders_are_never_moved_or_deleted() {
    let p = Place::new();
    let above = plain(p.home.parent().unwrap());
    let mut places = vec!["~".to_string(), "~/".into(), "~/Documents".into(), "~/Documents/".into(), ".".into(), "..".into(), "../tree".into(), "~/Documents/../../home".into(), above, if cfg!(windows) { "C:\\".into() } else { "/".into() }];
    if !cfg!(windows) { places.extend(["/usr", "/usr/bin/env", "/etc/hosts", "/home", "/tmp", "/proc/self", "//usr"].map(String::from)); }
    #[cfg(unix)]
    {
        fs::create_dir_all(p.home.join(".config")).unwrap();
        fs::write(p.home.join(".config/user-dirs.dirs"), "# x\nXDG_PICTURES_DIR=\"$HOME/Fotos\"\nXDG_DOCUMENTS_DIR=\"$HOME/Family/All/Papers\"\n").unwrap();
        for folder in ["Fotos", "Family/All/Papers"] { fs::create_dir_all(p.home.join(folder)).unwrap(); }
        places.extend(["~/Fotos", "~/Family/All/Papers", "~/Family/All", "~/Family"].map(String::from));
    }
    p.write("a.txt", "a");
    for place in places {
        for args in [json!({"action": "delete", "paths": ["a.txt", place]}), json!({"action": "move", "paths": ["a.txt", place], "to": "x"})] {
            let answer = p.go(args);
            assert_eq!((answer["code"].as_str(), answer["reason"].as_str(), answer["done"].as_u64()), (Some("files_kept_place"), Some(KEPT), Some(0)), "{place} {answer}");
        }
        assert!(p.tree.join("a.txt").exists());
    }
    assert_eq!(p.go(json!({"action": "copy", "paths": ["~/Documents"], "to": "x"}))["done"], 1, "a copy of them is fine");
    #[cfg(unix)]
    {
        fs::create_dir_all(p.home.join("Family/Other")).unwrap();
        assert_eq!(p.go(json!({"action": "move", "paths": ["~/Family/Other"], "to": "x"}))["done"], 1, "what lies beside them may go");
    }
}
#[test]
fn a_list_is_read_as_people_and_programs_write_it() {
    let p = Place::new();
    for name in ["é ü.txt", "ถ่าย.jpg", " space.txt", "-rf", "a'b\"c$(x)`y`;&|.txt", "100%.txt", "#1?.txt"] { if !cfg!(windows) || usable_name(name) { p.write(name, name); } }
    let all = p.names(".");
    let full = |end: &str| all.iter().map(|n| plain(&p.tree.join(n)) + end).collect::<String>();
    let place = p.base.join("list.txt");
    for bytes in [full("\n").into_bytes(), full("\r\n\r\n").into_bytes(), [b"\xef\xbb\xbf", full("\n").as_bytes()].concat(),
        [0xff, 0xfe].into_iter().chain(full("\r\n").encode_utf16().flat_map(u16::to_le_bytes)).collect()] {
        fs::write(&place, bytes).unwrap();
        let moved = p.go(json!({"action": "move", "list": plain(&place), "to": "x"}));
        assert_eq!((moved["done"].as_u64(), moved["skipped_total"].as_u64()), (Some(all.len() as u64), Some(0)), "{moved}");
        assert_eq!(p.names("x"), all);
        put_back(&p.moves()).unwrap();
        assert_eq!(p.names("."), all);
    }
    let binned = p.go(json!({"action": "delete", "list": plain(&place)}));
    assert_eq!((binned["done"].as_u64(), p.names(".").len()), (Some(all.len() as u64), 0), "{binned}");
    for bytes in [vec![], b"\n\n".to_vec(), b"caf\xe9.txt\n".to_vec(), b"a\0b".to_vec(), "x\n".repeat(LIST_LINES + 1).into_bytes()] {
        fs::write(&place, &bytes).unwrap();
        let answer = p.go(json!({"action": "delete", "list": plain(&place)}));
        assert_eq!((answer["status"].as_str(), answer["code"].as_str()), (Some("failed"), (bytes.len() > 2).then_some("files_list_unreadable")), "{answer}");
    }
    for list in ["nowhere.txt", "."] { assert_eq!(p.go(json!({"action": "delete", "list": list}))["code"], "files_list_unreadable"); }
}
#[test]
fn a_changed_list_does_nothing() {
    let p = Place::new();
    for name in ["a.txt", "b.txt"] { p.write(name, name); }
    let list = p.write("list.txt", "a.txt\n");
    let (args, home) = (json!({"action": "delete", "list": plain(&list)}), p.home.clone());
    let sum = |p: &Place| look(&args, &p.tree, &home).unwrap().checksum;
    let before = sum(&p);
    assert_eq!(before, sum(&p));
    fs::write(&list, "a.txt\nb.txt\n").unwrap();
    assert_ne!(before, sum(&p));
    let r: Request = serde_json::from_value(json!({"id": "a".repeat(32), "task_id": "", "operation": "pc.files", "args": {}, "args_sha256": "", "expires_at": 0.0, "lane": "", "owner": "", "agent": "", "principal": "", "conversation_id": "", "credential_epoch": 0})).unwrap();
    let full = json!({"action": "delete", "list": plain(&list), "start": plain(&p.tree), "home": plain(&home), "checksum": before});
    let answer = step(&r, &full, &p.base, &AtomicBool::new(false));
    assert!(answer["status"] == "failed" && answer["reason"].as_str().unwrap().contains("changed"), "{answer}");
    assert_eq!(p.names("."), ["a.txt", "b.txt", "list.txt"]);
    // The same name, but a folder now.
    fs::write(&list, "a.txt\n").unwrap();
    fs::remove_file(p.tree.join("a.txt")).unwrap();
    p.write("a.txt/inner", "x");
    assert_ne!(before, sum(&p));
}
#[cfg(unix)]
#[test]
fn links_are_left_alone_and_never_followed_away() {
    let p = Place::new();
    let secret = p.home.join("other");
    fs::create_dir_all(&secret).unwrap();
    fs::write(secret.join("s.txt"), "s").unwrap();
    symlink(&secret, p.tree.join("link")).unwrap();
    symlink(secret.join("s.txt"), p.tree.join("file-link")).unwrap();
    symlink("/nowhere", p.tree.join("dangling")).unwrap();
    for action in ["move", "copy", "delete"] {
        let mut args = json!({"action": action, "paths": ["link", "link/", "file-link", "dangling"]});
        if action != "delete" { args["to"] = json!("x"); }
        let answer = p.go(args);
        assert_eq!((answer["done"].as_u64(), whys(&answer)), (Some(0), vec![LINK; 4]), "{answer}");
    }
    assert_eq!(p.names("."), ["dangling", "file-link", "link"]);
    // Through a link the real place counts: the question names it, and a link is not swapped in between.
    let plan = look(&json!({"action": "delete", "paths": ["link/s.txt"]}), &p.tree, &p.home).unwrap();
    assert_eq!(plan.items[0].path, secret.join("s.txt"));
    // A folder with links in it moves and is deleted as it is; what they point to stays.
    p.write("dir/f", "f");
    symlink(&secret, p.tree.join("dir/away")).unwrap();
    assert_eq!(p.go(json!({"action": "move", "paths": ["dir"], "to": "x"}))["done"], 1);
    assert_eq!(p.go(json!({"action": "copy", "paths": ["x/dir"], "name": "twin"}))["done"], 1);
    assert_eq!(fs::read_link(p.tree.join("x/twin/away")).unwrap(), secret);
    assert_eq!(p.go(json!({"action": "delete", "paths": ["x/dir", "x/twin"]}))["done"], 2);
    assert_eq!(fs::read_to_string(secret.join("s.txt")).unwrap(), "s");
    // Undo does not follow a folder that became a link meanwhile.
    p.write("from/f", "f");
    p.go(json!({"action": "move", "paths": ["from/f"], "to": "to"}));
    fs::remove_dir(p.tree.join("from")).unwrap();
    symlink(&secret, p.tree.join("from")).unwrap();
    let (back, left) = put_back(&p.moves()).unwrap();
    assert!(back == 0 && left[0].1.contains("changed") && p.read("to/f") == "f" && !secret.join("f").exists());
    fs::remove_file(p.tree.join("from")).unwrap();
    assert_eq!(put_back(&p.moves()).unwrap().0, 1, "later it can be tried again");
}
#[cfg(unix)]
#[test]
fn special_files_and_rights() {
    let p = Place::new();
    let pipe = std::ffi::CString::new(p.tree.join("pipe").to_str().unwrap()).unwrap();
    assert_eq!(unsafe { libc::mkfifo(pipe.as_ptr(), 0o600) }, 0);
    assert_eq!(whys(&p.go(json!({"action": "delete", "paths": ["pipe"]}))), ["This is no ordinary file."]);
    assert_eq!(p.go(json!({"action": "delete", "list": "pipe"}))["code"], "files_list_unreadable", "a pipe is not waited for");
    p.write("closed/a", "a");
    p.write("open/b", "b");
    fs::set_permissions(p.tree.join("closed"), fs::Permissions::from_mode(0o555)).unwrap();
    for (action, to) in [("move", json!("x")), ("delete", Value::Null)] {
        p.write("open/b", "b");
        let answer = p.go(json!({"action": action, "paths": ["closed/a", "open/b"], "to": to}));
        assert_eq!((answer["done"].as_u64(), whys(&answer)), (Some(1), vec!["This account may not change it."]), "{answer}");
    }
    fs::set_permissions(p.tree.join("closed"), fs::Permissions::from_mode(0o755)).unwrap();
    assert_eq!(p.read("closed/a"), "a");
}
#[test]
fn stop_keeps_what_is_done_and_says_what_is_not() {
    let p = Place::new();
    for n in 0..3 { p.write(&format!("{n}"), "x"); }
    for args in [json!({"action": "move", "paths": ["0", "1", "2"], "to": "x"}), json!({"action": "delete", "paths": ["0", "1", "2"]})] {
        let answer = p.stopped(args, &AtomicBool::new(true));
        assert_eq!((answer["status"].as_str(), answer["done"].as_u64(), answer["skipped_total"].as_u64()), (Some("stopped"), Some(0), Some(3)), "{answer}");
        assert_eq!(p.names("."), ["0", "1", "2"]);
    }
}
/// Another drive, if this PC has one that a test may use.
#[cfg(unix)]
fn far(p: &Place) -> Option<Place> {
    let far = Place::at(std::env::temp_dir());
    (fs::metadata(&far.tree).unwrap().dev() != fs::metadata(&p.tree).unwrap().dev()).then_some(far)
}
#[cfg(unix)]
#[test]
fn to_another_drive_and_back() {
    let p = Place::new();
    let Some(far) = far(&p) else { return };
    let to = plain(&far.tree.join("in"));
    p.write("a.txt", "a");
    p.write("dir/b.txt", &"b".repeat(3 << 20));
    p.write("dir/sub/run", "r");
    fs::create_dir_all(p.tree.join("dir/empty")).unwrap();
    symlink("b.txt", p.tree.join("dir/link")).unwrap();
    fs::set_permissions(p.tree.join("dir/sub/run"), fs::Permissions::from_mode(0o750)).unwrap();
    let old = SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000_000);
    File::open(p.tree.join("a.txt")).unwrap().set_modified(old).unwrap();
    far.write("in/a.txt", "mine");
    let done = p.go(json!({"action": "move", "paths": ["a.txt", "dir"], "to": to}));
    assert_eq!((done["done"].as_u64(), done["skipped_total"].as_u64()), (Some(2), Some(0)), "{done}");
    assert_eq!((p.names("."), far.names("in")), (vec![], vec!["a (2).txt".to_string(), "a.txt".into(), "dir".into()]));
    assert_eq!([far.read("in/a.txt"), far.read("in/a (2).txt")], ["mine", "a"]);
    assert_eq!(fs::metadata(far.tree.join("in/a (2).txt")).unwrap().modified().unwrap(), old, "the date stays");
    assert_eq!(fs::metadata(far.tree.join("in/dir/sub/run")).unwrap().permissions().mode() & 0o777, 0o750);
    assert!(far.tree.join("in/dir/empty").is_dir() && fs::read_link(far.tree.join("in/dir/link")).unwrap() == Path::new("b.txt"));
    assert_eq!(put_back(&p.moves()).unwrap(), (2, vec![]));
    assert_eq!((p.names("."), p.names("dir"), far.names("in")), (vec!["a.txt".to_string(), "dir".into()], vec!["b.txt".to_string(), "empty".into(), "link".into(), "sub".into()], vec!["a.txt".to_string()]));
    assert_eq!((p.read("a.txt"), p.read("dir/b.txt").len()), ("a".into(), 3 << 20));
}
#[cfg(unix)]
#[test]
fn on_another_drive_the_original_stays_until_the_copy_is_right() {
    let p = Place::new();
    let Some(far) = far(&p) else { return };
    // An original that cannot be removed: no second copy is left behind.
    p.write("closed/a", "a");
    fs::set_permissions(p.tree.join("closed"), fs::Permissions::from_mode(0o555)).unwrap();
    let answer = p.go(json!({"action": "move", "paths": ["closed/a"], "to": plain(&far.tree.join("in"))}));
    fs::set_permissions(p.tree.join("closed"), fs::Permissions::from_mode(0o755)).unwrap();
    assert_eq!((answer["status"].as_str(), p.read("closed/a").as_str(), far.names("in").len()), (Some("failed"), "a", 0), "{answer}");
    // Something in a folder that cannot be copied: the whole folder stays, half a copy goes.
    p.write("dir/a", "a");
    let pipe = std::ffi::CString::new(p.tree.join("dir/pipe").to_str().unwrap()).unwrap();
    unsafe { libc::mkfifo(pipe.as_ptr(), 0o600); }
    let answer = p.go(json!({"action": "move", "paths": ["dir"], "to": plain(&far.tree.join("in"))}));
    assert_eq!((answer["status"].as_str(), p.read("dir/a").as_str(), far.names("in").len()), (Some("failed"), "a", 0), "{answer}");
    // What came into the folder, or changed in it, during the copy is not removed.
    fs::remove_file(p.tree.join("dir/pipe")).unwrap();
    p.write("dir/b", "b");
    let never = AtomicBool::new(false);
    let run = Run::new(&never, vec![]);
    let copied = copy_tree(&p.tree.join("dir"), &far.tree.join("copy"), true, &run).unwrap();
    p.write("dir/new", "new");
    p.write("dir/b", "changed");
    assert!(remove_originals(&copied).is_err());
    assert_eq!((p.names("dir"), p.read("dir/new"), p.read("dir/b")), (vec!["b".to_string(), "new".into()], "new".into(), "changed".into()));
    // Stop in the middle of a copy leaves no half file.
    never.store(true, Ordering::SeqCst);
    let mut run = Run::new(&never, vec![]);
    assert_eq!(run.shift(&p.tree.join("dir/b"), &far.tree, "b", false).unwrap_err(), STOPPED);
    assert_eq!((p.read("dir/b"), far.names(".")), ("changed".into(), vec!["copy".to_string()]));
}
#[cfg(unix)]
#[test]
fn a_drive_without_the_safe_rename_is_safe_too() {
    let p = Place::new();
    for name in ["a", "b", "dir/x", "full/y"] { p.write(name, name); }
    let at = |name: &str| p.tree.join(name);
    assert_eq!(reserved(&at("a"), &at("b"), false).unwrap_err().kind(), io::ErrorKind::AlreadyExists);
    assert!(reserved(&at("dir"), &at("full"), true).is_err() && reserved(&at("dir"), &at("b"), true).is_err());
    assert_eq!([p.read("b"), p.read("full/y"), p.read("dir/x")], ["b", "full/y", "dir/x"]);
    reserved(&at("a"), &at("c"), false).unwrap();
    reserved(&at("dir"), &at("d"), true).unwrap();
    assert_eq!([p.read("c"), p.read("d/x")], ["a", "dir/x"]);
    assert!(reserved(&at("gone"), &at("e"), false).is_err() && !at("e").exists(), "no empty file is left");
    // Two names of one file differ only in letters: neither may go.
    fs::hard_link(at("c"), at("C")).unwrap();
    assert!(!only_case(&at("c"), &at("C")));
    assert_eq!(rename_new(&at("c"), &at("C"), false).unwrap_err().kind(), io::ErrorKind::AlreadyExists);
}
#[cfg(unix)]
#[test]
fn a_place_without_a_recycle_bin_keeps_its_files() {
    // The system says so for its own temporary places, and no file may be deleted for good instead.
    let p = Place::new();
    let Some(far) = far(&p) else { return };
    far.write("a.txt", "a");
    let answer = p.go(json!({"action": "delete", "paths": [plain(&far.tree.join("a.txt"))]}));
    assert_eq!((answer["status"].as_str(), answer["code"].as_str(), answer["reason"].as_str()), (Some("failed"), Some("files_no_bin"), Some(NO_BIN)), "{answer}");
    assert_eq!(far.read("a.txt"), "a");
}
#[test]
fn the_question_says_how_much_from_where_and_which() {
    let p = Place::new();
    for n in 0..1240 { p.write(&format!("many/f{n:04}.jpg"), "1234567890"); }
    p.write("dir/x", "x");
    let list = p.base.join("list.txt");
    fs::write(&list, p.names("many").iter().map(|n| format!("many/{n}\n")).collect::<String>() + "many/gone.jpg\n").unwrap();
    let ask = |args: Value| look(&args, &p.tree, &p.home).unwrap().question();
    let tree = plain(&p.tree);
    let many = Path::new(&tree).join("many");
    assert_eq!(ask(json!({"action": "delete", "list": plain(&list)})), format!("Put 1,240 files (12 KB) into the Recycle Bin? They can be restored.\nFrom: {}\nNames: f0000.jpg, f0001.jpg, f0002.jpg, f0003.jpg, f0004.jpg, f0005.jpg, f0006.jpg, f0007.jpg and 1,232 more\n1 of the list cannot be used and is left out.", many.display()));
    assert_eq!(ask(json!({"action": "move", "paths": ["dir"], "to": "x"})), format!("Move 1 folder with 1 file (1 byte) into {}?\nFrom: {tree}\nNames: dir/", Path::new(&tree).join("x").display()));
    assert!(ask(json!({"action": "copy", "paths": ["dir", "many/f0000.jpg"], "to": "x"})).starts_with("Copy 1 folder and 1 file, together 2 files (11 bytes) into "));
    assert!(ask(json!({"action": "move", "paths": ["dir/x"], "name": "y"})).starts_with("Rename \"x\" to \"y\"?\n"));
    assert!(ask(json!({"action": "move", "paths": ["dir/x"], "to": "many", "name": "y"})).starts_with("Move 1 file (1 byte) into ") );
}
#[cfg(unix)]
#[test]
fn folders_with_keys_are_noticed() {
    let p = Place::new();
    p.write("plain/a", "a");
    p.write("keys/deep/.ssh/id", "made up");
    fs::create_dir_all(p.home.join(".mozilla/firefox")).unwrap();
    fs::create_dir_all(p.home.join(".config/gh")).unwrap();
    let store = |path: &str| look(&json!({"action": "copy", "paths": [path], "to": "x"}), &p.tree, &p.home).unwrap().store;
    assert_eq!([store("plain"), store("keys"), store("~/.config"), store("~/.mozilla")], [false, true, true, true]);
}
/// Windows would delete these for good, so it never gets them.
#[cfg(windows)]
#[test]
fn what_the_recycle_bin_does_not_take_stays() {
    let p = Place::new();
    let deep = format!("deep/{}/{}", "x".repeat(120), "y".repeat(120));
    p.write(&format!("{deep}/f.txt"), "f");
    p.write("a.txt", "a");
    let answer = p.go(json!({"action": "delete", "paths": ["deep", "a.txt"]}));
    assert_eq!((answer["done"].as_u64(), whys(&answer), p.read(&format!("{deep}/f.txt"))), (Some(1), vec!["Its path, or one inside it, is too long for the Recycle Bin."], "f".into()), "{answer}");
}
/// The packet's own measure: thousands of files into a folder, back, and into the bin.
#[test]
fn three_thousand_files_move_come_back_and_go_to_the_bin() {
    let p = Place::new();
    for n in 0..3000 { p.write(&format!("d{}/file {n}.txt", n % 7), &n.to_string()); }
    let list = p.base.join("list.txt");
    fs::write(&list, (0..3000).map(|n| format!("{}\n", plain(&p.tree.join(format!("d{}", n % 7)).join(format!("file {n}.txt"))))).collect::<String>()).unwrap();
    let began = Instant::now();
    let moved = p.go(json!({"action": "move", "list": plain(&list), "to": "all"}));
    assert_eq!((moved["done"].as_u64(), moved["skipped_total"].as_u64(), p.names("all").len()), (Some(3000), Some(0), 3000), "{moved}");
    assert_eq!(put_back(&p.moves()).unwrap(), (3000, vec![]));
    assert!(!p.tree.join("all").exists());
    for n in [0, 1234, 2999] { assert_eq!(p.read(&format!("d{}/file {n}.txt", n % 7)), n.to_string()); }
    let binned = p.go(json!({"action": "delete", "list": plain(&list)}));
    assert_eq!((binned["done"].as_u64(), binned["skipped_total"].as_u64(), (0..7).map(|n| p.names(&format!("d{n}")).len()).sum::<usize>()), (Some(3000), Some(0), 0), "{binned}");
    assert_eq!(empty_bin(p.base.file_name().unwrap().to_str().unwrap()), 3000, "every one of them can be restored");
    println!("3,000 files moved, back and binned in {:?}", began.elapsed());
}
