//! Installed programs: find by name, start, look, close what Bob opened. Bob starts them himself,
//! not with a command: on Windows a command ends every program it started.
use crate::pc::Request;
use serde_json::{json, Value};
use std::{
    sync::{atomic::{AtomicBool, Ordering}, Mutex},
    time::{Duration, Instant},
};

/// What this app tells Bob it can do. Only Windows lets Bob see which windows belong to a program.
pub(crate) const CAN: &[&str] = if cfg!(windows) { &["open_app", "close_app"] } else { &["open_app"] };
const KNOWN_FOR: Duration = Duration::from_secs(60);
const NAMES: usize = 8;
const NOT_OURS: &str = "Bob did not open this, so he cannot close it.";
const NOT_STARTED: &str = "The PC could not start this program.";

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Program {
    /// Windows: the AppID. Linux: the path of the .desktop file.
    pub id: String,
    pub name: String,
    /// What else it is called: "Web Browser", "calculator".
    words: String,
    /// A terminal, an installer and the like: with it the whole PC can be changed.
    pub system: bool,
}
impl Program {
    fn new(id: &str, name: &str, words: &str, terminal: bool) -> Self {
        Program { id: id.into(), name: name.trim().into(), words: words.into(), system: terminal || system_tool(name, id) }
    }
}
fn system_tool(name: &str, id: &str) -> bool {
    let (name, id) = (name.to_lowercase(), id.to_lowercase());
    ["command prompt", "powershell", "terminal", "konsole", "registry", "disk management", "partition", "task scheduler", "services", "group policy", "computer management",
        "installer", "setup"].iter().any(|word| name.contains(word))
        // Windows names them in its own language, but not their numbers.
        || cfg!(windows) && ["cmd.exe", "powershell", "pwsh", "windowsterminal", "regedit", "mmc.exe", ".msc"].iter().any(|word| id.contains(word))
}
fn uninstaller(name: &str) -> bool { let name = name.to_lowercase(); name.contains("uninstall") || name.contains("deinstall") }

/// Small letters, and one space between words. Letters of every language stay.
fn words(text: &str) -> Vec<String> {
    text.to_lowercase().split(|c: char| c.is_ascii() && !c.is_ascii_alphanumeric() || c.is_whitespace()).filter(|w| !w.is_empty()).map(String::from).collect()
}
/// The same program from two sources counts once; the first source wins.
fn one_each(found: Vec<&Program>) -> Vec<&Program> {
    let mut seen = std::collections::HashSet::new();
    found.into_iter().filter(|p| seen.insert(words(&p.name))).collect()
}
/// The one program this name means, or why not and which names come near.
fn pick(all: &[Program], asked: &str) -> Result<Program, Value> {
    let asked = words(asked);
    let has = |inside: &[String], all: &[String]| !all.is_empty() && all.iter().all(|w| inside.contains(w));
    let tell = |code: &str, reason: &str, near: Vec<&Program>| json!({"code": code, "reason": reason,
        "names": near.iter().take(NAMES).map(|p| p.name.chars().take(80).collect::<String>()).collect::<Vec<_>>()});
    let exact = |p: &&Program| words(&p.name) == asked;
    let by_name = |p: &&Program| has(&words(&p.name), &asked);
    let by_kind = |p: &&Program| has(&words(&p.words), &asked);
    for rule in [&exact as &dyn Fn(&&Program) -> bool, &by_name, &by_kind] {
        match &one_each(all.iter().filter(|p| rule(p)).collect())[..] {
            [] => {}
            [one] => return Ok((*one).clone()),
            several => return Err(tell("app_unsure", "Several programs fit. Ask which one.", several.to_vec())),
        }
    }
    let near = one_each(all.iter().filter(|p| { let name = words(&p.name); has(&asked, &name) || asked.iter().any(|a| a.len() > 2 && name.iter().any(|n| n.contains(a.as_str()))) }).collect());
    Err(tell("app_not_found", "No program with this name was found.", near))
}
/// Looked up again after a minute: a new program is found, and a question is quick.
pub(crate) fn find(asked: &str) -> Result<Program, Value> {
    static KNOWN: Mutex<Option<(Instant, Vec<Program>)>> = Mutex::new(None);
    let mut known = KNOWN.lock().unwrap_or_else(|e| e.into_inner());
    #[cfg(test)]
    let installed = tests::sample;
    if known.as_ref().is_none_or(|(at, _)| at.elapsed() > KNOWN_FOR) { *known = Some((Instant::now(), installed())); }
    pick(known.as_ref().map_or(&[], |(_, all)| all), asked)
}

/// `args["found"]` is the program the person was shown.
pub(crate) fn step(r: &Request, args: &Value, cancel: &AtomicBool) -> Value {
    let failed = |code: &str, reason: &str| json!({"status": "failed", "code": code, "reason": reason});
    if cancel.load(Ordering::SeqCst) { return json!({"status": "stopped", "reason": "Task stopped before dispatch"}); }
    let (id, name, state) = match args["action"].as_str() {
        Some("open") => {
            let (Some(program), Some(name)) = (args["found"]["id"].as_str(), args["found"]["name"].as_str()) else { return failed("app_not_found", "No program with this name was found.") };
            let id = r.id.chars().take(8).collect::<String>();
            match open(&id, program, name, cancel) { Ok(state) => (id, name.to_owned(), state), Err(()) => return failed("app_not_started", NOT_STARTED) }
        }
        Some("close") => {
            let id = args["id"].as_str().unwrap_or("");
            match close(id, cancel) { Some((name, state)) => (id.to_owned(), name, state), None => return failed("app_not_ours", NOT_OURS) }
        }
        _ => return json!({"status": "failed", "reason": "Choose open or close."}),
    };
    let detail = match state {
        "open" => format!("{name} is open."),
        "front" => format!("{name} was already open and is in front now."),
        "closed" => format!("{name} is closed."),
        "asks" => format!("{name} is still open. It may be asking about unsaved work."),
        _ => format!("{name} was started. Bob has not seen its window."),
    };
    json!({"status": "done", "id": id, "name": name, "state": state, "detail": detail})
}

#[cfg(not(windows))]
fn open(_id: &str, program: &str, _name: &str, _cancel: &AtomicBool) -> Result<&'static str, ()> {
    crate::pc_execute::hand_over("gio", &["launch", program]).map(|_| "started").map_err(|_| ())
}
#[cfg(not(windows))]
fn close(_id: &str, _cancel: &AtomicBool) -> Option<(String, &'static str)> { None }

/// The programs of the start menu. An entry in the person's own folder wins over the system's.
#[cfg(not(windows))]
fn installed() -> Vec<Program> {
    let home = crate::pc_link::home();
    let variable = |name: &str| std::env::var(name).ok().filter(|v| !v.is_empty());
    let package = variable("APPDIR");
    let mut places = vec![variable("XDG_DATA_HOME").map(Into::into).unwrap_or_else(|| home.join(".local/share"))];
    places.extend(variable("XDG_DATA_DIRS").unwrap_or_else(|| "/usr/local/share:/usr/share".into()).split(':')
        .filter(|p| p.starts_with('/') && package.as_ref().is_none_or(|package| !p.starts_with(package.as_str()))).map(Into::into));
    places.extend([home.join(".local/share/flatpak/exports/share"), "/var/lib/flatpak/exports/share".into(), "/var/lib/snapd/desktop".into()]);
    installed_in(&places)
}
#[cfg(not(windows))]
fn installed_in(places: &[std::path::PathBuf]) -> Vec<Program> {
    let mut seen = std::collections::HashSet::new();
    let mut found = vec![];
    for place in places {
        let root = place.join("applications");
        let mut folders = vec![(root.clone(), 0)];
        while let Some((folder, depth)) = folders.pop() {
            let mut entries: Vec<_> = std::fs::read_dir(&folder).into_iter().flatten().flatten().map(|e| e.path()).collect();
            entries.sort();
            for path in entries {
                if path.is_dir() { if depth < 3 { folders.push((path, depth + 1)); } continue; }
                if path.extension().is_none_or(|e| e != "desktop") || !seen.insert(path.strip_prefix(&root).unwrap_or(&path).to_path_buf()) { continue; }
                let entry = std::fs::metadata(&path).ok().filter(|m| m.is_file() && m.len() < 1024 * 1024).and_then(|_| std::fs::read(&path).ok());
                if let Some(program) = entry.and_then(|text| desktop_entry(path.to_str()?, &String::from_utf8_lossy(&text))) { found.push(program); }
            }
        }
    }
    found
}
#[cfg(not(windows))]
fn desktop_entry(path: &str, text: &str) -> Option<Program> {
    let fields: std::collections::HashMap<&str, &str> = text.lines().map(str::trim).skip_while(|l| *l != "[Desktop Entry]").skip(1).take_while(|l| !l.starts_with('['))
        .filter_map(|l| l.split_once('=')).map(|(key, value)| (key.trim(), value.trim())).collect();
    let is = |key: &str| fields.get(key).is_some_and(|v| v.eq_ignore_ascii_case("true"));
    let name = fields.get("Name").filter(|n| !n.is_empty())?;
    if fields.get("Type") != Some(&"Application") || is("Hidden") || is("NoDisplay") || is("Terminal") || uninstaller(name) { return None; }
    let part = |key: &str| fields.get(key).copied().unwrap_or("");
    let terminal = part("Categories").split(';').any(|c| c == "TerminalEmulator");
    Some(Program::new(path, name, &format!("{} {}", part("GenericName"), part("Keywords")), terminal))
}

#[cfg(windows)]
use windows::{close, installed, open};
#[cfg(windows)]
mod windows {
    use super::*;
    use std::{collections::HashMap, io::Read, os::windows::process::CommandExt, process::{Command, Stdio}};
    use windows_sys::Win32::{Foundation::*, System::{Com::*, Threading::*}, UI::{Shell::ShellExecuteW, WindowsAndMessaging::*}};

    #[derive(Clone)]
    struct Seen { window: isize, process: u32, began: u64, title: String, program: String }
    /// What Bob opened in this run of the app, by the number he was given for it.
    static OPENED: Mutex<Option<HashMap<String, (String, Vec<Seen>)>>> = Mutex::new(None);

    pub(super) fn installed() -> Vec<Program> {
        let text = start_menu().unwrap_or_default();
        let rows: Value = serde_json::from_str(text.trim_start_matches('\u{feff}').trim()).unwrap_or(Value::Null);
        // One program alone comes without a list around it.
        let rows = match rows { Value::Array(rows) => rows, one => vec![one] };
        rows.iter().filter_map(|row| Some((row["Name"].as_str()?, row["AppID"].as_str()?)))
            .filter(|(name, id)| { let id = id.to_lowercase(); !name.trim().is_empty() && !uninstaller(name) && !uninstaller(&id) && !id.contains("://")
                && ![".txt", ".html", ".htm", ".pdf", ".chm", ".url", ".rtf"].iter().any(|end| id.ends_with(end)) })
            .map(|(name, id)| Program::new(id, name, "", false)).collect()
    }
    fn start_menu() -> Option<String> {
        const NO_WINDOW: u32 = 0x0800_0000;
        let powershell = std::path::Path::new(&std::env::var_os("SystemRoot")?).join(r"System32\WindowsPowerShell\v1.0\powershell.exe");
        let mut child = Command::new(powershell).args(["-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"])
            .creation_flags(NO_WINDOW).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().ok()?;
        let mut pipe = child.stdout.take()?;
        let said = std::thread::spawn(move || { let mut text = vec![]; let _ = pipe.read_to_end(&mut text); String::from_utf8_lossy(&text).into_owned() });
        let until = Instant::now() + Duration::from_secs(20);
        while let Ok(None) = child.try_wait() {
            if Instant::now() > until { let _ = child.kill(); let _ = child.wait(); return None; }
            std::thread::sleep(Duration::from_millis(30));
        }
        said.join().ok()
    }
    fn wide(text: &str) -> Vec<u16> { text.encode_utf16().chain(Some(0)).collect() }

    /// Windows with a title that a person can see.
    fn visible() -> Vec<Seen> {
        unsafe extern "system" fn each(window: HWND, all: LPARAM) -> windows_sys::core::BOOL {
            unsafe { (*(all as *mut Vec<HWND>)).push(window); }
            1
        }
        let mut all: Vec<HWND> = vec![];
        unsafe { EnumWindows(Some(each), &mut all as *mut Vec<HWND> as LPARAM); }
        all.into_iter().filter_map(seen).collect()
    }
    fn seen(window: HWND) -> Option<Seen> {
        if unsafe { IsWindowVisible(window) } == 0 { return None; }
        let mut title = [0u16; 512];
        let length = unsafe { GetWindowTextW(window, title.as_mut_ptr(), title.len() as i32) };
        if length <= 0 { return None; }
        let mut process = 0;
        unsafe { GetWindowThreadProcessId(window, &mut process); }
        let (began, program) = process_of(process)?;
        Some(Seen { window: window as isize, process, began, title: String::from_utf16_lossy(&title[..length as usize]), program })
    }
    /// When a process began and the name of its program. The number of a process is used again later, with its beginning it is not.
    fn process_of(process: u32) -> Option<(u64, String)> {
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, process);
            if handle.is_null() { return None; }
            let (mut began, mut other) = (FILETIME::default(), [FILETIME::default(); 3]);
            let [exit, kernel, user] = &mut other;
            let known = GetProcessTimes(handle, &mut began, exit, kernel, user) != 0;
            let (mut path, mut length) = ([0u16; 1024], 1024u32);
            let named = QueryFullProcessImageNameW(handle, 0, path.as_mut_ptr(), &mut length) != 0;
            CloseHandle(handle);
            let path = String::from_utf16_lossy(&path[..if named { length as usize } else { 0 }]).to_lowercase();
            let file = path.rsplit('\\').next().unwrap_or("");
            known.then(|| ((began.dwHighDateTime as u64) << 32 | began.dwLowDateTime as u64, file.strip_suffix(".exe").unwrap_or(file).to_owned()))
        }
    }
    /// The window belongs to this program, and is not one that came up by chance meanwhile.
    fn fits(window: &Seen, program: &str, name: &str) -> bool {
        let title = words(&window.title);
        words(name).iter().any(|w| w.chars().count() > 2 && (title.contains(w) || window.program.contains(w.as_str())))
            || !window.program.is_empty() && program.to_lowercase().contains(&format!("{}.exe", window.program))
    }
    pub(super) fn open(id: &str, program: &str, name: &str, cancel: &AtomicBool) -> Result<&'static str, ()> {
        let before: Vec<isize> = visible().iter().map(|w| w.window).collect();
        let target = wide(&format!(r"shell:AppsFolder\{program}"));
        let started = std::thread::spawn(move || unsafe {
            // The shell wants a thread of its own kind.
            let begun = CoInitializeEx(std::ptr::null(), (COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) as u32) >= 0;
            let code = ShellExecuteW(std::ptr::null_mut(), windows_sys::core::w!("open"), target.as_ptr(), std::ptr::null(), std::ptr::null(), SW_SHOWNORMAL) as usize;
            if begun { CoUninitialize(); }
            code > 32
        }).join().unwrap_or(false);
        if !started { return Err(()); }
        let (began, mut found, mut state) = (Instant::now(), vec![], "started");
        let mut until = began + Duration::from_secs(10);
        while Instant::now() < until && !cancel.load(Ordering::SeqCst) {
            std::thread::sleep(Duration::from_millis(250));
            let now: Vec<Seen> = visible().into_iter().filter(|w| fits(w, program, name)).collect();
            let new: Vec<Seen> = now.iter().filter(|w| !before.contains(&w.window)).cloned().collect();
            if !new.is_empty() {
                // A start picture often goes and the real window comes.
                if found.is_empty() { until = until.min(Instant::now() + Duration::from_secs(2)); }
                found = new;
                state = "open";
            } else if found.is_empty() && began.elapsed() > Duration::from_secs(3) {
                let front = unsafe { GetForegroundWindow() } as isize;
                if now.iter().any(|w| w.window == front) { state = "front"; break; }
            }
        }
        if let Ok(mut all) = OPENED.lock() { all.get_or_insert_default().insert(id.into(), (name.into(), found)); }
        Ok(state)
    }
    /// Ask the windows Bob opened to close, as the X does. A program is never ended.
    pub(super) fn close(id: &str, cancel: &AtomicBool) -> Option<(String, &'static str)> {
        let (name, windows) = OPENED.lock().ok()?.as_ref()?.get(id).cloned().filter(|(_, windows)| !windows.is_empty())?;
        let open = || windows.iter().filter(|w| seen(w.window as HWND).is_some_and(|now| now.process == w.process && now.began == w.began)).collect::<Vec<_>>();
        for w in open() { unsafe { PostMessageW(w.window as HWND, WM_CLOSE, 0, 0); } }
        let until = Instant::now() + Duration::from_secs(5);
        while !open().is_empty() {
            if Instant::now() > until || cancel.load(Ordering::SeqCst) { return Some((name, "asks")); }
            std::thread::sleep(Duration::from_millis(100));
        }
        if let Ok(mut all) = OPENED.lock() { if let Some(all) = all.as_mut() { all.remove(id); } }
        Some((name, "closed"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    /// What every other test finds installed.
    pub(super) fn sample() -> Vec<Program> { list(&[("Spotify", "Music"), ("Terminal", ""), ("Paint", "Drawing"), ("Paint Pro", "Drawing")]) }
    #[test]
    fn the_programs_of_this_pc_can_be_read() { assert!(installed().iter().all(|p| !p.name.is_empty() && !p.id.is_empty() && !uninstaller(&p.name))); }
    fn list(names: &[(&str, &str)]) -> Vec<Program> { names.iter().enumerate().map(|(n, (name, words))| Program::new(&n.to_string(), name, words, false)).collect() }

    #[test]
    fn a_name_opens_only_the_one_program_it_means() {
        let all = list(&[("Spotify", "Music"), ("Visual Studio Code", "Text Editor"), ("Code Notes", ""), ("KCalc", "Scientific Calculator"), ("Firefox", "Web Browser"), ("Firefox", "Web Browser"),
            ("Helium", "Web Browser"), ("LibreOffice Writer", "Word Processor"), ("LibreOffice Calc", "Spreadsheet"), ("Fotos ansehen é", ""), ("โน้ต", "")]);
        let name = |asked: &str| pick(&all, asked).map(|p| p.name).map_err(|e| (e["code"].as_str().unwrap().to_owned(), e["names"].as_array().unwrap().iter().map(|n| n.as_str().unwrap().to_owned()).collect::<Vec<_>>()));
        for (asked, expected) in [("spotify", "Spotify"), ("  SPOTIFY ", "Spotify"), ("visual studio", "Visual Studio Code"), ("Firefox", "Firefox"), ("writer", "LibreOffice Writer"), ("calculator", "KCalc"),
            ("libreoffice-calc", "LibreOffice Calc"), ("ansehen É", "Fotos ansehen é"), ("โน้ต", "โน้ต")] {
            assert_eq!(name(asked).as_deref(), Ok(expected), "{asked}");
        }
        assert_eq!(name("code"), Err(("app_unsure".into(), vec!["Visual Studio Code".into(), "Code Notes".into()])));
        assert_eq!(name("web browser"), Err(("app_unsure".into(), vec!["Firefox".into(), "Helium".into()])));
        assert_eq!(name("spot"), Err(("app_not_found".into(), vec!["Spotify".into()])), "half a word opens nothing");
        assert_eq!(name("Spotify Music Player"), Err(("app_not_found".into(), vec!["Spotify".into()])));
        for nothing in ["", "  ", "!!", "photoshop"] { assert_eq!(name(nothing), Err(("app_not_found".into(), vec![])), "{nothing}"); }
        let many = list(&(0..30).map(|_| ("x", "")).collect::<Vec<_>>());
        assert!(pick(&many, "x").is_ok());
        let many: Vec<Program> = (0..30).map(|n| Program::new("", &format!("Game {n}"), "", false)).collect();
        assert_eq!(pick(&many, "game").unwrap_err()["names"].as_array().unwrap().len(), NAMES);
    }
    #[test]
    fn system_tools_are_known_by_their_name() {
        for name in ["Command Prompt", "Windows PowerShell", "Terminal", "Konsole", "Registry Editor", "Disk Management", "KDE Partition Manager", "Task Scheduler", "Services", "Local Group Policy Editor",
            "Computer Management", "Steam Installer", "Printer Setup"] { assert!(Program::new("x", name, "", false).system, "{name}"); }
        for name in ["Spotify", "Notepad", "Files", "Photos", "Firefox"] { assert!(!Program::new("x", name, "", false).system, "{name}"); }
    }
    #[cfg(not(windows))]
    #[test]
    fn start_menu_entries_are_read_and_hidden_ones_left_out() {
        let base = std::env::temp_dir().join(format!("bob-apps-{}", uuid::Uuid::new_v4()));
        let (own, system) = (base.join("own"), base.join("system"));
        for folder in [&own, &system] { std::fs::create_dir_all(folder.join("applications/more")).unwrap(); }
        let write = |place: &std::path::Path, file: &str, text: &str| std::fs::write(place.join("applications").join(file), text).unwrap();
        write(&system, "a.desktop", "# note\n[Desktop Entry]\nType=Application\nName = Good One\nName[de]=Gut\nGenericName=Drawing\nKeywords=paint;color;\nExec=x\n[Desktop Action new]\nName=Other\nHidden=true\n");
        write(&system, "more/b.desktop", "[Desktop Entry]\nType=Application\nName=Deep\nCategories=System;TerminalEmulator;\n");
        write(&system, "c.desktop", "[Desktop Entry]\nType=Application\nName=Gone\n");
        write(&own, "c.desktop", "[Desktop Entry]\nType=Application\nName=Gone\nHidden=true\n");
        write(&own, "a.desktop", "[Desktop Entry]\nType=Application\nName=Good One\nComment=mine\n");
        for (file, more) in [("d", "NoDisplay=true"), ("e", "Terminal=true"), ("f", "Hidden=true")] { write(&own, &format!("{file}.desktop"), &format!("[Desktop Entry]\nType=Application\nName=No {file}\n{more}\n")); }
        write(&own, "g.desktop", "[Desktop Entry]\nType=Link\nName=No g\n");
        write(&own, "h.desktop", "[Desktop Entry]\nType=Application\nName=Uninstall Game\n");
        write(&own, "i.desktop", "no entry at all");
        let found = installed_in(&[own.clone(), system]);
        assert_eq!(found.iter().map(|p| (p.name.as_str(), p.system)).collect::<Vec<_>>(), [("Good One", false), ("Deep", true)]);
        assert!(found[0].id.starts_with(own.to_str().unwrap()), "the person's own entry wins");
        std::fs::remove_dir_all(base).unwrap();
    }
    fn request(args: Value) -> Request {
        serde_json::from_value(json!({"id": "a".repeat(32), "task_id": "b".repeat(32), "operation": "pc.app", "args": args, "args_sha256": "", "expires_at": 0.0, "lane": "", "owner": "", "agent": "",
            "principal": "", "conversation_id": "", "credential_epoch": 0})).unwrap()
    }
    /// BOB_TRIAL_PROGRAM="KCalc" on a virtual screen: it opens, and neither the end of the step nor Stop ends it.
    #[test]
    #[ignore = "opens a real program"]
    fn a_real_program_opens_and_stays() {
        let found = pick(&installed(), &std::env::var("BOB_TRIAL_PROGRAM").unwrap()).unwrap();
        println!("{found:?}");
        let args = json!({"action": "open", "name": found.name, "found": {"id": found.id, "name": found.name}});
        println!("{}", step(&request(args.clone()), &args, &AtomicBool::new(false)));
        crate::pc_execute::stop_left(None);
        std::thread::sleep(Duration::from_secs(3));
        if cfg!(windows) { println!("{}", step(&request(json!({})), &json!({"action": "close", "id": "aaaaaaaa"}), &AtomicBool::new(false))); }
    }
    #[cfg(not(windows))]
    #[test]
    fn what_is_missing_does_not_start_and_nothing_foreign_is_closed() {
        let r = request(json!({}));
        let go = |args: Value| step(&r, &args, &AtomicBool::new(false));
        let gone = go(json!({"action": "open", "name": "x", "found": {"id": "/nowhere/x.desktop", "name": "X"}}));
        assert_eq!((gone["status"].as_str(), gone["code"].as_str()), (Some("failed"), Some("app_not_started")), "{gone}");
        assert_eq!(go(json!({"action": "close", "id": "12345678"}))["code"], "app_not_ours");
        assert_eq!(step(&r, &json!({"action": "open"}), &AtomicBool::new(true))["status"], "stopped");
    }
}
