use super::*;
use crate::pc::{Decision, DecisionRecord};

struct Place { base: PathBuf, home: PathBuf, tree: PathBuf }
impl Place {
    /// A made-up home with a bob-tree, away from /tmp: scratch space never counts as outside.
    fn new() -> Self {
        let base = Path::new(env!("CARGO_MANIFEST_DIR")).join("target/test-files").join(uuid::Uuid::new_v4().to_string());
        let home = base.join("home");
        for folder in ["bob-tree/project/src", "bob-tree-2", "other/deep", ".ssh"] { fs::create_dir_all(home.join(folder)).unwrap(); }
        for (file, text) in [("bob-tree/AGENTS.md", "Be brief."), ("bob-tree/a.txt", "one\n"), ("bob-tree/project/CLAUDE.md", "Project rules."),
            ("other/b.txt", "two\n"), ("bob-tree-2/c.txt", "three\n"), (".ssh/id_test", "made up")] { fs::write(home.join(file), text).unwrap(); }
        let home = fs::canonicalize(&home).unwrap();
        Place { base, tree: home.join("bob-tree"), home }
    }
    fn link(&self, mode: LinkMode) -> Live {
        let saved = Saved { on: true, pc: "1".repeat(32), connection: json!({"user":"u","host":"h","broker":"b"}), lane: "sam".into(), owner: "sam".into(),
            start_folder: self.tree.clone(), folders: vec![], mode: if mode == LinkMode::Yolo { LinkMode::Ask } else { mode }, paused_by: None,
            holds: BTreeMap::new(), released: 0.0, ends: BTreeSet::new(), off_untold: false, clock_ms: 0 };
        Live { yolo: (mode == LinkMode::Yolo).then_some(Yolo { from: None, decision: None }), home: self.home.clone(), ..live(saved) }
    }
    fn receipts(&self) -> PathBuf { self.base.join("data/pc-receipts") }
}
impl Drop for Place { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.base); } }

const CHAT: &str = "00000000-0000-0000-0000-0000000000c1";
fn request(op: &str, args: Value) -> Request {
    let id = uuid::Uuid::new_v4().simple().to_string();
    Request { args_sha256: crate::pc_sign::digest(&serde_json::to_vec(&json!([op, args])).unwrap()), id, task_id: "7".repeat(32), operation: op.into(), args,
        expires_at: crate::pc::now() as f64 + 500.0, lane: "sam".into(), owner: "sam".into(), agent: "assistant".into(), principal: "sam".into(),
        conversation_id: CHAT.into(), credential_epoch: 1 }
}
fn command(text: &str) -> Request {
    let argv = if WINDOWS { json!(["-Command", text]) } else { json!(["-lc", text]) };
    request("pc.run", json!({"shell": if WINDOWS {"powershell"} else {"bash"}, "argv": argv, "cwd": ".", "timeout_s": 20}))
}
fn asks(link: &Live, r: &Request) -> &'static str { link.judge(r).ask.map_or("no", |a| a.reason) }

#[test]
fn folder_limits_hold_for_relative_climbing_linked_and_similar_names() {
    let p = Place::new();
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(p.home.join("other"), p.tree.join("link")).unwrap();
        std::os::unix::fs::symlink(p.tree.join("project"), p.tree.join("inner")).unwrap();
        std::os::unix::fs::symlink("/nowhere/at/all", p.tree.join("dangling")).unwrap();
    }
    let h = plain(&p.home);
    let auto = p.link(LinkMode::Auto);
    let read = |path: &str| asks(&auto, &request("pc.read", json!({"path": path})));
    for path in ["a.txt", "./a.txt", "project/../a.txt", "project/src/", ".", "new/file.txt", &format!("{h}/bob-tree/a.txt"), &format!("{h}/bob-tree/"), "~/bob-tree/a.txt"] {
        assert_eq!(read(path), "no", "{path}");
    }
    let mut out = vec!["..".to_string(), "../other/b.txt".into(), "project/../../other/b.txt".into(), "~/other/b.txt".into(), format!("{h}/other/b.txt"),
        format!("{h}/bob-tree-2/c.txt"), format!("{h}/bob-tree2"), "../bob-tree-2".into(), h.clone(), "~".into()];
    if !WINDOWS { out.extend(["/etc/hosts".into(), "link/b.txt".into(), "link".into(), format!("{h}/Bob-Tree/a.txt"), "/".into()]); }
    for path in &out { assert_eq!(read(path), "outside", "{path}"); }
    #[cfg(unix)]
    {
        assert_eq!(read("inner/CLAUDE.md"), "no");
        // The verdict carries the real place, and only that is opened.
        assert_eq!(auto.judge(&request("pc.read", json!({"path":"inner/CLAUDE.md"}))).args["path"], json!(plain(&p.tree.join("project/CLAUDE.md"))));
        assert!(auto.judge(&request("pc.read", json!({"path":"dangling"}))).error.is_some());
        assert_eq!(asks(&auto, &request("pc.write", json!({"path":"link/new.txt","content":"x","preimage_sha256":null}))), "outside");
    }
    let ask = auto.judge(&request("pc.read", json!({"path": "../other/deep/x.txt"}))).ask.unwrap();
    assert_eq!((ask.path, ask.folder), (Some(p.home.join("other/deep/x.txt")), Some(p.home.join("other/deep"))));
    // The whole home folder is never offered as "always".
    assert_eq!(auto.judge(&request("pc.read", json!({"path": "../x.txt"}))).ask.unwrap().folder, None);
}

#[test]
fn modes_decide_what_is_asked() {
    let p = Place::new();
    let (ask, auto, yolo) = (p.link(LinkMode::Ask), p.link(LinkMode::Auto), p.link(LinkMode::Yolo));
    let write = request("pc.write", json!({"path":"n.txt","content":"x","preimage_sha256":null}));
    let edit = request("pc.edit", json!({"path":"a.txt","old":"one","new":"1"}));
    for (r, expected) in [
        (request("pc.read", json!({"path":"a.txt"})), ["no", "no", "no"]),
        (request("pc.list", json!({"path":"."})), ["no", "no", "no"]),
        (request("pc.search", json!({"path":".","pattern":"one"})), ["no", "no", "no"]),
        (request("pc.info", json!({})), ["no", "no", "no"]),
        (write, ["change", "no", "no"]),
        (edit, ["change", "no", "no"]),
        (command("echo hello"), ["change", "no", "no"]),
        (request("pc.open", json!({"path":"https://example.test/"})), ["change", "no", "no"]),
        (request("pc.read", json!({"path":"../other/b.txt"})), ["outside", "outside", "no"]),
        (command("cat ../other/b.txt"), ["outside", "outside", "no"]),
        (request("pc.read", json!({"path":"~/.ssh/id_test"})), ["protected", "protected", "protected"]),
        (command("cat ~/.ssh/id_test"), ["protected", "protected", "protected"]),
        (command(if WINDOWS { "Format-Volume -DriveLetter D" } else { "mkfs.ext4 /dev/sdb1" }), ["system", "system", "system"]),
        (command(if WINDOWS { "Stop-Computer" } else { "systemctl poweroff" }), ["system", "system", "system"]),
    ] {
        assert_eq!([asks(&ask, &r), asks(&auto, &r), asks(&yolo, &r)], expected, "{} {}", r.operation, r.args);
    }
    if !WINDOWS {
        assert_eq!([asks(&auto, &command("sudo ls")), asks(&yolo, &command("sudo ls"))], ["outside", "no"]);
        assert_eq!([asks(&auto, &command("rm -rf .git")), asks(&auto, &command("rm -rf build")), asks(&yolo, &command("rm -rf .git"))], ["change", "no", "no"]);
    }
    // Another agent than the owner's own is asked every time, in Yolo too.
    let mut stranger = request("pc.read", json!({"path":"a.txt"}));
    stranger.principal = "someone".into();
    assert_eq!(asks(&yolo, &stranger), "protected");
}

/// Who is asked before the window, programs and files: every row of the table in the contract.
#[test]
fn the_asking_table_for_window_programs_and_files() {
    let p = Place::new();
    for n in 0..21 { fs::write(p.tree.join(format!("project/f{n}.txt")), "x").unwrap(); }
    for name in ["page.html", "tool.SH", "setup.exe"] { fs::write(p.tree.join(name), "x").unwrap(); }
    fs::write(p.home.join("other/page.html"), "x").unwrap();
    fs::create_dir_all(p.home.join("Documents")).unwrap();
    let files = |n: usize| (0..n).map(|n| format!("project/f{n}.txt")).collect::<Vec<_>>();
    let modes = [p.link(LinkMode::Ask), p.link(LinkMode::Auto), p.link(LinkMode::Yolo)];
    let window = |page: &str| request("pc.window", json!({"action": "show", "page": page}));
    let open = |path: &str| request("pc.open", json!({"path": path}));
    let app = |name: &str| request("pc.app", json!({"action": "open", "name": name}));
    let act = |action: &str, paths: Vec<String>, to: Option<&str>| request("pc.files", json!({"action": action, "paths": paths, "to": to}));
    let one = |path: &str| vec![path.to_string()];
    for (r, expected) in [
        // Show Bob's own pages and files in an allowed folder, and close.
        (window("app:123"), ["no", "no", "no"]), (window("project:index.html"), ["no", "no", "no"]), (window("page.html"), ["no", "no", "no"]),
        (request("pc.window", json!({"action": "close"})), ["no", "no", "no"]), (request("pc.app", json!({"action": "close", "id": "12345678"})), ["no", "no", "no"]),
        // Show a web address, and a file elsewhere.
        (window("https://example.test/a"), ["change", "no", "no"]), (window("HTTP://example.test"), ["change", "no", "no"]), (window("../other/page.html"), ["outside", "outside", "no"]),
        // Programs, system tools, and files that run.
        (app("spotify"), ["change", "no", "no"]), (app("terminal"), ["change", "change", "no"]),
        (open("a.txt"), ["change", "no", "no"]), (open("project"), ["change", "no", "no"]), (open("tool.SH"), ["change", "change", "no"]), (open("setup.exe"), ["change", "change", "no"]), (open("../other/b.txt"), ["outside", "outside", "no"]),
        // Move and copy inside, to elsewhere and from elsewhere.
        (act("move", files(21), Some("new")), ["change", "no", "no"]), (act("copy", one("project"), Some("new")), ["change", "no", "no"]), (act("move", one("project"), Some("new")), ["change", "no", "no"]),
        (act("move", one("a.txt"), Some("../other")), ["outside", "outside", "no"]), (act("copy", vec!["a.txt".into(), "../other/b.txt".into()], Some("new")), ["outside", "outside", "no"]),
        (request("pc.files", json!({"action": "move", "paths": ["a.txt"], "name": "b.txt"})), ["change", "no", "no"]),
        // Delete: up to 20 files, more, a folder, and elsewhere.
        (act("delete", files(20), None), ["change", "no", "no"]), (act("delete", files(21), None), ["change", "change", "no"]), (act("delete", one("project"), None), ["change", "change", "no"]),
        (act("delete", one("../other/b.txt"), None), ["outside", "outside", "no"]), (act("delete", one("../other"), None), ["outside", "outside", "no"]),
        // Keys and passwords, in every mode, also as a target, a list, or inside a folder.
        (window("~/.ssh/id_test"), ["protected"; 3]), (open("~/.ssh/id_test"), ["protected"; 3]), (act("copy", one("~/.ssh/id_test"), Some("new")), ["protected"; 3]), (act("delete", one("~/.ssh"), None), ["protected"; 3]),
        (act("move", one("a.txt"), Some("~/.ssh")), ["protected"; 3]), (act("copy", vec!["a.txt".into(), "~/.ssh/id_test".into()], Some("new")), ["protected"; 3]),
    ] {
        assert_eq!([0, 1, 2].map(|n| asks(&modes[n], &r)), expected, "{} {}", r.operation, r.args);
        // Another agent than the owner's own is asked every time.
        let mut stranger = r.clone();
        stranger.principal = "someone".into();
        assert_eq!(asks(&modes[2], &stranger), "protected", "{} {}", r.operation, r.args);
    }
    #[cfg(unix)] // What the PC needs to start, and its snapshots, are asked in every mode too.
    for to in ["/boot/new", "~/other/.snapshots/1"] { assert_eq!([0, 1, 2].map(|n| asks(&modes[n], &act("copy", one("a.txt"), Some(to)))), ["system"; 3], "{to}"); }
    // After Stop nothing goes on by itself, whatever the mode.
    let mut held = p.link(LinkMode::Yolo);
    held.saved.holds.insert(String::new(), 1.0);
    for r in [window("app:123"), app("spotify"), act("delete", one("a.txt"), None), act("move", one("a.txt"), Some("new"))] { assert_eq!((asks(&modes[2], &r), asks(&held, &r)), ("no", "change"), "{}", r.operation); }
    // A list that names things elsewhere is judged by every line, and by where it lies.
    fs::write(p.tree.join("list.txt"), format!("{}\n{}\n", plain(&p.tree.join("a.txt")), plain(&p.home.join("other/b.txt")))).unwrap();
    fs::write(p.home.join("other/list.txt"), plain(&p.tree.join("a.txt"))).unwrap();
    for list in ["list.txt", "../other/list.txt"] { assert_eq!([0, 1, 2].map(|n| asks(&modes[n], &request("pc.files", json!({"action": "delete", "list": list})))), ["outside", "outside", "no"], "{list}"); }
    fs::write(p.tree.join("list.txt"), plain(&p.home.join(".ssh/id_test"))).unwrap();
    assert_eq!([0, 1, 2].map(|n| asks(&modes[n], &request("pc.files", json!({"action": "delete", "list": "list.txt"})))), ["protected"; 3]);
    // What a file says is not told by calling it a list: keys never, a file elsewhere only after a yes.
    let told = |link: &Live, list: &str| link.judge(&request("pc.files", json!({"action": "delete", "list": list}))).more.to_string();
    for link in &modes { assert!(told(link, "~/.ssh/id_test").contains("files_list_unreadable") && !told(link, "~/.ssh/id_test").contains("made up")); }
    assert_eq!([0, 1, 2].map(|n| told(&modes[n], "../other/b.txt").contains("two")), [false, false, true]);
    // Main folders are refused in every mode, and nobody is asked.
    for place in ["~", "~/Documents", ".", "..", "../other/../../home"] {
        for link in &modes {
            let verdict = link.judge(&act("delete", one(place), None));
            assert_eq!((verdict.ask, verdict.more["code"].as_str()), (None, Some("files_kept_place")), "{place}");
        }
    }
    // What cannot be done is said at once, with the names that come near.
    let unsure = modes[0].judge(&app("paint pr"));
    assert_eq!((unsure.ask, unsure.more["code"].as_str(), &unsure.more["names"]), (None, Some("app_not_found"), &json!(["Paint", "Paint Pro"])));
    assert_eq!(modes[0].judge(&app("drawing")).more["code"], "app_unsure");
    assert_eq!(modes[0].judge(&window("nothing.html")).error.as_deref(), Some("This file is not there."));
    // The step gets the real place, and the program that was found.
    assert_eq!(modes[1].judge(&window("project/../page.html")).args["page"], json!(plain(&p.tree.join("page.html"))));
    assert_eq!(modes[1].judge(&app("SPOTIFY")).args["found"]["name"], "Spotify");
    // The question of the PC goes to the phone too, which may answer it.
    let ask = modes[1].judge(&act("delete", files(21), None)).ask.unwrap();
    assert!(ask.note.unwrap().starts_with("Put 21 files (21 bytes) into the Recycle Bin? They can be restored.\nFrom: "));
    assert!(modes[1].phone_may(&act("delete", files(21), None)).is_ok() && modes[1].phone_may(&act("delete", one("~/.ssh"), None)).is_err());
    let ask = modes[1].judge(&act("move", vec!["../other/b.txt".into(), "../other/page.html".into()], Some("../other/new"))).ask.unwrap();
    assert_eq!((ask.path, ask.folder), (Some(p.home.join("other/b.txt")), Some(p.home.join("other"))));
    assert_eq!(modes[1].judge(&act("move", vec!["../other/b.txt".into()], Some("../bob-tree-2"))).ask.unwrap().folder, None, "one folder does not cover both");
    // Bob's own folder is allowed already, but it is not covered by the other one: only this once.
    let ask = modes[1].judge(&act("copy", one("../other/b.txt"), Some("../other"))).ask.unwrap();
    assert_eq!((ask.path, ask.folder), (Some(p.home.join("other/b.txt")), Some(p.home.join("other"))));
    // Requests of another shape are no requests.
    for (op, args) in [("pc.files", json!({"action": "delete", "paths": "a.txt"})), ("pc.files", json!({"action": "delete", "paths": [1]})), ("pc.files", json!({"action": "delete", "paths": vec!["a"; 201]})), ("pc.files", json!({"action": "delete", "paths": ["a"], "force": true})),
        ("pc.files", json!({})), ("pc.app", json!({"action": "open"})), ("pc.app", json!({"action": "kill", "id": "x"})), ("pc.window", json!({"action": "show"})), ("pc.window", json!({"page": "app:1"})), ("pc.edit", json!({"path": "a"})), ("pc.search", json!({"path": "a"}))] {
        assert!(!request(op, args.clone()).validate(), "{op} {args}");
    }
    assert!(act("delete", files(20), None).validate() && app("x").validate() && window("app:1").validate());
}

/// 10,000 lines, thousands of them with the same name: the question and the step stay quick.
#[test]
fn ten_thousand_lines_are_judged_and_moved_in_time() {
    let p = Place::new();
    for n in 0..100 { fs::create_dir_all(p.tree.join(format!("d{n}/a/b"))).unwrap(); }
    let list: String = (0..10_000).map(|n| {
        let file = if n % 2 == 0 { format!("d{}/a/b/file {n}.jpg", n % 100) } else { let deep = p.tree.join(format!("d{}/same{n}", n % 100)); fs::create_dir_all(&deep).unwrap(); format!("d{}/same{n}/IMG.jpg", n % 100) };
        fs::write(p.tree.join(&file), "x").unwrap();
        plain(&p.tree.join(file)) + "\n"
    }).collect();
    fs::write(p.tree.join("list.txt"), &list).unwrap();
    let r = request("pc.files", json!({"action": "move", "list": "list.txt", "to": "all"}));
    let began = std::time::Instant::now();
    let verdict = p.link(LinkMode::Ask).judge(&r);
    assert!(verdict.ask.unwrap().note.unwrap().starts_with("Move 10,000 files ("));
    let judged = began.elapsed();
    let done = execute(&r, &verdict.args, &verdict.root, &p.receipts(), Arc::new(AtomicBool::new(false)));
    assert_eq!((done["done"].as_u64(), fs::read_dir(p.tree.join("all")).unwrap().count()), (Some(10_000), 10_000));
    assert!(done["renamed"].as_array().unwrap().len() == 20 && done.to_string().len() < 32 * 1024);
    println!("judged in {judged:?}, all done in {:?}", began.elapsed());
    assert!(judged < Duration::from_secs(20));
}

/// Files over the whole way: asked, answered, done, told, taken back.
#[test]
fn files_are_asked_once_moved_and_taken_back() {
    let p = Place::new();
    let h = host(p.link(LinkMode::Ask));
    for n in 0..30 { fs::write(p.tree.join(format!("project/f{n}.txt")), n.to_string()).unwrap(); }
    let list = p.tree.join("list.txt");
    let all = |n: usize| (0..n).map(|n| plain(&p.tree.join(format!("project/f{n}.txt"))) + "\n").collect::<String>();
    fs::write(&list, all(25)).unwrap();
    let take = |r: &Request| crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({})), &p.receipts(), true).unwrap().0;
    let run = |r: &Request, d| crate::pc::perform_action(&h, &p.receipts(), &r.id, d, None, yes);
    let r = request("pc.files", json!({"action": "move", "list": "list.txt", "to": "all"}));
    assert!(take(&r).is_empty());
    assert!(h.lock().unwrap().link_view()["requests"][0]["ask"]["note"].as_str().unwrap().starts_with("Move 25 files ("));
    // The list changed after the question: the yes does not count for it, and the question is asked anew.
    fs::write(&list, all(26)).unwrap();
    assert!(run(&r, Decision::AllowOnce).unwrap_err().contains("changed after you were asked"));
    assert!(h.lock().unwrap().link_view()["requests"][0]["ask"]["note"].as_str().unwrap().starts_with("Move 26 files ("));
    let done = run(&r, Decision::AllowOnce).unwrap();
    assert_eq!((done["status"].as_str(), done["done"].as_u64(), done["undo"].as_str()), (Some("done"), Some(26), Some("possible")), "{done}");
    assert_eq!(fs::read_dir(p.tree.join("all")).unwrap().count(), 26);
    let back = undo(&p.receipts(), &r.id).unwrap();
    assert_eq!((back["back"].as_u64(), &back["problem"]), (Some(26), &Value::Null), "{back}");
    assert!(!p.tree.join("all").exists() && p.tree.join("project/f25.txt").exists());
    assert!(undo(&p.receipts(), &r.id).unwrap_err().contains("already undone"));
    // A folder that grows while the question waits is still the same folder.
    let r = request("pc.files", json!({"action": "delete", "paths": ["project"]}));
    take(&r);
    let _ = h.lock().unwrap().link_view();
    fs::write(p.tree.join("project/new.txt"), "new").unwrap();
    let done = run(&r, Decision::AllowOnce).unwrap();
    assert_eq!((done["status"].as_str(), done["done"].as_u64(), &done["undo"]), (Some("done"), Some(1), &Value::Null), "{done}");
    assert!(!p.tree.join("project").exists() && undo(&p.receipts(), &r.id).is_err());
    assert_eq!(crate::pc_files::tests::empty_bin(p.base.file_name().unwrap().to_str().unwrap()), 1);
    // A refusal keeps its code, and "no" does nothing.
    let r = request("pc.files", json!({"action": "delete", "paths": ["~"]}));
    take(&r);
    assert_eq!(run(&r, Decision::Automatic).unwrap()["code"], "files_kept_place");
    let r = request("pc.files", json!({"action": "delete", "paths": ["a.txt"]}));
    take(&r);
    assert_eq!(run(&r, Decision::Deny).unwrap()["status"], "denied");
    assert!(p.tree.join("a.txt").exists());
}
#[test]
fn an_undo_that_is_only_half_possible_says_so_and_a_crash_leaves_the_way_back() {
    let p = Place::new();
    let receipts = p.receipts();
    fs::create_dir_all(&receipts).unwrap();
    fs::create_dir_all(p.tree.join("to")).unwrap();
    for name in ["x", "y"] { fs::write(p.tree.join("to").join(name), name).unwrap(); }
    let id = "c".repeat(32);
    let pair = |from: &Path, to: &str| json!({"from": plain(from), "to": plain(&p.tree.join("to").join(to))}).to_string() + "\n";
    // The old place of y is a file now, so y cannot go back.
    fs::write(p.tree.join("was"), "a file").unwrap();
    fs::write(receipts.join(format!("{id}.moves")), pair(&p.tree.join("x"), "x") + &pair(&p.tree.join("was/y"), "y") + "{\"from\": \"cut off").unwrap();
    crate::pc::save(&receipts.join(format!("{id}.json")), &json!({"request": request("pc.files", json!({"action": "move"})), "status": "unknown"})).unwrap();
    assert!(undo(&receipts, &id).is_err());
    recover(&receipts);
    let half = undo(&receipts, &id).unwrap();
    assert_eq!((half["back"].as_u64(), half["again"].as_bool()), (Some(1), Some(true)), "{half}");
    assert!(half["problem"].as_str().unwrap().starts_with("1 is back. 1 is not. "), "{half}");
    assert!(p.tree.join("x").exists() && p.tree.join("to/y").exists());
    fs::remove_file(p.tree.join("was")).unwrap();
    assert_eq!(undo(&receipts, &id).unwrap()["again"], false);
    assert_eq!(fs::read_to_string(p.tree.join("was/y")).unwrap(), "y");
}

#[test]
fn a_change_of_bob_himself_is_asked_in_every_mode_and_only_once() {
    let p = Place::new();
    let version = "v0.99.2-dev-1234567";
    let settings = p.receipts().with_file_name("pc-settings.json");
    let builds = p.tree.join("workshop/.main/builds");
    fs::create_dir_all(&builds).unwrap();
    for mode in [LinkMode::Ask, LinkMode::Auto, LinkMode::Yolo] {
        let mut link = p.link(mode);
        for text in ["bob-self install ID", "bob-self undo ID", "bob-self program update codex 0.180.0", "cd x; ~/.local/bin/bob-self install ID", "bash -c 'bob-self undo ID'"] {
            let r = command(&text.replace("ID", version));
            let ask = link.judge(&r).ask.expect(text);
            assert_eq!((ask.reason, &ask.folder), ("change", &None), "{text}");
            // A phone that may approve can answer; no answer opens more than this one step.
            assert!(link.phone_may(&r).is_ok(), "{text}");
            for always in [false, true] { assert!(widen(&mut link, &r, always, None, &settings).is_err(), "{text}"); }
        }
        // Not on the plain way: another agent than the owner's own is decided at the PC, as always.
        let mut stranger = command(&format!("bob-self install {version}"));
        stranger.principal = "someone".into();
        assert_eq!(asks(&link, &stranger), "protected");
    }
    assert_eq!([asks(&p.link(LinkMode::Auto), &command("bob-self")), asks(&p.link(LinkMode::Auto), &command("bob-self build x"))], ["no", "no"]);
    let link = p.link(LinkMode::Yolo);
    let note = |text: &str| link.judge(&command(text)).ask.unwrap().note.unwrap();
    assert!(note(&format!("bob-self install {version}")).contains("not known here") && note(&format!("bob-self undo {version}")).contains("may be lost"));
    fs::write(builds.join(format!("{version}.json")), r#"{"database": false, "app": true}"#).unwrap();
    assert_eq!(note(&format!("bob-self install {version}")), "An undo later loses nothing. This PC also gets a new Bob app, at its next start.");
    assert_eq!(note(&format!("bob-self undo {version}")), "Nothing that was written since then is lost.");
    fs::write(builds.join(format!("{version}.json")), r#"{"database": true}"#).unwrap();
    assert!(note(&format!("bob-self install {version}")).contains("an undo later loses what is written after the install"));
    assert!(note(&format!("bob-self undo {version}")).contains("is lost: chats, calendar, tasks. A copy is saved first."));
    assert!(note("bob-self install app-1234567").contains("loses nothing") && note("bob-self program undo codex").contains("can be taken back"));
    assert!(note(&format!("bob-self install {version}; ls")).contains("not the plain command"));
}

/// The answer of the owner (or of a phone, by its request) to what `judge` asks now.
fn widen(link: &mut Live, r: &Request, always: bool, phone: Option<&str>, settings: &Path) -> Result<(), String> {
    let verdict = link.judge(r);
    link.widen(r, &verdict, always, phone, settings)
}

#[test]
fn answers_for_this_chat_and_always_open_only_that_folder() {
    let p = Place::new();
    let settings = p.receipts().with_file_name("pc-settings.json");
    let mut link = p.link(LinkMode::Auto);
    let outside = request("pc.read", json!({"path":"../other/b.txt"}));
    let mut elsewhere = outside.clone();
    elsewhere.conversation_id = "00000000-0000-0000-0000-0000000000c2".into();
    widen(&mut link, &outside, false, None, &settings).unwrap();
    assert_eq!([asks(&link, &outside), asks(&link, &elsewhere)], ["no", "outside"]);
    assert_eq!(asks(&link, &request("pc.read", json!({"path":"../bob-tree-2/c.txt"}))), "outside");
    assert!(!settings.exists(), "an answer for this chat is not saved");
    let mut link = p.link(LinkMode::Auto);
    crate::pc::merge_settings(&settings, "phone_approvals", json!(false)).unwrap();
    widen(&mut link, &outside, true, Some("x"), &settings).unwrap();
    assert_eq!([asks(&link, &outside), asks(&link, &elsewhere)], ["no", "no"]);
    let kept = saved(&settings).unwrap();
    assert_eq!((kept.folders.len(), kept.folders[0].added_from.as_str(), &kept.folders[0].path), (1, "phone", &p.home.join("other")));
    assert!(!crate::pc::phone_approvals_enabled(&settings), "other settings stay");
    for r in [request("pc.read", json!({"path":"~/.ssh/id_test"})), command("reboot"), request("pc.read", json!({"path":"../x"}))] {
        assert!(widen(&mut link, &r, true, None, &settings).is_err());
    }
}

#[test]
fn yolo_is_never_saved_and_ends_with_a_restart() {
    let p = Place::new();
    let settings = p.receipts().with_file_name("pc-settings.json");
    let mut link = p.link(LinkMode::Auto);
    assert!(link.from_phone(Some(LinkMode::Yolo), "App", &"d".repeat(32), &settings));
    assert_eq!((link.mode(), link.saved.mode), (LinkMode::Yolo, LinkMode::Auto));
    store(&settings, &link.saved).unwrap();
    assert!(!fs::read_to_string(&settings).unwrap().contains("yolo"));
    assert_eq!(live(saved(&settings).unwrap()).mode(), LinkMode::Auto);
    // A pause from the phone can be ended there; one from the PC only at the PC.
    assert!(link.from_phone(None, "App", "x", &settings));
    assert!(!link.free(&request("pc.read", json!({"path":"a.txt"}))));
    assert!(link.from_phone(Some(LinkMode::Ask), "App", "x", &settings));
    assert!(link.free(&request("pc.read", json!({"path":"a.txt"}))));
    link.saved.paused_by = Some("pc".into());
    assert!(!link.from_phone(Some(LinkMode::Auto), "App", "x", &settings));
}

#[test]
fn chats_are_named_only_when_bob_said_whose_they_are() {
    let mut h = Host::default();
    // Stop pressed in a chat before Bob's first answer after a start of the app.
    h.mode_sync.bump(CHAT);
    assert_eq!(h.mode_report(true)["conversations"], json!({}), "Bob refuses a list without a name");
    h.phone_scope = Some(json!(["sam", "sam", 1]).to_string());
    assert_eq!(h.mode_report(true)["conversations"][CHAT]["revision"], 1, "and it is not forgotten");
}

#[test]
fn only_an_older_bob_is_said_to_need_an_update() {
    let says = |code: &str, detail: &str| refusal(&json!({"code": code, "detail": detail, "hint": ""}).to_string()).map(|(_, text)| text);
    assert_eq!(says("gateway_http_422", "unsupported_fields"), Some(UPDATE));
    assert_eq!(says("invalid_args", "unsupported argument(s): link"), Some(UPDATE));
    for (code, detail) in [("gateway_http_422", "pc_link_refused"), ("gateway_http_400", "invalid_args")] {
        assert_eq!(says(code, detail), Some(REFUSED), "{detail}");
    }
    assert_eq!(says("gateway_http_403", "native_portal_required"), Some(SIGN_IN));
    for (code, detail) in [("transport_unavailable", "closed"), ("gateway_http_503", "execution_storage_unavailable"), ("timeout_no_reply", "")] {
        assert_eq!(says(code, detail), None, "{code}");
    }
}

#[test]
fn a_phone_cannot_allow_what_only_the_pc_decides() {
    let p = Place::new();
    let link = p.link(LinkMode::Yolo);
    assert!(link.phone_may(&command(if WINDOWS { "Stop-Computer" } else { "reboot" })).is_err());
    assert!(link.phone_may(&request("pc.read", json!({"path":"~/.ssh/id_test"}))).is_err());
    assert!(p.link(LinkMode::Ask).phone_may(&command("echo hi")).is_ok());
}

fn reply(requests: Vec<Value>, more: Value) -> Value {
    let mut value = json!({"requests": requests, "request_about": {}, "ended_tasks": [], "request_decisions": [], "credential_epoch": 1, "lane": "sam", "owner": "sam", "receipt_authorization": true,
        "mode_sync": {"decisions": [], "tasks": {}, "revoked": [], "acknowledged": [], "about": {}}});
    for (key, part) in more.as_object().unwrap() { value[key] = part.clone(); }
    value
}
fn host(link: Live) -> Mutex<Host> {
    let mut host = Host::default();
    host.link = Some(link);
    host.signer = Some(crate::pc_sign::Signer::new().unwrap());
    Mutex::new(host)
}
fn yes(op: &str, frame: Value) -> Result<Value, String> {
    let id = frame["payload"]["request_id"].clone();
    Ok(if op == "pc.claim" { json!({"claimed": true, "request_id": id}) } else { json!({"recorded": true, "request_id": id}) })
}

#[test]
fn a_step_runs_once_keeps_order_and_can_be_undone() {
    let p = Place::new();
    let h = host(p.link(LinkMode::Auto));
    let steps = [request("pc.read", json!({"path":"a.txt"})), request("pc.edit", json!({"path":"a.txt","old":"one","new":"1"})),
        request("pc.write", json!({"path":"new/file.txt","content":"fresh","preimage_sha256":null})), request("pc.read", json!({"path":"../other/b.txt"}))];
    let value = reply(steps.iter().map(|r| json!(r)).collect(), json!({}));
    let (automatic, _) = crate::pc::apply_queue(&mut h.lock().unwrap(), &value, &p.receipts(), true).unwrap();
    assert_eq!(automatic, steps[..3].iter().map(|r| r.id.clone()).collect::<Vec<_>>());
    let view = h.lock().unwrap().link_view();
    assert_eq!(view["requests"].as_array().unwrap().len(), 1, "only what waits for the owner is a card");
    assert_eq!(view["requests"][0]["ask"]["reason"], "outside");
    let run = |r: &Request, d| crate::pc::perform_action(&h, &p.receipts(), &r.id, d, None, yes);
    let first = run(&steps[0], Decision::Automatic).unwrap();
    assert_eq!((first["content"].as_str(), first["workspace"]["mode"].as_str()), (Some("one\n"), Some("auto")), "{first}");
    assert_eq!(first["workspace"]["instructions"]["text"], "Be brief.");
    let edited = run(&steps[1], Decision::Automatic).unwrap();
    assert_eq!((edited["status"].as_str(), edited["undo"].as_str()), (Some("done"), Some("possible")), "{edited}");
    assert!(edited["workspace"].is_null(), "the rules are sent once");
    assert_eq!(fs::read_to_string(p.tree.join("a.txt")).unwrap(), "1\n");
    assert!(run(&steps[1], Decision::Automatic).is_err(), "never twice");
    assert!(run(&steps[3], Decision::Automatic).is_err(), "outside is not automatic");
    fs::write(p.tree.join("AGENTS.md"), "Use tabs.").unwrap();
    let third = run(&steps[2], Decision::Automatic).unwrap();
    assert_eq!((third["status"].as_str(), third["workspace"]["instructions"]["text"].as_str()), (Some("done"), Some("Use tabs.")), "changed rules are sent again: {third}");
    assert_eq!(run(&steps[3], Decision::AllowOnce).unwrap()["content"], "two\n");
    // Undo puts back the old text, removes a new file, and refuses after a later change.
    undo(&p.receipts(), &steps[1].id).unwrap();
    assert_eq!(fs::read_to_string(p.tree.join("a.txt")).unwrap(), "one\n");
    assert!(undo(&p.receipts(), &steps[1].id).is_err());
    undo(&p.receipts(), &steps[2].id).unwrap();
    assert!(!p.tree.join("new/file.txt").exists());
    let last = request("pc.write", json!({"path":"later.txt","content":"x","preimage_sha256":null}));
    crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(last)], json!({})), &p.receipts(), true).unwrap();
    run(&last, Decision::Automatic).unwrap();
    fs::write(p.tree.join("later.txt"), "the owner's own words").unwrap();
    assert!(undo(&p.receipts(), &last.id).unwrap_err().contains("changed"));
    assert!(p.tree.join("later.txt").exists());
}

/// The person sees what each step did to which file; Bob hears only the first names of a command.
#[test]
fn a_step_tells_the_person_which_files_it_changed() {
    let p = Place::new();
    let h = host(p.link(LinkMode::Yolo));
    let full = |name: &str| plain(&name.split('/').fold(p.tree.clone(), |at, part| at.join(part)));
    let run = |r: Request| {
        crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({})), &p.receipts(), true).unwrap();
        let sent = Mutex::new(Value::Null);
        let done = crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::Automatic, None, |op, frame| { if op == "pc.receipt" { *sent.lock().unwrap() = frame["payload"]["result"].clone(); } yes(op, frame) }).unwrap();
        (done, sent.into_inner().unwrap())
    };
    let hears_nothing = |sent: &Value| assert!(sent["status"] == "done" && sent["changed"].is_null() && sent["changed_total"].is_null(), "{sent}");
    let (made, sent) = run(request("pc.write", json!({"path":"site/new.txt","content":"one\r\ntwo\r\n","preimage_sha256":null})));
    assert_eq!(made["changed"], json!([{"path": full("site/new.txt"), "what": "new", "added": 2, "removed": 0}]));
    assert!(made["diff"].as_str().unwrap().ends_with("@@ -1,0 +1,2 @@\n+one\n+two\n"), "{made}");
    hears_nothing(&sent);
    assert!(sent["diff"].is_null(), "Bob wrote it himself: {sent}");
    let sha = made["sha256"].clone();
    let (over, _) = run(request("pc.write", json!({"path":"site/new.txt","content":"one\r\n2\r\n","preimage_sha256":sha})));
    assert_eq!(over["changed"], json!([{"path": full("site/new.txt"), "what": "changed", "added": 1, "removed": 1}]));
    let (edited, sent) = run(request("pc.edit", json!({"path":"site/new.txt","old":"one","new":"1"})));
    assert_eq!((&edited["changed"][0]["added"], &edited["changed"][0]["removed"]), (&json!(1), &json!(1)), "{edited}");
    hears_nothing(&sent);
    // Several changes of one file are one step: one diff, one entry, one Undo.
    let (several, _) = run(request("pc.edit", json!({"path":"site/new.txt","edits":[{"old":"1","new":"one"},{"old":"2","new":"two"}]})));
    assert_eq!(several["changed"], json!([{"path": full("site/new.txt"), "what": "changed", "added": 2, "removed": 2}]), "{several}");
    assert_eq!(fs::read_to_string(p.tree.join("site/new.txt")).unwrap(), "one\r\ntwo\r\n");
    let (wrong, _) = run(request("pc.edit", json!({"path":"site/new.txt","edits":[{"old":"one","new":"1"},{"old":"three","new":"3"}]})));
    assert!(wrong.to_string().contains("Edit 2 of 2") && wrong.to_string().contains("Nothing was changed."), "{wrong}");
    assert_eq!(fs::read_to_string(p.tree.join("site/new.txt")).unwrap(), "one\r\ntwo\r\n", "all or none");
    run(request("pc.edit", json!({"path":"site/new.txt","old":"one","new":"1"})));
    // A file that was no text has no lines.
    fs::write(p.tree.join("logo.bin"), [0xff, 0xfe, 0x00]).unwrap();
    let (over, _) = run(request("pc.write", json!({"path":"logo.bin","content":"x","preimage_sha256":crate::pc_sign::digest(&[0xff, 0xfe, 0x00])})));
    assert_eq!((&over["diff"], &over["changed"]), (&Value::Null, &json!([{"path": full("logo.bin"), "what": "changed"}])));
    let (moved, sent) = run(request("pc.files", json!({"action":"move","paths":["site/new.txt","project"],"to":"old"})));
    assert_eq!((&moved["changed"], &moved["changed_total"]), (&json!([{"path": full("old/new.txt"), "from": full("site/new.txt"), "folder": false}, {"path": full("old/project"), "from": full("project"), "folder": true}]), &json!(2)));
    hears_nothing(&sent);
    let (ran, sent) = run(command(if WINDOWS { "1..30 | % { Set-Content \"f$_.txt\" x }; Remove-Item a.txt" } else { "for n in {1..30}; do echo x > f$n.txt; done; rm a.txt" }));
    assert_eq!((ran["changed_total"].as_u64(), &ran["changed"][0]), (Some(31), &json!({"path": full("a.txt"), "what": "deleted"})), "{ran}");
    assert_eq!((ran["changed"].as_array().unwrap().len(), sent["changed"].as_array().unwrap().len(), sent["changed_total"].as_u64()), (31, 20, Some(31)));
    assert!(ran["undo"].is_null(), "no way back is promised for a command");
    let (looked, _) = run(command("echo hello"));
    assert!(looked["changed"].is_null(), "{looked}");
}

#[test]
fn switching_off_pausing_expiry_and_other_owners_end_the_right_to_run() {
    let p = Place::new();
    let r = request("pc.read", json!({"path":"a.txt"}));
    let value = reply(vec![json!(r)], json!({}));
    let ready = |change: &dyn Fn(&mut Host)| {
        let h = host(p.link(LinkMode::Yolo));
        crate::pc::apply_queue(&mut h.lock().unwrap(), &value, &p.receipts(), true).unwrap();
        change(&mut h.lock().unwrap());
        crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::Automatic, None, |_, _| panic!("nothing may be sent"))
    };
    assert!(ready(&|h| h.link = None).is_err());
    assert!(ready(&|h| h.link.as_mut().unwrap().saved.paused_by = Some("phone".into())).is_err());
    assert!(ready(&|h| { h.ended.insert(r.task_id.clone()); }).is_err());
    assert!(ready(&|h| h.link.as_mut().unwrap().saved.owner = "someone".into()).is_err());
    let mut late = r.clone();
    late.expires_at = crate::pc::now() as f64 - 1.0;
    let h = host(p.link(LinkMode::Yolo));
    let (automatic, _) = crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(late)], json!({})), &p.receipts(), true).unwrap();
    assert!(automatic.is_empty());
    // Switched off between the claim and its answer: the step does not run.
    let h = host(p.link(LinkMode::Yolo));
    crate::pc::apply_queue(&mut h.lock().unwrap(), &value, &p.receipts(), true).unwrap();
    let result = crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::Automatic, None, |op, frame| {
        if op == "pc.claim" { let mut h = h.lock().unwrap(); h.link = None; stop_running(&mut h, None); }
        yes(op, frame)
    }).unwrap();
    assert_eq!((result["status"].as_str(), result["reason"].as_str()), (Some("stopped"), Some("Stopped because work on this PC was switched off")));
    assert!(result["content"].is_null());
    // A changed text under the same number is refused before anything else, and harms no other step.
    let (bad, good) = (request("pc.read", json!({"path":"a.txt"})), request("pc.read", json!({"path":"a.txt"})));
    let mut forged = json!(bad);
    forged["args"]["path"] = json!("b.txt");
    let huge = request("pc.write", json!({"path":"q.txt","content":"\"".repeat(100_000),"preimage_sha256":null}));
    let h = host(p.link(LinkMode::Yolo));
    let (automatic, _) = crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![forged, json!(huge), json!(good)], json!({})), &p.receipts(), true).unwrap();
    assert_eq!(automatic, [good.id.clone()]);
    let h = h.lock().unwrap();
    assert!(!h.pending.contains_key(&bad.id) && h.refused.contains_key(&bad.id) && h.refused.contains_key(&huge.id) && h.refused.len() == 2);
    // Another person's step is no damaged one: the whole answer is not for this PC.
    let mut other = request("pc.read", json!({"path":"a.txt"}));
    other.owner = "robin".into();
    assert!(crate::pc::apply_queue(&mut host(p.link(LinkMode::Yolo)).lock().unwrap(), &reply(vec![json!(other)], json!({})), &p.receipts(), true).is_err());
}

#[test]
fn a_phone_answer_for_a_folder_is_used_and_saved() {
    let p = Place::new();
    for (answer, saved_folders) in [("allow_once", 0), ("allow_chat", 0), ("allow_folder", 1)] {
        let _ = fs::remove_dir_all(p.base.join("data"));
        let h = host(p.link(LinkMode::Auto));
        let r = request("pc.read", json!({"path":"../other/b.txt"}));
        let decided = json!([{"id": r.id, "task_id": r.task_id, "args_sha256": r.args_sha256, "operation": r.operation, "state": "pending", "expires_at": r.expires_at,
            "agent": r.agent, "conversation_id": r.conversation_id, "phone_decision": {"decision": answer, "principal": "sam", "account_id_stated": "phone-1", "channel": "app", "decided_at": crate::pc::now() as f64,
                "shown": {"reason": "outside", "path": plain(&p.home.join("other/b.txt")), "folder": plain(&p.home.join("other"))}}}]);
        let (automatic, phone): (_, Vec<DecisionRecord>) = crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({"request_decisions": decided})), &p.receipts(), true).unwrap();
        assert!(automatic.is_empty() && phone.len() == 1, "{answer}");
        let result = crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::PhoneOnce(&phone[0]), None, yes).unwrap();
        assert_eq!(result["content"], "two\n", "{result}");
        let next = request("pc.read", json!({"path":"../other/b.txt"}));
        assert_eq!(h.lock().unwrap().link.as_ref().unwrap().free(&next), answer != "allow_once");
        assert_eq!(saved(&p.receipts().with_file_name("pc-settings.json")).map_or(0, |s| s.folders.len()), saved_folders);
    }
}

#[cfg(unix)]
#[test]
fn an_answer_counts_only_for_the_place_that_was_shown() {
    use std::os::unix::fs::symlink;
    let phone_answer = |r: &Request, decision: &str, shown: Value| json!([{"id": r.id, "task_id": r.task_id, "args_sha256": r.args_sha256, "operation": r.operation, "state": "pending",
        "expires_at": r.expires_at, "agent": r.agent, "conversation_id": r.conversation_id,
        "phone_decision": {"decision": decision, "principal": "sam", "account_id_stated": "1", "channel": "app", "decided_at": crate::pc::now() as f64, "shown": shown}}]);
    for (op, args, first, then) in [("pc.read", json!({"path":"in/b.txt"}), "other", "bob-tree-2"), ("pc.read", json!({"path":"in/id_test"}), "other", ".ssh"),
        ("pc.write", json!({"path":"in/new.txt","content":"x","preimage_sha256":null}), "bob-tree/project", "other")] {
        for answer in ["allow_once", "allow_folder", "phone"] {
            let p = Place::new();
            fs::write(p.home.join("bob-tree-2/b.txt"), "PRIVATE").unwrap();
            let to = |place: &str| { let _ = fs::remove_file(p.tree.join("in")); symlink(p.home.join(place), p.tree.join("in")).unwrap(); };
            to(first);
            let r = request(op, args.clone());
            let h = host(p.link(LinkMode::Ask));
            crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({})), &p.receipts(), true).unwrap();
            let ask = h.lock().unwrap().link_view()["requests"][0]["ask"].clone();
            to(then);
            let decided = phone_answer(&r, "allow_once", ask.clone());
            let refused = match answer {
                "phone" => {
                    let (_, phone) = crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({"request_decisions": decided})), &p.receipts(), true).unwrap();
                    crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::PhoneOnce(&phone[0]), None, |_, _| panic!("nothing may be sent"))
                }
                other => crate::pc::perform_action(&h, &p.receipts(), &r.id, if other == "allow_once" { Decision::AllowOnce } else { Decision::AllowWide(true) }, None, |_, _| panic!("nothing may be sent")),
            };
            assert!(refused.unwrap_err().contains("changed"), "{op} {answer}");
            assert!(h.lock().unwrap().link.as_ref().unwrap().saved.folders.is_empty());
            let now = h.lock().unwrap().link_view()["requests"][0]["ask"].clone();
            assert_ne!(now, ask, "the new place is shown");
            assert!(!p.home.join("other/new.txt").exists());
            // Also after a restart in between, when only the phone knows what it showed.
            if answer == "phone" {
                let h = host(p.link(LinkMode::Ask));
                let (_, phone) = crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({"request_decisions": decided})), &p.receipts(), true).unwrap();
                for answer in &phone { assert!(crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::PhoneOnce(answer), None, |_, _| panic!("nothing may be sent")).is_err()); }
            }
        }
    }
}

#[cfg(unix)]
#[test]
fn a_command_with_two_places_shows_both_and_is_not_widened_by_one() {
    let p = Place::new();
    fs::create_dir_all(p.home.join("other/deep")).unwrap();
    let link = p.link(LinkMode::Auto);
    let ask = link.judge(&command("cat ../other/b.txt ../bob-tree-2/c.txt")).ask.unwrap();
    assert_eq!((ask.reason, ask.folder), ("outside", None));
    assert!(ask.note.unwrap().contains(&plain(&p.home.join("bob-tree-2/c.txt"))));
    let ask = link.judge(&command("cat ../other/b.txt ../other/deep/x ../other")).ask.unwrap();
    assert_eq!(ask.folder, Some(p.home.join("other")), "one folder that covers all may be allowed");
}

#[test]
fn stop_holds_the_reply_and_what_the_owner_writes_later_goes_on() {
    let _alone = stop_test_alone();
    let p = Place::new();
    let (first, mut second) = (command("sleep 30"), command("echo went on > proof.txt"));
    second.task_id = "8".repeat(32); // Bob opens a new task for the next step of the same reply
    let now = crate::pc::exact_time();
    let queue = |r: &Request, began: f64| {
        prepare(&json!({"request_turns": {r.id.as_str(): began}, "requests": [r]}));
        crate::pc::apply_queue(&mut crate::pc::host().lock().unwrap(), &reply(vec![json!(r)], json!({})), &p.receipts(), true).unwrap().0
    };
    *crate::pc::host().lock().unwrap() = host(p.link(LinkMode::Yolo)).into_inner().unwrap();
    assert_eq!(queue(&first, now - 5.0).len(), 1);
    let (receipts, id) = (p.receipts(), first.id.clone());
    let running = std::thread::spawn(move || crate::pc::perform_action(crate::pc::host(), &receipts, &id, Decision::Automatic, None, yes).unwrap());
    std::thread::sleep(Duration::from_millis(400));
    stop(None);
    let ended = running.join().unwrap();
    assert_eq!((ended["status"].as_str(), ended["reason"].as_str()), (Some("stopped"), Some(if WINDOWS { "Task stopped" } else { "Stopped by the owner" })));
    assert!(queue(&second, now - 5.0).is_empty(), "the same reply goes on by itself after Stop");
    let run = || crate::pc::perform_action(crate::pc::host(), &p.receipts(), &second.id, Decision::Automatic, None, yes);
    assert!(run().is_err());
    assert_eq!(crate::pc::host().lock().unwrap().link_view()["requests"][0]["ask"]["reason"], "change");
    let mut unknown = command("echo x");
    unknown.task_id = "9".repeat(32);
    assert!(queue(&unknown, 0.0).is_empty(), "a step of an unknown reply is held too");
    // A message written after Stop.
    let mut third = command("echo x");
    third.task_id = "a".repeat(32);
    assert_eq!(queue(&third, now + 60.0).len(), 1);
    // "Go on" at the PC.
    crate::pc::host().lock().unwrap().link.as_mut().unwrap().saved.holds.clear();
    assert_eq!(run().unwrap()["status"], "done");
    *crate::pc::host().lock().unwrap() = Host::default();
}

#[cfg(unix)]
#[test]
fn a_very_long_command_holds_up_neither_stop_nor_the_window() {
    let _alone = stop_test_alone();
    let p = Place::new();
    let bomb = command(&"/*/*/*/*/* ".repeat(700));
    for mode in [LinkMode::Ask, LinkMode::Yolo] {
        let started = std::time::Instant::now();
        let ask = p.link(mode).judge(&bomb).ask.unwrap();
        assert!(started.elapsed() < Duration::from_millis(700), "{:?}", started.elapsed());
        assert!(ask.note.unwrap().contains("too long"));
    }
    let first = command("sleep 30");
    *crate::pc::host().lock().unwrap() = host(p.link(LinkMode::Yolo)).into_inner().unwrap();
    crate::pc::host().lock().unwrap().pending.insert(first.id.clone(), first.clone());
    let (receipts, id) = (p.receipts(), first.id.clone());
    let running = std::thread::spawn(move || crate::pc::perform_action(crate::pc::host(), &receipts, &id, Decision::Automatic, None, yes).unwrap());
    std::thread::sleep(Duration::from_millis(400));
    // Even while something keeps the state locked, the running command ends.
    let locked = crate::pc::host().lock().unwrap();
    let started = std::time::Instant::now();
    let stopping = std::thread::spawn(|| stop(None));
    std::thread::sleep(Duration::from_millis(300));
    assert!(RUNNING.lock().unwrap().iter().filter(|run| run.id == first.id).all(|run| run.flag.load(Ordering::SeqCst)));
    drop(locked);
    stopping.join().unwrap();
    assert_eq!(running.join().unwrap()["status"], "stopped");
    assert!(started.elapsed() < Duration::from_secs(2), "{:?}", started.elapsed());
    *crate::pc::host().lock().unwrap() = Host::default();
}

#[test]
fn the_settings_file_gives_no_yolo_and_no_whole_disk() {
    let p = Place::new();
    let settings = p.receipts().with_file_name("pc-settings.json");
    let mut link = p.link(LinkMode::Auto);
    link.saved.folders = vec![Folder { path: p.home.join("other"), added_from: "pc".into(), at: 1 }];
    store(&settings, &link.saved).unwrap();
    assert_eq!(saved(&settings).unwrap(), link.saved);
    // What a script can write there.
    let mut file: Value = serde_json::from_slice(&fs::read(&settings).unwrap()).unwrap();
    file["link"]["mode"] = json!("yolo");
    file["link"]["folders"] = json!([{"path": "/", "added_from": "pc", "at": 1}, {"path": plain(&p.home.join("other")), "added_from": "pc", "at": 1}]);
    file["phone_approvals"] = json!(true);
    fs::write(&settings, file.to_string()).unwrap();
    let read = saved(&settings).unwrap();
    assert_eq!((read.mode, read.folders.len(), live(read).mode()), (LinkMode::Ask, 1, LinkMode::Ask));
    let checked = checked_settings(file.clone());
    assert_eq!((checked["link"]["mode"].as_str(), checked["phone_approvals"].as_bool()), (Some("ask"), Some(false)));
    file["link"]["start_folder"] = json!(if WINDOWS { "C:\\" } else { "/" });
    fs::write(&settings, file.to_string()).unwrap();
    assert!(saved(&settings).is_none_or(|s| s.start_folder != Path::new("/")));
}

#[test]
fn on_bob_on_this_pc_the_link_rests_and_the_older_way_works() {
    let p = Place::new();
    let r = request("pc.read", json!({"path": plain(&p.tree.join("a.txt"))}));
    let h = host(p.link(LinkMode::Yolo));
    let mut rest = None;
    let server = Ok(Some(json!({"host": "h"})));
    settle_to(&mut h.lock().unwrap(), &mut rest, &server);
    assert!(h.lock().unwrap().link.is_some() && rest.is_none());
    settle_to(&mut h.lock().unwrap(), &mut rest, &Ok(None));
    assert!(h.lock().unwrap().link.is_none() && rest.is_some());
    h.lock().unwrap().pending.insert(r.id.clone(), r.clone());
    let done = crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::AllowTask, Some(&plain(&p.tree)), yes).unwrap();
    assert_eq!(done["content"], "one\n", "{done}");
    settle_to(&mut h.lock().unwrap(), &mut rest, &server);
    let h = h.lock().unwrap();
    assert_eq!(h.link.as_ref().unwrap().mode(), LinkMode::Ask, "back on the server, without Yolo");
}

#[cfg(unix)]
#[test]
fn a_pipe_is_not_read_and_odd_characters_are_written_out() {
    let p = Place::new();
    let pipe = p.tree.join("pipe");
    let name = std::ffi::CString::new(plain(&pipe)).unwrap();
    assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
    let link = p.link(LinkMode::Auto);
    for r in [request("pc.read", json!({"path":"pipe"})), request("pc.read", json!({"path":"pipe","offset":1})), request("pc.write", json!({"path":"pipe","content":"x","preimage_sha256":null}))] {
        let verdict = link.judge(&r);
        let started = std::time::Instant::now();
        let out = execute(&r, &verdict.args, &verdict.root, &p.receipts(), Arc::new(AtomicBool::new(false)));
        assert!(out["status"] == "failed" && started.elapsed() < Duration::from_secs(1), "{out}");
    }
    let edit = request("pc.edit", json!({"path":"pipe","old":"a","new":"b"}));
    assert!(crate::pc::edit_preview(&edit, &link.judge(&edit).args).is_none());
    let ask = link.judge(&request("pc.read", json!({"path":"../a\u{202e}b"}))).ask.unwrap();
    assert!(shown_ask(&ask)["path"].as_str().unwrap().ends_with("a\\u{202e}b"));
    let ask = link.judge(&command("cat '../a\u{1}b'")).ask.unwrap();
    assert!(shown_ask(&ask)["path"].as_str().unwrap().ends_with("a\\u{1}b"));
}

#[test]
fn results_after_a_restart_still_say_what_the_step_was() {
    let p = Place::new();
    let r = request("pc.read", json!({"path":"a.txt"}));
    let h = host(p.link(LinkMode::Auto));
    crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({})), &p.receipts(), true).unwrap();
    let started = crate::pc::exact_time() * 1000.0 - 1.0;
    crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::Automatic, None, yes).unwrap();
    let h = host(p.link(LinkMode::Auto));
    crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![], json!({})), &p.receipts(), true).unwrap();
    assert_eq!(h.lock().unwrap().link_view()["outcomes"][&r.id]["request_args"]["path"], "a.txt");
    // To the millisecond: a quick step stays under the answer it belongs to.
    assert!(h.lock().unwrap().link_view()["outcomes"][&r.id]["time_ms"].as_f64().unwrap() >= started);
}

#[test]
fn a_stop_is_part_of_what_is_saved_and_the_list_stays_short() {
    let p = Place::new();
    let mut link = p.link(LinkMode::Auto);
    let r = request("pc.read", json!({"path":"a.txt"}));
    link.turns.insert(r.id.clone(), 100.0);
    link.saved.hold(CHAT, 200.0);
    let kept: Saved = serde_json::from_value(json!(link.saved)).unwrap();
    let again = Live { home: p.home.clone(), turns: link.turns.clone(), ..live(kept) };
    assert_eq!(asks(&again, &r), "change", "a restart must not end a Stop");
    // A file of the version before this one has none of the new fields.
    let mut old = json!(link.saved);
    for key in ["holds", "released", "ends", "off_untold", "clock_ms"] { old.as_object_mut().unwrap().remove(key); }
    assert!(serde_json::from_value::<Saved>(old).unwrap().holds.is_empty());
    for n in 0..HOLDS + 50 { link.saved.hold(&format!("chat {n}"), 1000.0 + n as f64); }
    assert!(link.saved.holds.len() <= HOLDS + 1);
    // The oldest ones became one for every chat, so nothing that was stopped can go on.
    assert!(link.saved.holds[""] >= 1048.0 && link.saved.holds["chat 249"] == 1249.0 && !link.saved.holds.contains_key(CHAT));
    link.saved.hold("", 5000.0);
    assert_eq!(link.saved.holds.len(), 1);
}

#[test]
fn a_clock_that_was_wrong_makes_no_stop_that_nobody_can_end() {
    // Seven hours behind, then ahead, then set right: Bob's time goes on by how long the PC ran.
    let heard = Some((1_800_000_000.0, Duration::from_secs(50)));
    for here in [1_800_000_010.0 - 25200.0, 1_800_000_010.0 + 25200.0, 1_800_000_010.0] {
        let ahead = ahead_ms(heard, Duration::from_secs(60), here).unwrap();
        assert!((here + ahead as f64 / 1000.0 - 1_800_000_010.0).abs() < 0.01, "{ahead}");
    }
    assert_eq!(ahead_ms(None, Duration::from_secs(60), 1.0), None);
    // A Stop that got a time to come is one of now, once Bob said what time it is.
    let p = Place::new();
    let mut link = p.link(LinkMode::Auto);
    let r = request("pc.read", json!({"path":"a.txt"}));
    link.turns.insert(r.id.clone(), 1100.0);
    link.saved.hold("", 1000.0 + 25200.0);
    assert_eq!(asks(&link, &r), "change");
    link.saved.not_later_than(1050.0);
    assert_eq!((link.saved.holds[""], asks(&link, &r)), (1050.0, "no"), "a message after the Stop works");
    // "Go on" is later than every Stop, also before Bob said his time.
    link.saved.hold(CHAT, 9000.0);
    link.saved.go_on(1200.0);
    assert!(link.saved.holds.is_empty() && link.saved.released >= 9000.0);
    link.saved.not_later_than(1300.0);
    assert_eq!(link.saved.released, 1300.0, "the next Stop counts again");
}

#[test]
fn a_change_that_cannot_be_made_is_no_question() {
    let p = Place::new();
    let ask = p.link(LinkMode::Ask);
    let sha = crate::pc_sign::digest(b"one\n");
    let why = |r: &Request| { let v = ask.judge(r); (v.ask.map_or("no", |a| a.reason), v.error.unwrap_or_default()) };
    fs::write(p.tree.join("big.txt"), vec![b'a'; 4 * 1024 * 1024 + 1]).unwrap();
    fs::write(p.tree.join("picture.bin"), [0xff, 0xfe, 0x00]).unwrap();
    for (r, words) in [
        // Too large to undo is also too large to change, so no card can promise an undo that is not there.
        (request("pc.edit", json!({"path":"big.txt","old":"a","new":"b"})), "4 MiB limit"),
        (request("pc.write", json!({"path":"big.txt","content":"x","preimage_sha256":sha})), "128 KiB"),
        (request("pc.edit", json!({"path":"picture.bin","old":"a","new":"b"})), "UTF-8"),
        (request("pc.edit", json!({"path":"a.txt","old":"not there","new":"x"})), "not"),
        (request("pc.edit", json!({"path":"missing.txt","old":"x","new":"y"})), "existing file"),
        (request("pc.write", json!({"path":"a.txt","content":"x","preimage_sha256":null})), "exists already"),
        (request("pc.write", json!({"path":"a.txt","content":"x","preimage_sha256":"0".repeat(64)})), "changed since you read it"),
        (request("pc.write", json!({"path":"missing.txt","content":"x","preimage_sha256":sha})), "absent"),
    ] {
        let (reason, error) = why(&r);
        assert!(reason == "no" && error.contains(words), "{reason} {error}");
        // Nothing runs for it either: the agent gets the reason.
        let h = host(p.link(LinkMode::Ask));
        crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({})), &p.receipts(), true).unwrap();
        let result = crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::Automatic, None, yes).unwrap();
        assert_eq!((result["status"].as_str(), result["reason"].as_str()), (Some("failed"), Some(error.as_str())));
    }
    assert_eq!(fs::read_to_string(p.tree.join("a.txt")).unwrap(), "one\n");
    // What can be made is asked as before; what lies elsewhere is asked without saying what is in it.
    assert_eq!(why(&request("pc.edit", json!({"path":"a.txt","old":"one","new":"two"}))).0, "change");
    assert_eq!(why(&request("pc.write", json!({"path":"a.txt","content":"x","preimage_sha256":sha}))).0, "change");
    assert_eq!(why(&request("pc.edit", json!({"path":"../other/b.txt","old":"not there","new":"x"}))), ("outside", String::new()));
}

#[test]
fn the_card_of_a_write_shows_the_text_or_the_change() {
    let p = Place::new();
    let sha = crate::pc_sign::digest(b"one\n");
    let (new, over) = (request("pc.write", json!({"path":"new.txt","content":"ä".repeat(20_000),"preimage_sha256":null})),
        request("pc.write", json!({"path":"a.txt","content":"two\n","preimage_sha256":sha})));
    let h = host(p.link(LinkMode::Ask));
    crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(new), json!(over)], json!({})), &p.receipts(), true).unwrap();
    let view = h.lock().unwrap().link_view();
    let card = |r: &Request| view["requests"].as_array().unwrap().iter().find(|c| c["request"]["id"] == json!(r.id)).unwrap().clone();
    let file = card(&new)["file"].clone();
    assert_eq!((file["kind"].as_str(), file["bytes"].as_u64(), file["cut"].as_bool()), (Some("new"), Some(40_000), Some(true)));
    assert_eq!(file["text"].as_str().unwrap().len(), 24 * 1024);
    let card = card(&over);
    assert_eq!(card["file"]["kind"], "replaces");
    assert!(card["preview"].as_str().unwrap().contains("-one") && card["preview"].as_str().unwrap().contains("+two"));
    assert_eq!(view["link"]["start_folder"], json!(plain(&p.tree)));
}

#[test]
fn password_files_are_asked_in_yolo_by_the_file_tools_too() {
    let p = Place::new();
    let yolo = p.link(LinkMode::Yolo);
    for path in ["vault.kdbx", "old/Passwords.KDBX", "x.kdb", "~/.config/Bitwarden/data.json", "~/.config/Bitwarden CLI/data.json", "~/.config/1Password/1password.sqlite"] {
        if WINDOWS && path.contains(".config") { continue; }
        for op in ["pc.read", "pc.search"] { assert_eq!(asks(&yolo, &request(op, json!({"path":path,"pattern":"x"}))), "protected", "{op} {path}"); }
    }
    assert_eq!(asks(&yolo, &request("pc.read", json!({"path":"notes about kdbx.txt"}))), "no");
    if !WINDOWS {
        assert_eq!(asks(&yolo, &request("pc.write", json!({"path":"/etc/default/limine","content":"x","preimage_sha256":null}))), "system");
        assert_eq!(asks(&yolo, &request("pc.read", json!({"path":"/etc/default/limine"}))), "no");
    }
}

#[test]
fn a_huge_result_is_made_small_enough_to_send() {
    let p = Place::new();
    let r = command("true");
    for result in [json!({"status":"done","diff":"\u{1}".repeat(300_000),"content":"x".repeat(300_000),"stdout":"y".repeat(200_000)}),
        json!({"status":"done","entries":(0..5000).map(|n| json!({"name": format!("{n}").repeat(200)})).collect::<Vec<_>>(),"odd":"z".repeat(400_000)})] {
        let saved = json!({"request": r, "authorization": {"decision":"automatic","mode":"auto","channel":null,"decided_at_ms":1}, "result": result,
            "server": server_mark(&p.link(LinkMode::Auto).saved)});
        let h = host(p.link(LinkMode::Auto));
        let frame = crate::pc::receipt_again(&h.lock().unwrap(), &saved, &p.receipts()).unwrap();
        assert!(frame.to_string().len() < 192 * 1024, "{}", frame.to_string().len());
        assert_eq!((frame["payload"]["result"]["status"].as_str(), frame["payload"]["request_id"].as_str()), (Some("done"), Some(r.id.as_str())));
    }
}

#[test]
fn a_result_goes_only_to_the_server_that_asked() {
    let p = Place::new();
    let elsewhere = || {
        let mut link = p.link(LinkMode::Auto);
        link.saved.connection = json!({"user":"u","host":"another","broker":"b"});
        link
    };
    let r = command("echo for the first server");
    let h = host(p.link(LinkMode::Auto));
    crate::pc::apply_queue(&mut h.lock().unwrap(), &reply(vec![json!(r)], json!({})), &p.receipts(), true).unwrap();
    // While the step is on its way, the owner switches this on for another server.
    crate::pc::perform_action(&h, &p.receipts(), &r.id, Decision::Automatic, None, |op, frame| {
        assert_eq!(op, "pc.claim", "the other server must not get the result");
        h.lock().unwrap().link = Some(elsewhere());
        yes(op, frame)
    }).unwrap();
    assert!(h.lock().unwrap().unsent.is_empty());
    let saved: Value = serde_json::from_slice(&fs::read(p.receipts().join(format!("{}.json", r.id))).unwrap()).unwrap();
    assert!(saved["result"].is_object() && saved["recorded"].is_null(), "it waits in its file");
    // Later tries keep to it as well, and the first server gets it when it is back.
    assert!(crate::pc::receipt_again(&h.lock().unwrap(), &saved, &p.receipts()).is_none());
    h.lock().unwrap().link = Some(p.link(LinkMode::Auto));
    assert!(crate::pc::receipt_again(&h.lock().unwrap(), &saved, &p.receipts()).is_some());
    // What was kept in memory for the first server is not told to the next one.
    let mut h = h.lock().unwrap();
    h.undone.insert(r.id.clone(), 1.0);
    h.refused.insert(r.id.clone(), "no".into());
    h.unsent.insert(r.id.clone(), (0, 0));
    forget_others(&mut h);
    assert!(h.undone.is_empty() && h.refused.is_empty() && h.unsent.is_empty());
}

#[test]
fn old_notes_about_steps_go_by_age() {
    let p = Place::new();
    let notes = p.receipts();
    fs::create_dir_all(&notes).unwrap();
    let day = |days: u64| std::time::SystemTime::now() - Duration::from_secs(days * 86400);
    for (name, age) in [("a.stdout", 6), ("b.stdout", 8), ("b.stderr", 8), ("b.json", 8), ("c.json", 15), ("c.before", 15), ("d.created", 13), ("keep.txt", 99)] {
        fs::write(notes.join(name), "x").unwrap();
        fs::File::options().write(true).open(notes.join(name)).unwrap().set_modified(day(age)).unwrap();
    }
    tidy(&notes);
    let mut left: Vec<String> = fs::read_dir(&notes).unwrap().flatten().map(|f| f.file_name().to_string_lossy().into_owned()).collect();
    left.sort();
    assert_eq!(left, ["a.stdout", "b.json", "d.created", "keep.txt"]);
}

#[cfg(target_os = "linux")]
#[test]
fn after_a_crash_only_the_programs_of_this_bob_are_ended() {
    use std::os::unix::process::CommandExt;
    let _alone = stop_test_alone();
    let p = Place::new();
    let notes = p.receipts();
    fs::create_dir_all(&notes).unwrap();
    let (ours, other) = (command("sleep 71"), uuid::Uuid::new_v4().simple().to_string());
    crate::pc::save(&notes.join(format!("{}.json", ours.id)), &json!({"request": ours, "stage": "claiming", "status": "unknown"})).unwrap();
    let sleep = |mark: &str| std::process::Command::new("sleep").arg("71").env("BOB_PC_STEP", mark).process_group(0).spawn().unwrap();
    let (mut mine, mut theirs) = (sleep(&ours.id), sleep(&other));
    std::thread::sleep(Duration::from_millis(100));
    let reaper = std::thread::spawn(move || mine.wait().unwrap());
    assert!(recover(&notes).is_empty());
    assert!(!reaper.join().unwrap().success());
    assert!(theirs.try_wait().unwrap().is_none(), "another Bob's program was ended");
    theirs.kill().unwrap();
    let _ = theirs.wait();
    let saved: Value = serde_json::from_slice(&fs::read(notes.join(format!("{}.json", ours.id))).unwrap()).unwrap();
    assert!(saved["result"]["status"] == "unknown" && saved["result"]["reason"].as_str().unwrap().contains("closed in the middle"), "{saved}");
}

/// A program is there: only for the tests below.
#[cfg(windows)]
fn alive(pid: &str) -> bool {
    let out = std::process::Command::new(r"C:\Windows\System32\tasklist.exe").args(["/NH", "/FI", &format!("PID eq {pid}")]).output().unwrap();
    String::from_utf8_lossy(&out.stdout).split_whitespace().any(|word| word == pid)
}
#[cfg(windows)]
#[test]
fn on_windows_stop_ends_a_command_and_the_programs_it_started() {
    let _alone = stop_test_alone();
    let p = Place::new();
    let first = command("$c = Start-Process -NoNewWindow -PassThru powershell.exe -ArgumentList '-NoProfile','-Command','Start-Sleep 90'; Set-Content child.txt $c.Id; Start-Sleep 90");
    *crate::pc::host().lock().unwrap() = host(p.link(LinkMode::Yolo)).into_inner().unwrap();
    crate::pc::host().lock().unwrap().pending.insert(first.id.clone(), first.clone());
    let (receipts, id) = (p.receipts(), first.id.clone());
    let running = std::thread::spawn(move || crate::pc::perform_action(crate::pc::host(), &receipts, &id, Decision::Automatic, None, yes).unwrap());
    let note = p.tree.join("child.txt");
    let child = (0..150).find_map(|_| {
        std::thread::sleep(Duration::from_millis(100));
        fs::read_to_string(&note).ok().map(|t| t.trim().to_owned()).filter(|t| !t.is_empty())
    }).expect("the command did not start its program");
    assert!(alive(&child));
    let started = std::time::Instant::now();
    stop(None);
    assert_eq!(running.join().unwrap()["status"], "stopped");
    assert!(started.elapsed() < Duration::from_secs(3), "{:?}", started.elapsed());
    std::thread::sleep(Duration::from_millis(300));
    assert!(!alive(&child), "the program that the command started goes on after Stop");
    *crate::pc::host().lock().unwrap() = Host::default();
}
#[cfg(windows)]
#[test]
fn on_windows_commands_keep_quotes_and_text_in_every_language() {
    let p = Place::new();
    fs::create_dir_all(p.tree.join("my folder")).unwrap();
    fs::write(p.tree.join("my folder/note.txt"), "found it").unwrap();
    fs::write(p.tree.join("thai.txt"), "สวัสดี é ü").unwrap();
    fs::write(p.tree.join("show.ps1"), "param($c) Write-Output \"got $c\"").unwrap();
    let run = |shell: &str, argv: Value| {
        let r = request("pc.run", json!({"shell": shell, "argv": argv, "cwd": ".", "timeout_s": 60}));
        let verdict = p.link(LinkMode::Yolo).judge(&r);
        let out = execute(&r, &verdict.args, &verdict.root, &p.receipts(), Arc::new(AtomicBool::new(false)));
        format!("{} {}{}", out["status"].as_str().unwrap(), out["stdout"].as_str().unwrap_or("").trim(), out["stderr"].as_str().unwrap_or("").trim())
    };
    let seen: Vec<String> = [
        run("powershell", json!(["-Command", "Get-Content \"my folder\\note.txt\""])),
        run("powershell", json!(["-Command", "Write-Output 'สวัสดี é ü'"])),
        run("powershell", json!(["-Command", "Get-Content -Encoding UTF8 thai.txt"])),
        run("powershell", json!(["-Command", "cmd /c echo é"])),
        run("powershell", json!(["-ExecutionPolicy", "Bypass", "-File", "show.ps1", "-c", "foo"])),
        run("powershell", json!(["-ExecutionPolicy", "Bypass", "./show.ps1", "-c", "foo"])),
        run("powershell", json!(["-ExecutionPolicy", "Bypass", "-c", "./show.ps1", "-c", "é"])),
        run("cmd", json!(["/C", "type \"my folder\\note.txt\""])),
        run("cmd", json!(["/C", "type", "my folder\\note.txt"])),
        run("cmd", json!(["/C", "echo one&& echo \"two words\" & exit 7"])),
    ].into();
    assert_eq!(seen, ["done found it", "done สวัสดี é ü", "done สวัสดี é ü", "done é", "done got foo", "done got foo", "done got é", "done found it", "done found it", "failed one\r\n\"two words\""]);
}
#[cfg(windows)]
#[test]
fn on_windows_named_folders_and_stored_sign_ins_are_asked() {
    let p = Place::new();
    let (auto, yolo) = (p.link(LinkMode::Auto), p.link(LinkMode::Yolo));
    for text in [r"Get-ChildItem $env:APPDATA", r"Get-Content $env:LocalAppData\x\y.txt", r"cmd /c dir %APPDATA%", r"cd $env:ProgramData; dir"] {
        assert_eq!([asks(&auto, &command(text)), asks(&yolo, &command(text))], ["outside", "no"], "{text}");
    }
    for text in ["Write-Output $env:PATH", "Write-Output $env:USERNAME", r"& $env:SystemRoot\System32\where.exe git", "Write-Output 50%"] { assert_eq!(asks(&auto, &command(text)), "no", "{text}"); }
    for path in ["~/.claude/.credentials.json", "~/.codex/auth.json", "~/.git-credentials", "~/.aws/credentials", "~/.docker/config.json", "~/AppData/Roaming/GitHub CLI/hosts.yml"] {
        assert_eq!(asks(&yolo, &request("pc.read", json!({"path": path}))), "protected", "{path}");
        assert_eq!(asks(&yolo, &command(&format!("Get-Content '{path}'"))), "protected", "{path}");
    }
    for path in ["~/.claude/settings.json", "~/.codex/config.toml", "~/.gitconfig"] { assert_eq!(asks(&yolo, &request("pc.read", json!({"path": path}))), "no", "{path}"); }
}
