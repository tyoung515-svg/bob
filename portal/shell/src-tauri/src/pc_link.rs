//! Bob works on this PC over a server connection. The owner switches it on here, once.
//! This PC decides every step from its own saved settings and runs it; Bob on the server only
//! asks. `judge` is the whole rule: where, in which mode, and what stays asked.
use crate::{pc::{Host, Request}, pc_policy, pc_screen, portal::PortalState};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque},
    fs,
    path::{Path, PathBuf},
    sync::{atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering}, Arc, Mutex, OnceLock},
    time::Duration,
};

const WINDOWS: bool = cfg!(windows);
const WORKERS: usize = 6;
const ALLOWED_FOLDERS: usize = 50;
const UNDO_BYTES: u64 = 4 * 1024 * 1024;
const UNDO_DAYS: u64 = 14;
const OUTPUT_DAYS: u64 = 7;
const RULES_BYTES: usize = 16 * 1024;
const HOLDS: usize = 200;

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum LinkMode { Ask, Auto, Yolo }

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct Folder { pub path: PathBuf, pub added_from: String, pub at: u64 }

/// Saved in pc-settings.json on this PC only. Yolo is never saved, so closing the app ends it.
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct Saved {
    pub on: bool,
    pub pc: String,
    pub connection: Value,
    pub lane: String,
    pub owner: String,
    pub start_folder: PathBuf,
    #[serde(default)]
    pub folders: Vec<Folder>,
    pub mode: LinkMode,
    #[serde(default)]
    pub paused_by: Option<String>,
    /// Stop: by chat ("" is every chat) the moment it was pressed. A reply that began before it
    /// cannot go on here, also with a new task, and also after a restart; what the owner writes
    /// afterwards can.
    #[serde(default)]
    pub holds: BTreeMap<String, f64>,
    /// "Go on": every Stop up to this moment is over.
    #[serde(default)]
    pub released: f64,
    /// Work ended here that Bob has not confirmed yet. It is told with every check until he does.
    #[serde(default)]
    pub ends: BTreeSet<String>,
    /// Switched off, and Bob does not know it yet.
    #[serde(default)]
    pub off_untold: bool,
    /// How far Bob's clock is ahead of this one, so that a Stop right after a start has the right time.
    #[serde(default)]
    pub clock_ms: i64,
}
impl Saved {
    fn hold(&mut self, chat: &str, at: f64) {
        self.holds.insert(chat.into(), at);
        self.thin_holds();
    }
    /// A Stop everywhere covers the older ones; very many old ones become one everywhere.
    fn thin_holds(&mut self) {
        while self.holds.len() > HOLDS {
            let Some((chat, at)) = self.holds.iter().filter(|(chat, _)| !chat.is_empty()).min_by(|a, b| a.1.total_cmp(b.1)).map(|(c, a)| (c.clone(), *a)) else { break };
            self.holds.remove(&chat);
            let everywhere = self.holds.entry(String::new()).or_insert(at);
            *everywhere = everywhere.max(at);
        }
        let everywhere = self.holds.get("").copied().unwrap_or(0.0);
        self.holds.retain(|chat, at| chat.is_empty() || *at > everywhere);
    }
    /// A clock that was wrong when Stop was pressed: no Stop is later than now, or nobody could end it.
    fn not_later_than(&mut self, now: f64) {
        for at in self.holds.values_mut().chain([&mut self.released]) { *at = at.min(now); }
    }
    /// "Go on" ends every Stop that is stored, whatever its time.
    fn go_on(&mut self, now: f64) {
        self.paused_by = None;
        self.released = self.holds.values().fold(now.max(self.released), |latest, at| latest.max(*at));
        self.holds.clear();
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Yolo { pub from: Option<String>, pub decision: Option<String> }

/// A folder allowed for one chat. `phone`: the request that a phone answered, if one did.
#[derive(Clone, Debug, PartialEq)]
pub struct ChatFolder { pub path: PathBuf, pub phone: Option<String> }

/// The running side. Lives in the PC state, so one lock covers rules, requests and receipts.
#[derive(Clone, Debug)]
pub struct Live {
    pub saved: Saved,
    pub yolo: Option<Yolo>,
    pub chat_folders: HashMap<String, Vec<ChatFolder>>,
    /// When the owner wrote the message a step belongs to, by request. Bob on the server says it.
    pub turns: HashMap<String, f64>,
    /// Each step is judged once for showing it; it is judged again when it is about to run.
    seen: Arc<Mutex<HashMap<String, (String, Verdict)>>>,
    pub epoch: Option<i64>,
    pub home: PathBuf,
    /// (state, sentence) for the settings screen.
    pub state: (&'static str, String),
    /// Which rules a chat got for which project: the file and its words, as a checksum.
    instructed: HashMap<(String, PathBuf), Option<(String, String)>>,
    /// The results and undone changes of earlier runs were looked through.
    looked_back: bool,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Ask {
    pub reason: &'static str,
    pub path: Option<PathBuf>,
    pub folder: Option<PathBuf>,
    pub note: Option<String>,
}
#[derive(Clone, Debug)]
pub struct Verdict {
    pub ask: Option<Ask>,
    pub root: PathBuf,
    /// The arguments with the real, absolute path. Used to run, never sent anywhere.
    pub args: Value,
    pub error: Option<String>,
    /// What the answer says beside the error: its code, names that fit.
    pub more: Value,
}

pub fn plain(path: &Path) -> String {
    let value = path.to_string_lossy();
    value.strip_prefix(r"\\?\").unwrap_or(&value).to_owned()
}
/// A path or note for the eye: control characters and marks that turn the text around are written out.
pub(crate) fn shown(text: &str) -> String {
    text.chars().map(|c| if c.is_control() || matches!(c, '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2060}'..='\u{2069}' | '\u{feff}') { format!("\\u{{{:x}}}", c as u32) } else { c.to_string() }).collect()
}
fn shown_ask(ask: &Ask) -> Value {
    json!({"reason": ask.reason, "path": ask.path.as_deref().map(|p| shown(&plain(p))), "folder": ask.folder.as_deref().map(|p| shown(&plain(p))), "note": ask.note})
}
pub fn home() -> PathBuf {
    std::env::var_os(if WINDOWS { "USERPROFILE" } else { "HOME" }).map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/"))
}
/// The real place of a path given by an agent or the owner.
pub fn resolve(raw: &str, start: &Path, home: &Path) -> Result<PathBuf, String> {
    if !WINDOWS { return pc_policy::real_path(raw, start, home); }
    // Without the "\\?\" of a resolved folder, which checked_path refuses.
    let home = PathBuf::from(plain(home));
    let full = match raw.strip_prefix('~') {
        Some("") => home.clone(),
        Some(rest) if rest.starts_with(['/', '\\']) => home.join(&rest[1..]),
        _ => PathBuf::from(plain(start)).join(raw),
    };
    let mut clean = PathBuf::new();
    for part in full.components() {
        match part {
            std::path::Component::ParentDir => { clean.pop(); }
            std::path::Component::CurDir => {}
            part => clean.push(part),
        }
    }
    pc_policy::checked_path(&clean.to_string_lossy())
}
/// The folder an answer "always for this folder" would add: the project the path belongs to, else
/// the folder itself. Never a drive, the home folder or anything above it.
fn offer(path: &Path, home: &Path) -> Option<PathBuf> {
    let direct = if path.is_dir() { path } else { path.ancestors().skip(1).find(|p| p.is_dir())? };
    let usable = |p: &Path| p.parent().is_some_and(|up| up.parent().is_some() || WINDOWS) && !home.starts_with(p)
        && !pc_policy::secret_store(&format!("/{}/", plain(p).replace('\\', "/").to_lowercase()));
    let project = direct.ancestors().take_while(|p| usable(p)).find(|p| p.join(".git").exists());
    project.or(Some(direct)).filter(|p| usable(p)).map(Path::to_path_buf)
}

impl Live {
    pub fn mode(&self) -> LinkMode {
        if self.yolo.is_some() { LinkMode::Yolo } else { self.saved.mode }
    }
    pub fn allowed(&self, conversation: &str) -> Vec<PathBuf> {
        std::iter::once(&self.saved.start_folder).chain(self.saved.folders.iter().map(|f| &f.path))
            .chain(self.chat_folders.get(conversation).into_iter().flatten().map(|f| &f.path)).cloned().collect()
    }
    fn held(&self, r: &Request) -> bool {
        let began = self.turns.get(&r.id).copied().unwrap_or(0.0);
        ["", r.conversation_id.as_str()].iter().filter_map(|chat| self.saved.holds.get(*chat)).any(|stopped| began <= *stopped)
    }
    /// The verdict as it was shown, or a first one. A changed mode, folder list or Stop makes a new one.
    pub fn verdict(&self, r: &Request) -> Verdict {
        let rules = format!("{:?}", (self.mode(), &self.saved.start_folder, self.allowed(&r.conversation_id), self.held(r), &r.args_sha256));
        if let Some((_, known)) = self.seen.lock().ok().and_then(|seen| seen.get(&r.id).filter(|(kept, _)| *kept == rules).cloned()) { return known; }
        let verdict = self.judge(r);
        self.remember(r, rules, &verdict);
        verdict
    }
    /// What was shown is no longer true: the next look shows this one.
    fn show_again(&self, r: &Request, verdict: &Verdict) {
        let rules = self.seen.lock().ok().and_then(|seen| seen.get(&r.id).map(|(rules, _)| rules.clone())).unwrap_or_default();
        self.remember(r, rules, verdict);
    }
    fn remember(&self, r: &Request, rules: String, verdict: &Verdict) {
        if let Ok(mut seen) = self.seen.lock() {
            if seen.len() > 1000 { seen.clear(); }
            seen.insert(r.id.clone(), (rules, verdict.clone()));
        }
    }
    fn running(&self) -> bool { self.saved.on && self.saved.paused_by.is_none() }
    /// This request is for this PC's owner, and nothing has to be asked.
    pub fn free(&self, r: &Request) -> bool {
        self.running() && self.mine(r) && self.verdict(r).ask.is_none()
    }
    fn mine(&self, r: &Request) -> bool { r.lane == self.saved.lane && r.owner == self.saved.owner }
    /// A phone may answer what the settings ask, never the short list, the stores or another agent.
    pub fn phone_may(&self, r: &Request) -> Result<PathBuf, String> {
        let verdict = self.verdict(r);
        if !self.running() || !self.mine(r) { return Err("Work on this PC is switched off or paused.".into()); }
        match verdict.ask {
            Some(ask) if !matches!(ask.reason, "outside" | "change") => Err(ask.note.unwrap_or_else(|| "This is decided on the PC itself.".into())),
            _ => Ok(verdict.root),
        }
    }

    /// May this step run now, must the owner be asked, and where does it act.
    pub fn judge(&self, r: &Request) -> Verdict {
        let (mut verdict, unread) = pc_screen::limited(|| self.look(r));
        if unread {
            verdict.ask = Some(Ask { reason: "protected", note: Some("This command is too long, or names too many files, to be checked. Read it before you allow it.".into()), ..Ask::default() });
        } else if verdict.ask.is_none() && verdict.error.is_none() && self.held(r) {
            verdict.ask = Some(Ask { reason: "change", note: Some("You pressed Stop, so the rest of this reply does not run by itself.".into()), ..Ask::default() });
        }
        verdict
    }
    fn look(&self, r: &Request) -> Verdict {
        let start = &self.saved.start_folder;
        let mut verdict = Verdict { ask: None, root: start.clone(), args: r.args.clone(), error: None, more: Value::Null };
        let ask = |reason, path: Option<&Path>, note: Option<&str>| Some(Ask { reason, path: path.map(Path::to_path_buf), folder: None, note: note.map(String::from) });
        let mode = self.mode();
        let own = r.principal == r.owner;
        let stranger = "This does not come from one of your own agents, so it is asked every time.";
        let op = r.operation.as_str();
        if matches!(op, "pc.info" | "pc.local") {
            verdict.root = PathBuf::new();
            let reads = op == "pc.info" || crate::local_pc::is_read(&r.args);
            verdict.ask = if !own { ask("protected", None, Some(stranger)) }
                else if mode == LinkMode::Yolo || reads { None }
                else if mode == LinkMode::Ask || pc_policy::protected(op, &r.args, None).is_some() { ask("change", None, None) }
                else { None };
            return verdict;
        }
        if op == "pc.files" { self.look_files(r, own.then_some(()).ok_or(stranger), &mut verdict); return verdict; }
        if op == "pc.app" {
            if !own { verdict.ask = ask("protected", None, Some(stranger)); }
            else if r.args["action"] == "open" {
                match crate::pc_apps::find(r.args["name"].as_str().unwrap_or("")) {
                    Ok(found) => {
                        verdict.args["found"] = json!({"id": found.id, "name": found.name});
                        let what = format!("Open {}?", shown(&found.name));
                        if found.system && mode != LinkMode::Yolo { verdict.ask = ask("change", None, Some(&format!("{what} It is a system tool: with it a lot on this PC can be changed."))); }
                        else if mode == LinkMode::Ask { verdict.ask = ask("change", None, Some(&what)); }
                    }
                    Err(why) => { verdict.error = why["reason"].as_str().map(String::from); verdict.more = why; }
                }
            }
            return verdict;
        }
        let allowed = self.allowed(&r.conversation_id);
        let inside = |p: &Path| allowed.iter().any(|root| pc_policy::in_root(p, root));
        let key = match op { "pc.run" => "cwd", "pc.window" => "page", _ => "path" };
        let raw = r.args[key].as_str().unwrap_or("");
        let web = matches!(op, "pc.open" | "pc.window") && raw.split_once("://").is_some_and(|(kind, _)| ["https", "http"].iter().any(|web| kind.eq_ignore_ascii_case(web)));
        if op == "pc.window" && (r.args["action"] == "close" || raw.starts_with("app:") || raw.starts_with("project:")) {
            // Bob's own pages, which run closed in.
            if !own { verdict.ask = ask("protected", None, Some(stranger)); }
            return verdict;
        }
        let path = if web { start.clone() } else {
            match resolve(raw, start, &self.home) {
                Ok(path) => path,
                Err(why) => { verdict.error = Some(why); return verdict; }
            }
        };
        verdict.args[key] = if web { json!(raw.split_once("://").map(|(kind, rest)| format!("{}://{rest}", kind.to_lowercase()))) } else { json!(plain(&path)) };
        // The short list and the stores come first, in every mode. The path is judged as written and as it really is.
        let hard = pc_policy::hard(op, &r.args, &path, &self.home, WINDOWS)
            .or_else(|| (!web).then(|| pc_policy::hard("pc.read", &json!({"path": plain(&path)}), &path, &self.home, WINDOWS)).flatten())
            .filter(|_| !(op == "pc.read" && self.own_output(r, &path)));
        if let Some((kind, note)) = hard {
            verdict.root = self.root_for(&path);
            verdict.ask = ask(if kind == "system" { "system" } else { "protected" }, (!web && op != "pc.run").then_some(&path), Some(note));
            return verdict;
        }
        if own && op == "pc.read" && self.own_output(r, &path) {
            verdict.root = self.root_for(&path);
            return verdict;
        }
        let command = (op == "pc.run").then(|| {
            let words: Vec<&str> = r.args["argv"].as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
            if words.len() == 2 && words[0].starts_with(['-', '/']) { words[1].to_owned() } else { words.join(" ") }
        });
        verdict.root = allowed.iter().find(|root| pc_policy::in_root(&path, root)).cloned().unwrap_or_else(|| self.root_for(&path));
        if !own {
            verdict.ask = ask("protected", (!web).then_some(&path), Some(stranger));
            return verdict;
        }
        if let Some(text) = command.as_deref().filter(|text| pc_screen::changes_bob(text)) {
            // For the whole family, so it is asked in every mode, and "once" is the only yes: no folder is offered.
            verdict.ask = ask("change", None, Some(&self.about_bob(text)));
            return verdict;
        }
        if op == "pc.window" && !web && !path.is_file() && (mode == LinkMode::Yolo || inside(&path)) { verdict.error = Some("This file is not there.".into()); return verdict; }
        if mode == LinkMode::Yolo { return verdict; }
        let mut places: Vec<PathBuf> = if web || inside(&path) { vec![] } else { vec![path.clone()] };
        if let Some(text) = command.as_deref() {
            let named = if WINDOWS {
                let plain_allowed: Vec<String> = allowed.iter().map(|p| plain(p)).collect();
                pc_screen::outside_windows(text, &plain(&path), &plain(&self.home), &plain_allowed).map(PathBuf::from).into_iter().collect()
            } else { pc_screen::outside_linux(text, &path, &self.home, &inside) };
            for place in named { if !places.contains(&place) { places.push(place); } }
        }
        let elsewhere = command.as_deref().filter(|_| !WINDOWS).and_then(|text| if pc_screen::admin(text) { Some("This command asks for administrator rights.") }
            else { pc_screen::reaches_out(text).then_some("This works outside the folder: on another computer, in a container, on a timer or on other programs.") });
        if let Some(place) = places.first().cloned() {
            // One folder may be allowed for good only when it covers everything the step names.
            let folder = offer(&place, &self.home).filter(|folder| elsewhere.is_none() && places.iter().all(|p| pc_policy::in_root(p, folder)));
            let more = (places.len() > 1).then(|| {
                let shown: Vec<String> = places[1..].iter().take(8).map(|p| shown(&plain(p))).collect();
                let rest = if places.len() >= pc_screen::PLACES { " and many more places".into() }
                    else if places.len() > 9 { format!(" and {} more places", places.len() - 9) } else { String::new() };
                format!("It also names {}{rest}.", shown.join(", "))
            });
            let note: Vec<String> = elsewhere.map(String::from).into_iter().chain(more).collect();
            verdict.ask = Some(Ask { reason: "outside", folder, path: Some(place), note: (!note.is_empty()).then(|| note.join(" ")) });
        } else if elsewhere.is_some() {
            verdict.ask = ask("outside", None, elsewhere);
        } else if mode == LinkMode::Ask && (matches!(op, "pc.run" | "pc.write" | "pc.edit" | "pc.open") || op == "pc.window" && web) {
            verdict.ask = ask("change", None, None);
        } else if op == "pc.open" && !web && pc_policy::runs(&path) {
            verdict.ask = ask("change", None, Some("This file is a program: opening it runs it."));
        } else if let Some(text) = &command {
            let note = if WINDOWS { pc_policy::protected(op, &r.args, Some(&path)) }
                else { pc_screen::bold_delete(text, &path, &self.home, &allowed).then_some("This deletes a whole folder, or a place only the running command knows.") };
            if note.is_some() { verdict.ask = ask("change", None, note); }
        }
        if verdict.ask.as_ref().is_some_and(|ask| ask.reason == "change") && matches!(op, "pc.write" | "pc.edit") {
            // Nobody is asked about a change that cannot be made: the agent hears why at once.
            if let Some(why) = crate::pc_execute::cannot_apply(op, &verdict.args) {
                verdict.ask = None;
                verdict.error = Some(why);
            }
        }
        verdict
    }
    /// Files to move, copy or delete: one question for the whole list. `own`: the agent is the owner's.
    fn look_files(&self, r: &Request, own: Result<(), &str>, verdict: &mut Verdict) {
        const MANY: usize = 20;
        let start = &self.saved.start_folder;
        let (allowed, mode) = (self.allowed(&r.conversation_id), self.mode());
        let inside = |p: &Path| allowed.iter().any(|root| pc_policy::in_root(p, root));
        let hard = |op: &str, p: &Path| pc_policy::hard(op, &json!({"path": plain(p)}), p, &self.home, WINDOWS).map(|(kind, note)| (kind, note, p.to_path_buf()));
        // What stands in a file is told only when Bob may read it: a file with keys is no list of files.
        let list = r.args["list"].as_str().and_then(|raw| resolve(raw, start, &self.home).ok());
        let kept = list.as_deref().is_some_and(|list| hard("pc.read", list).is_some());
        let mut plan = Err(crate::pc_files::Fault::list());
        if !kept { plan = crate::pc_files::look(&r.args, start, &self.home); }
        let plan = match plan {
            Ok(plan) => plan,
            Err(mut fault) => {
                if own.is_err() || mode != LinkMode::Yolo && list.is_some_and(|list| !inside(&list)) { fault.skipped.clear(); }
                verdict.more = fault.more();
                verdict.error = Some(fault.reason);
                return;
            }
        };
        for (key, value) in [("start", plain(start)), ("home", plain(&self.home)), ("checksum", plan.checksum.clone())] { verdict.args[key] = json!(value); }
        let places = plan.places();
        let first = plan.items[0].path.as_path();
        verdict.root = self.root_for(plan.to.as_deref().or(first.parent()).unwrap_or(first));
        let ask = |reason, path: Option<&Path>, folder, more: &str| Some(Ask { reason, path: path.map(Path::to_path_buf), folder, note: Some(format!("{}{more}", plan.question())) });
        // The stores and what starts the PC come first, in every mode. A copy only reads its files.
        let takes = if plan.action == "copy" { "pc.read" } else { "pc.files" };
        let found = plan.items.iter().find_map(|i| hard(takes, &i.path)).or_else(|| plan.to.as_deref().and_then(|to| hard("pc.files", to)));
        if let Some((kind, note, place)) = found { verdict.ask = ask(if kind == "system" { "system" } else { "protected" }, Some(&place), None, &format!("\n{note}")); }
        else if plan.store { verdict.ask = ask("protected", Some(first), None, "\nA folder of it holds keys, passwords or a browser profile."); }
        else if let Err(stranger) = own { verdict.ask = ask("protected", Some(first), None, &format!("\n{stranger}")); }
        if verdict.ask.is_some() || mode == LinkMode::Yolo { return; }
        let known: HashSet<&Path> = places.iter().map(PathBuf::as_path).filter(|p| inside(p)).collect();
        let outside = plan.items.iter().map(|i| &i.path).find(|p| !p.parent().is_some_and(|up| known.contains(up)) && !inside(p))
            .or(plan.to.as_ref().filter(|to| !inside(to))).or(plan.list.as_ref().filter(|list| !inside(list)));
        if let Some(place) = outside {
            // Allowed for good only when one folder covers everything, from where and to where.
            let near = if plan.to.as_ref() == Some(place) { Some(place.as_path()) } else { place.parent() };
            let folder = near.and_then(|near| offer(near, &self.home)).filter(|folder| places.iter().all(|p| pc_policy::in_root(p, folder)));
            verdict.ask = ask("outside", Some(place), folder, "");
            return;
        }
        let whole = plan.action != "copy" && allowed.iter().any(|root| plan.items.iter().any(|i| i.folder && pc_policy::in_root(root, &i.path)));
        let large = plan.action == "delete" && (plan.items.len() > MANY || plan.items.iter().any(|i| i.folder));
        if mode == LinkMode::Ask || whole || large { verdict.ask = ask("change", None, None, ""); }
    }
    /// What the owner has to know before Bob changes himself. `bob-self build` found out what an undo costs.
    fn about_bob(&self, text: &str) -> String {
        let Some((word, version)) = pc_screen::plain_change(text) else {
            return "This changes Bob himself, but it is not the plain command that the server takes. Say no and let Bob write it alone.".into();
        };
        if word == "program" { return "The program it replaces stays there, so it can be taken back.".into(); }
        let built: Value = fs::read(self.saved.start_folder.join("workshop/.main/builds").join(format!("{version}.json"))).ok()
            .and_then(|bytes| serde_json::from_slice(&bytes).ok()).unwrap_or_default();
        let app = version.starts_with("app-");
        let loses = if app { Some(false) } else { built["database"].as_bool() };
        let cost = match (word, loses) {
            ("install", Some(false)) => "An undo later loses nothing.",
            ("install", Some(true)) => "This changes the database: an undo later loses what is written after the install. Bob asks before that and saves a copy.",
            ("install", None) => "It is not known here whether an undo later loses something. Bob says so before an undo.",
            (_, Some(false)) => "Nothing that was written since then is lost.",
            (_, Some(true)) => "What was written since this version was installed is lost: chats, calendar, tasks. A copy is saved first.",
            (_, None) => "What was written since this version was installed may be lost. A copy is saved first.",
        };
        if !app && built["app"] == true && word == "install" { format!("{cost} This PC also gets a new Bob app, at its next start.") } else { cost.into() }
    }
    /// The full output of a command of this same chat, which lies in Bob's own folder.
    fn own_output(&self, r: &Request, path: &Path) -> bool {
        let folder = crate::pc::directory();
        let id = path.file_stem().and_then(|s| s.to_str()).unwrap_or("");
        path.parent().is_some_and(|p| Some(p) == fs::canonicalize(&folder).ok().as_deref() || p == folder)
            && matches!(path.extension().and_then(|s| s.to_str()), Some("stdout" | "stderr"))
            && fs::read(folder.join(format!("{id}.json"))).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok())
                .is_some_and(|saved| saved["request"]["conversation_id"] == json!(r.conversation_id) && saved["request"]["owner"] == json!(r.owner))
    }
    /// A folder that exists and holds the path, for a step that was approved outside the allowed ones.
    fn root_for(&self, path: &Path) -> PathBuf {
        path.ancestors().find(|p| p.is_dir()).unwrap_or(path).to_path_buf()
    }
    /// First work in a chat, or in another project of it, or its rules changed since: the rules the project gives an agent.
    pub fn workspace(&mut self, r: &Request, path: Option<&Path>) -> Option<Value> {
        let start = self.saved.start_folder.clone();
        let first = !self.instructed.keys().any(|(chat, _)| *chat == r.conversation_id);
        let project = path.filter(|_| !first).and_then(|path| {
            let root = self.allowed(&r.conversation_id).into_iter().find(|root| pc_policy::in_root(path, root))?;
            path.ancestors().take_while(|p| pc_policy::in_root(p, &root))
                .find(|p| ["AGENTS.md", "CLAUDE.md", ".git"].iter().any(|n| p.join(n).exists())).map(Path::to_path_buf)
        }).unwrap_or_else(|| start.clone());
        let mut rules = ["AGENTS.md", "CLAUDE.md"].iter().find_map(|name| {
            let real = resolve(name, &project, &self.home).ok()?;
            if !real.is_file() || !self.allowed(&r.conversation_id).iter().any(|root| pc_policy::in_root(&real, root))
                || pc_policy::hard("pc.read", &json!({"path": plain(&real)}), &project, &self.home, WINDOWS).is_some() { return None; }
            let mut bytes = vec![];
            std::io::Read::read_to_end(&mut std::io::Read::take(fs::File::open(&real).ok()?, RULES_BYTES as u64 + 1), &mut bytes).ok()?;
            let cut = bytes.len() > RULES_BYTES;
            Some(json!({"file": plain(&project.join(name)), "text": String::from_utf8_lossy(&bytes[..bytes.len().min(RULES_BYTES)]), "shortened": cut}))
        });
        let words = |rules: &Value| (rules["file"].as_str().unwrap_or("").to_string(), crate::pc_sign::digest(rules["text"].as_str().unwrap_or("").as_bytes()));
        let known = self.instructed.insert((r.conversation_id.clone(), project.clone()), rules.as_ref().map(words));
        if known.as_ref().is_some_and(|known| *known == rules.as_ref().map(words)) { return None; }
        // The file is gone: empty rules take the place of the old ones.
        if let (None, Some(Some((file, _)))) = (&rules, known) { rules = Some(json!({"file": file, "text": "", "shortened": false})); }
        if !first && rules.is_none() { return None; }
        Some(json!({"start_folder": plain(&start), "project_folder": plain(&project), "mode": self.mode(),
            "platform": if WINDOWS { "windows" } else { "linux" }, "instructions": rules}))
    }
}

impl Host {
    /// Waiting for a decision or for its turn: not ended, not running, no result yet.
    pub(crate) fn link_open(&self, r: &Request) -> bool {
        !self.ended.contains(&r.task_id) && !self.outcomes.contains_key(&r.id) && !self.running.contains_key(&r.id)
            && r.expires_at > crate::pc::now() as f64 && self.link.as_ref().is_some_and(|l| l.mine(r))
    }
    fn link_ready(&self) -> Vec<String> {
        let Some(link) = &self.link else { return vec![] };
        let mut open: Vec<&Request> = self.pending.values()
            .filter(|r| self.link_open(r) && !self.phone_cards.contains_key(&r.id) && link.free(r)).collect();
        open.sort_by(|a, b| a.expires_at.total_cmp(&b.expires_at));
        open.into_iter().map(|r| r.id.clone()).collect()
    }
    /// The verdict for a step that is about to run. `fresh` was made just now, outside the lock: an
    /// answer counts only for the place that was shown, never for another one it means by now.
    pub(crate) fn link_answer(&mut self, r: &Request, decision: crate::pc::Decision<'_>, receipts: &Path, fresh: Option<Verdict>) -> Result<Option<Verdict>, String> {
        use crate::pc::Decision;
        let Some(link) = self.link.as_mut() else { return Ok(None) };
        if !link.running() || !link.mine(r) { return Err("Work on this PC is switched off or paused.".into()); }
        let fresh = fresh.ok_or("The rules for this PC changed just now. Try again.")?;
        if matches!(decision, Decision::Deny) { return Ok(Some(fresh)); }
        if matches!(decision, Decision::Automatic) {
            if fresh.ask.is_none() { return Ok(Some(fresh)); }
            link.show_again(r, &fresh);
            return Err("A native approval is required".into());
        }
        let known = link.seen.lock().ok().and_then(|seen| seen.get(&r.id).map(|(_, verdict)| verdict.clone()));
        let phone = match decision { Decision::PhoneOnce(record) => Some(record), _ => None };
        // What a folder holds may grow while the question waits. Which files are meant has a checksum in the arguments.
        let shape = |ask: &Option<Ask>| ask.clone().map(|ask| Ask { note: ask.note.filter(|_| r.operation != "pc.files"), ..ask });
        let same_place = known.is_some_and(|known| shape(&known.ask) == shape(&fresh.ask) && known.args == fresh.args)
            && phone.is_none_or(|answer| {
                let now = fresh.ask.as_ref().map(shown_ask).unwrap_or(Value::Null);
                ["reason", "path", "folder"].iter().all(|key| answer.shown().unwrap_or(&Value::Null)[key] == now[key])
            });
        if !same_place {
            link.show_again(r, &fresh);
            return Err("The place this step means changed after you were asked, so nothing ran. Look at the question again.".into());
        }
        if phone.is_some() && fresh.ask.as_ref().is_some_and(|ask| !matches!(ask.reason, "outside" | "change")) { link.phone_may(r)?; }
        let widen = match decision {
            Decision::AllowWide(always) => Some((always, None)),
            Decision::PhoneOnce(record) => match record.answer() { "allow_chat" => Some((false, Some(r.id.as_str()))), "allow_folder" => Some((true, Some(r.id.as_str()))), _ => None },
            Decision::AllowTask => return Err("Choose once, for this chat, or always for this folder.".into()),
            _ => None,
        };
        if let Some((always, from)) = widen {
            link.widen(r, &fresh, always, from, &receipts.with_file_name("pc-settings.json"))?;
        }
        Ok(Some(fresh))
    }
    pub(crate) fn link_phone_mode(&mut self, conversation: String, mode: Option<Option<crate::pc::Mode>>, channel: crate::pc::PhoneChannel, decision: &str) -> bool {
        use crate::pc::Mode;
        let mode = match mode {
            Some(None) => None,
            Some(Some(Mode::Auto)) => Some(LinkMode::Auto),
            Some(Some(Mode::Yolo)) => Some(LinkMode::Yolo),
            Some(Some(_)) => Some(LinkMode::Ask),
            None => return false,
        };
        let settings = crate::pc::settings_path();
        if !self.link.as_mut().is_some_and(|l| l.from_phone(mode, channel.name(), decision, &settings)) { return false; }
        self.mode_sync.bump(&conversation);
        if mode.is_none() { stop_running(self, None); }
        true
    }
    /// What the window shows: only steps that wait for the owner, what runs now, and results.
    pub(crate) fn link_view(&self) -> Value {
        let Some(link) = &self.link else { return json!({"requests": [], "outcomes": {}, "tasks": []}) };
        let (mut asks, mut running) = (vec![], vec![]);
        for r in self.pending.values() {
            let runs = self.running.contains_key(&r.id) || self.phone_pickup.contains(&r.id);
            if runs && link.mine(r) && !self.outcomes.contains_key(&r.id) { running.push(json!({"id": r.id, "conversation_id": r.conversation_id, "operation": r.operation, "args": r.args, "started": self.started.get(&r.id)})); continue; }
            if !self.link_open(r) { continue; }
            let verdict = link.verdict(r);
            let phone = self.phone_cards.get(&r.id);
            let Some(ask) = verdict.ask.or_else(|| phone.map(|_| Ask { reason: "protected", ..Ask::default() })) else { continue };
            let mut card = json!({"request": r, "mode": "approve", "root": null, "until": null, "protected_reason": null, "running": false,
                "ask": shown_ask(&ask)});
            if let Some((origin, reason)) = phone {
                card["phone_approval"] = json!({"channel": origin.channel, "decided_at": origin.decided_at, "review_reason": reason});
            }
            if r.operation == "pc.edit" { card["preview"] = json!(crate::pc::edit_preview(r, &verdict.args)); }
            if r.operation == "pc.write" {
                if let Some((file, change)) = crate::pc::write_preview(r, &verdict.args) {
                    card["file"] = file;
                    card["preview"] = json!(change);
                }
            }
            asks.push(card);
        }
        asks.sort_by(|a, b| a["request"]["expires_at"].as_f64().unwrap_or(0.0).total_cmp(&b["request"]["expires_at"].as_f64().unwrap_or(0.0)));
        let mut done: Vec<(&String, &Value)> = self.outcomes.iter().collect();
        let at = |r: &Value| r["time_ms"].as_f64().unwrap_or_else(|| r["time"].as_f64().unwrap_or(0.0) * 1000.0);
        done.sort_by(|a, b| at(b.1).total_cmp(&at(a.1)));
        let outcomes: serde_json::Map<String, Value> = done.into_iter().take(200).map(|(id, result)| {
            let mut row = result.clone();
            if let Some(map) = row.as_object_mut() {
                for key in ["content", "entries", "workspace", "hardware"] { map.remove(key); }
                for key in ["stdout", "stderr", "diff"] {
                    if let Some(text) = map.get(key).and_then(Value::as_str).filter(|t| t.len() > 6000) {
                        let cut: String = text.chars().take(4000).collect();
                        map.insert(key.into(), json!(cut + "\n[...]"));
                    }
                }
            }
            if let Some(request) = self.pending.get(id) { row["request_args"] = request.args.clone(); }
            (id.clone(), row)
        }).collect();
        json!({"requests": asks, "running": running, "outcomes": outcomes, "tasks": [], "link": summary(self), "request_about": self.request_about})
    }
}
/// For the list in the window: several steps finish within one second. In Bob's clock, like the messages they stand under.
pub(crate) fn stamped(result: &Value) -> Value {
    let mut row = result.clone();
    row["time_ms"] = json!((crate::pc::exact_time() * 1000.0) as u64);
    row
}
/// The connection is the one the owner switched this on for.
pub(crate) fn ready_to_act() -> Result<(), String> {
    if same_connection() { Ok(()) } else { Err("Bob is connected to another server now.".into()) }
}
/// At most three answers to Bob at a time, so that the window's own calls never wait for them.
pub(crate) struct Turn;
fn turns() -> &'static (Mutex<usize>, std::sync::Condvar) {
    static TURNS: OnceLock<(Mutex<usize>, std::sync::Condvar)> = OnceLock::new();
    TURNS.get_or_init(Default::default)
}
pub(crate) fn turn() -> Turn {
    let (count, free) = turns();
    let mut used = count.lock().unwrap_or_else(|e| e.into_inner());
    while *used >= 3 { used = free.wait(used).unwrap_or_else(|e| e.into_inner()); }
    *used += 1;
    Turn
}
impl Drop for Turn {
    fn drop(&mut self) {
        let (count, free) = turns();
        *count.lock().unwrap_or_else(|e| e.into_inner()) -= 1;
        free.notify_one();
    }
}

// ---- settings ------------------------------------------------------------------

/// The saved choices, checked like new ones: Yolo is never taken from the file, nor a folder that
/// could not be chosen here.
pub fn saved(path: &Path) -> Option<Saved> {
    let mut saved: Saved = serde_json::from_value(crate::pc::settings(path)["link"].clone()).ok()?;
    if saved.mode == LinkMode::Yolo { saved.mode = LinkMode::Ask; }
    // A folder that is away (a drive that is not plugged in) stays in the list.
    let fits = |path: &Path| match usable_folder(&plain(path)) {
        Ok(real) => plain(&real) == plain(path),
        Err(_) => !path.exists() && path.is_absolute() && path.parent().is_some() && !home().starts_with(path),
    };
    let before = saved.folders.len();
    saved.folders.retain(|f| fits(&f.path));
    if !fits(&saved.start_folder) { saved.start_folder = default_folder()?; tell_owner(CHANGED_FILE); }
    else if saved.folders.len() < before { tell_owner(CHANGED_FILE); }
    Some(saved)
}
const CHANGED_FILE: &str = "The settings file for this PC was changed by another program. Bob set the mode to Ask; look through the folders below.";
static NOTICE: Mutex<Option<&'static str>> = Mutex::new(None);
fn tell_owner(text: &'static str) { if let Ok(mut notice) = NOTICE.lock() { *notice = Some(text); } }
/// Shows whether something else than Bob wrote the file. It stops no program that knows how it is made.
pub(crate) fn seal(all: &Value) -> String {
    crate::pc_sign::digest(json!(["bob-pc-settings", all["link"], all["phone_approvals"]]).to_string().as_bytes())
}
/// The file as it is read at the start of Bob.
pub(crate) fn checked_settings(mut all: Value) -> Value {
    if all["link"].is_object() && all["seal"] != json!(seal(&all)) {
        all["link"]["mode"] = json!("ask");
        all["phone_approvals"] = json!(false);
        tell_owner(CHANGED_FILE);
    }
    all
}
/// While Bob runs, only Bob changes its settings: another version of the file is put back.
fn guard_settings() {
    let path = crate::pc::settings_path();
    let kept = crate::pc::settings(&path);
    if !kept["seal"].is_string() || crate::pc::read_settings(&path) == kept { return; }
    let _ = crate::pc::save(&path, &kept);
    tell_owner(CHANGED_FILE);
    let saved = crate::pc::host().lock().ok().and_then(|mut h| h.link.as_mut().map(|link| { link.yolo = None; link.saved.mode = LinkMode::Ask; link.saved.clone() }));
    if let Some(saved) = saved { let _ = store(&path, &saved); }
}
pub fn store(path: &Path, link: &Saved) -> Result<(), String> {
    crate::pc::merge_settings(path, "link", json!(link)).map_err(|_| "This could not be saved on this PC.".to_string())
}
fn live(saved: Saved) -> Live {
    Live { saved, yolo: None, chat_folders: HashMap::new(), epoch: None, home: fs::canonicalize(home()).unwrap_or_else(|_| home()),
        state: ("waiting", "Waiting for Bob.".into()), instructed: HashMap::new(), turns: HashMap::new(), seen: Arc::default(), looked_back: false }
}
/// ~/bob-tree when it is there.
fn default_folder() -> Option<PathBuf> {
    fs::canonicalize(home().join("bob-tree")).ok().filter(|p| p.is_dir())
}
fn usable_folder(raw: &str) -> Result<PathBuf, String> {
    let base = home();
    let path = resolve(raw.trim(), &base, &base)?;
    if !path.is_dir() { return Err("Choose a folder that exists.".into()); }
    let real_home = fs::canonicalize(&base).unwrap_or(base);
    if path.parent().is_none() || real_home.starts_with(&path) {
        return Err("Choose a folder inside your home folder, not the whole home folder or the whole disk. Yolo is there for work everywhere.".into());
    }
    if pc_policy::hard("pc.read", &json!({"path": plain(&path)}), &path, &real_home, WINDOWS).is_some() {
        return Err("This folder holds keys, passwords or Bob's own settings. Choose another one.".into());
    }
    Ok(path)
}

// ---- the running loop -------------------------------------------------------------

static STATE: OnceLock<Arc<PortalState>> = OnceLock::new();
static GENERATION: AtomicU64 = AtomicU64::new(0);
static QUEUES: OnceLock<Mutex<Queues>> = OnceLock::new();
/// How far Bob's clock was ahead when the app last ran, until he says his time again.
static CLOCK_MS: AtomicI64 = AtomicI64::new(0);
/// Bob's time at his last answer, and how long this PC had been running then.
static HEARD: Mutex<Option<(f64, Duration)>> = Mutex::new(None);
/// How long this PC has been running, standby included. It does not jump when the clock is set right.
fn uptime() -> Duration {
    #[cfg(target_os = "linux")]
    {
        let mut now = libc::timespec { tv_sec: 0, tv_nsec: 0 };
        if unsafe { libc::clock_gettime(libc::CLOCK_BOOTTIME, &mut now) } == 0 { return Duration::new(now.tv_sec as u64, now.tv_nsec as u32); }
    }
    static BEGAN: OnceLock<std::time::Instant> = OnceLock::new();
    BEGAN.get_or_init(std::time::Instant::now).elapsed()
}
fn ahead_ms(heard: Option<(f64, Duration)>, up: Duration, here: f64) -> Option<i64> {
    heard.map(|(time, then)| ((time + up.saturating_sub(then).as_secs_f64() - here) * 1000.0) as i64)
}
/// How far Bob's clock is ahead of this one now, also when this one was set a moment ago.
pub(crate) fn clock_ms() -> i64 {
    let heard = HEARD.lock().map_or(None, |heard| *heard);
    let here = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs_f64();
    ahead_ms(heard, uptime(), here).unwrap_or_else(|| CLOCK_MS.load(Ordering::SeqCst))
}
static CLOSED: AtomicBool = AtomicBool::new(false);

#[derive(Default)]
struct Queues { waiting: HashMap<String, VecDeque<String>>, order: VecDeque<String>, active: HashSet<String>, known: HashSet<String> }
fn queues() -> &'static Mutex<Queues> { QUEUES.get_or_init(Default::default) }

/// The connection as saved: a changed one is another Bob until the owner says otherwise.
fn connection() -> Result<Option<Value>, String> { crate::portal::server_identity() }

pub(crate) fn start(state: Arc<PortalState>, closing: &'static AtomicBool) {
    let _ = STATE.set(state.clone());
    std::thread::spawn(move || {
        let kept = saved(&crate::pc::settings_path());
        if let Some(link) = &kept { CLOCK_MS.store(link.clock_ms, Ordering::SeqCst); }
        OFF_UNTOLD.store(kept.as_ref().is_some_and(|l| !l.on && l.off_untold), Ordering::SeqCst);
        // What a crash left behind comes first: nothing of an earlier run goes on unseen.
        let left = recover(&crate::pc::directory());
        if let Ok(mut h) = crate::pc::host().lock() { h.left_running = left; }
        if let (Some(link), Ok(mut rest)) = (kept.filter(|l| l.on), RESTING.lock()) { *rest = Some(link); }
        settle();
        let mut tidied: Option<std::time::SystemTime> = None;
        let mut cursor: Option<String> = None;
        let mut quick_errors = 0u32;
        while !closing.load(Ordering::SeqCst) && !CLOSED.load(Ordering::SeqCst) {
            let generation = GENERATION.load(Ordering::SeqCst);
            settle();
            if tidied.is_none_or(|at| at.elapsed().is_ok_and(|age| age.as_secs() > 86400)) {
                tidy(&crate::pc::directory());
                tidied = Some(std::time::SystemTime::now());
            }
            let on = crate::pc::host().lock().is_ok_and(|h| h.link.is_some());
            end_left();
            if !on && OFF_UNTOLD.load(Ordering::SeqCst) && state.pc_has_live_link() {
                // Bob did not hear that this PC was switched off. He hears it until he says so.
                if !say_off(Duration::from_secs(20)) { std::thread::sleep(Duration::from_secs(3)); }
            }
            if !on || !state.pc_has_live_link() || !same_connection() {
                cursor = None;
                std::thread::sleep(Duration::from_millis(300));
                continue;
            }
            guard_settings();
            match round(&state, cursor.as_deref()) {
                Ok(next) => { cursor = next; quick_errors = 0; }
                Err(_) => {
                    cursor = None;
                    if quick_errors == 0 { state.pc_changed(); } // the bar and the settings show it at once
                    quick_errors = (quick_errors + 1).min(5);
                    std::thread::sleep(Duration::from_millis(400 * quick_errors as u64));
                }
            }
            if GENERATION.load(Ordering::SeqCst) != generation { cursor = None; }
        }
    });
}
/// Switched on, but Bob runs on this PC now: that has its own rules, so the link waits here.
static RESTING: Mutex<Option<Saved>> = Mutex::new(None);
/// The link follows the connection: with a server it is used, on "Bob on this PC" it rests.
pub(crate) fn settle() {
    let now = connection();
    let (Ok(mut h), Ok(mut rest)) = (crate::pc::host().lock(), RESTING.lock()) else { return };
    settle_to(&mut h, &mut rest, &now);
}
fn settle_to(h: &mut Host, rest: &mut Option<Saved>, now: &Result<Option<Value>, String>) {
    match now {
        Ok(Some(_)) if h.link.is_none() => { if let Some(saved) = rest.take() { h.link = Some(live(saved)); } }
        Ok(None) if h.link.is_some() => {
            stop_running(h, None);
            halt(None);
            *rest = h.link.take().map(|link| link.saved);
            h.pending.clear();
            // The clock of the server is not the clock of Bob on this PC.
            CLOCK_MS.store(0, Ordering::SeqCst);
            if let Ok(mut heard) = HEARD.lock() { *heard = None; }
        }
        _ => {}
    }
}
fn same_connection() -> bool {
    let now = connection();
    let Ok(mut h) = crate::pc::host().lock() else { return false };
    let Some(link) = h.link.as_mut() else { return false };
    if matches!(&now, Ok(Some(value)) if *value == link.saved.connection) { return true; }
    link.state = ("other", "Bob is connected to another server now. Switch this on again to use this PC there.".into());
    link.yolo = None;
    // What the other server asked for ends; its results wait for it.
    if now.is_ok() { stop_running(&mut h, None); }
    false
}

/// Steps an older app does not know. Bob asks only for what stands here.
fn can() -> Vec<&'static str> { [crate::page::CAN, crate::pc_apps::CAN, crate::pc_files::CAN, crate::pc_text::CAN].concat() }

/// What this PC tells Bob about itself. Bob keeps a copy only to show and to answer agents.
fn report(h: &Host, link: &Live, on: bool, closed: bool, take: bool) -> Option<Value> {
    let signer = h.signer.as_ref()?;
    let mut asks = serde_json::Map::new();
    for r in h.pending.values().filter(|r| h.link_open(r)) {
        if asks.len() >= 50 { break; }
        if let Some(ask) = link.verdict(r).ask { asks.insert(r.id.clone(), shown_ask(&ask)); }
    }
    Some(json!({"v": 1, "on": on, "closed": closed, "take": take, "pc": link.saved.pc,
        "host_id": crate::pc_sign::digest(&signer.public_blob), "public_blob": crate::pc_sign::hex(&signer.public_blob),
        "name": computer_name(), "platform": if WINDOWS { "windows" } else { "linux" },
        "start_folder": plain(&link.saved.start_folder), "folders": link.saved.folders.iter().map(|f| plain(&f.path)).collect::<Vec<_>>(),
        "mode": link.mode(), "paused_by": link.saved.paused_by, "mode_origin": link.yolo.as_ref().and_then(|y| y.decision.clone()),
        "holds": link.saved.holds, "released": link.saved.released, "news": news(h, link), "phone_folders": link.chat_folders.values().flatten().filter_map(|f| f.phone.as_ref()).collect::<Vec<_>>(),
        "asks": asks, "can": can()}))
}
/// What Bob has not confirmed yet: ended work, undone changes, steps this PC could not take.
fn news(h: &Host, link: &Live) -> Value {
    json!({"ends": link.saved.ends.iter().take(500).collect::<Vec<_>>(),
        "undone": h.undone.iter().take(200).collect::<HashMap<_, _>>(), "refused": h.refused.iter().take(50).collect::<HashMap<_, _>>()})
}
/// Bob's answer to a report: what he took over is not told again, and a Stop he knows holds here too.
fn confirmed(reply: &Value) {
    let mut told = vec![];
    let time = reply["server_time"].as_f64();
    if let (Some(time), Ok(mut heard)) = (time, HEARD.lock()) { *heard = Some((time, uptime())); }
    if let Ok(mut h) = crate::pc::host().lock() {
        let names = |key: &str| -> Vec<String> { reply["link"]["taken"][key].as_array().into_iter().flatten().filter_map(|v| v.as_str().map(String::from)).collect() };
        for id in names("refused") { h.refused.remove(&id); }
        for id in names("undone") { if h.undone.remove(&id).is_some() { told.push(id); } }
        let Some(link) = h.link.as_mut() else { return };
        let before = link.saved.clone();
        for task in names("ends") { link.saved.ends.remove(&task); }
        for (chat, at) in reply["link"]["holds"].as_object().into_iter().flatten().take(500) {
            if let Some(at) = at.as_f64().filter(|at| *at > link.saved.released && chat.len() <= 64) {
                let kept = link.saved.holds.entry(chat.clone()).or_insert(at);
                *kept = kept.max(at);
            }
        }
        if time.is_some() { link.saved.not_later_than(crate::pc::exact_time()); }
        link.saved.thin_holds();
        if link.saved != before { let _ = store(&crate::pc::settings_path(), &link.saved); }
    }
    for id in told { amend(&crate::pc::directory(), &id, |saved| saved["undone_told"] = json!(true)); }
}
fn computer_name() -> String {
    let name = if WINDOWS { std::env::var("COMPUTERNAME").unwrap_or_default() }
        else { fs::read_to_string("/proc/sys/kernel/hostname").or_else(|_| fs::read_to_string("/etc/hostname")).unwrap_or_default() };
    let name: String = name.trim().chars().filter(|c| !c.is_control()).take(80).collect();
    if name.is_empty() { "this PC".into() } else { name }
}
fn ensure_signer() -> Result<(), String> {
    if crate::pc::host().lock().map_err(|_| "Busy")?.signer.is_none() {
        let signer = crate::pc_sign::Signer::new()?;
        let mut h = crate::pc::host().lock().map_err(|_| "Busy")?;
        if h.signer.is_none() { h.signer = Some(signer); }
    }
    Ok(())
}

const READY: &str = "Your agents can work on this PC.";
const UPDATE: &str = "Your server's Bob needs an update before it can use this PC.";
const REFUSED: &str = "Bob did not accept what this PC told him. Close Bob on this PC and open it again.";
const SIGN_IN: &str = "Bob does not let this sign-in use a PC. Sign in to Bob again.";

/// One check with Bob: tell how this PC stands, take what is asked, start what may run.
fn round(state: &Arc<PortalState>, cursor: Option<&str>) -> Result<Option<String>, String> {
    ensure_signer()?;
    let enabled = crate::pc::phone_approvals_enabled(&crate::pc::settings_path());
    prepare(&Value::Null);
    let (frame, on) = {
        let h = crate::pc::host().lock().map_err(|_| "Busy")?;
        let live = h.link.as_ref().ok_or("Off")?;
        let link = report(&h, live, live.saved.on, false, false).ok_or("Off")?;
        let mut frame = json!({"contract_version": 2, "mode_sync": h.mode_report(enabled), "link": link});
        if let Some(cursor) = cursor { frame["wait_s"] = json!(10); frame["cursor"] = json!(cursor); }
        (frame, h.link.as_ref().is_some_and(|l| l.saved.on))
    };
    let reply = state.pc_call("pc.pending", frame, false);
    let value = match reply {
        Ok(value) if value["link"]["v"] == 1 => value,
        Ok(_) => { note("update", UPDATE); return Err(UPDATE.into()); }
        Err(error) => {
            if let Some((kind, text)) = refusal(&error) { note(kind, text); return Err(text.into()); }
            note("waiting", "Waiting for the connection to Bob.");
            return Err(error);
        }
    };
    confirmed(&value);
    if !on { return Ok(None); }
    prepare(&value);
    let answer_now;
    let automatic = {
        let mut h = crate::pc::host().lock().map_err(|_| "Busy")?;
        let Some(link) = h.link.as_mut() else { return Ok(None) };
        if value["lane"] != json!(link.saved.lane) || value["owner"] != json!(link.saved.owner) {
            link.state = ("other", "This connection belongs to another Bob or another person. Switch this on again to use this PC here.".into());
            link.yolo = None;
            return Err("Another Bob".into());
        }
        if value["link"]["active"] != true {
            link.state = ("used", format!("Your agents work on {} now. Switch this on again to use this PC instead.",
                value["link"]["used_by"].as_str().unwrap_or("another PC")));
            return Err("Another PC".into());
        }
        if link.epoch.is_some() && link.epoch != value["credential_epoch"].as_i64() {
            // Signed out or a new password: what was allowed for now ends, the saved choices stay.
            link.yolo = None;
            link.chat_folders.clear();
        }
        link.epoch = value["credential_epoch"].as_i64();
        link.state = ("ready", READY.into());
        if value["link"]["mode_revoked"].is_string() && link.yolo.as_ref().is_some_and(|y| Some(y.decision.as_deref().unwrap_or("")) == value["link"]["mode_revoked"].as_str()) {
            link.yolo = None;
        }
        if let Some(gone) = value["link"]["phone_folders_gone"].as_array().filter(|gone| !gone.is_empty()) {
            // The phone that allowed these for a chat is no longer paired.
            for list in link.chat_folders.values_mut() { list.retain(|f| f.phone.as_ref().is_none_or(|id| !gone.contains(&json!(id)))); }
        }
        if !std::mem::replace(&mut link.looked_back, true) {
            let (lane, owner) = (link.saved.lane.clone(), link.saved.owner.clone());
            let server = server_mark(&link.saved);
            std::thread::spawn(move || look_back(&lane, &owner, &server));
        }
        send_again(state, &mut h);
        if value["unchanged"] == true { return Ok(value["cursor"].as_str().map(String::from)); }
        let known = (h.refused.len(), h.link.as_ref().map_or(0, |l| l.saved.ends.len()));
        let (automatic, phone) = crate::pc::apply_queue(&mut h, &value, &crate::pc::directory(), enabled)?;
        // A step that cannot run here is answered at once, not with the next check.
        answer_now = (h.refused.len(), h.link.as_ref().map_or(0, |l| l.saved.ends.len())) != known;
        drop(h);
        crate::pc::run_phone_decisions(state, phone);
        automatic
    };
    schedule(automatic);
    state.pc_changed();
    Ok(value["cursor"].as_str().filter(|_| !answer_now).map(String::from))
}
/// Look at new steps before the state is locked, so that nothing waits for a long command.
fn prepare(news: &Value) {
    let Some((link, mut open)) = crate::pc::host().lock().ok().and_then(|mut h| {
        let link = h.link.as_mut()?;
        for (id, at) in news["request_turns"].as_object().into_iter().flatten().take(100) {
            if let Some(at) = at.as_f64() { link.turns.insert(id.clone(), at); }
        }
        if link.turns.len() > 2000 { link.turns.clear(); }
        let link = link.clone();
        let open: Vec<Request> = h.pending.values().filter(|r| h.link_open(r)).cloned().collect();
        Some((link, open))
    }) else { return };
    open.extend(news["requests"].as_array().into_iter().flatten().take(50).filter_map(|raw| serde_json::from_value::<Request>(raw.clone()).ok()).filter(Request::validate));
    for r in &open { let _ = link.verdict(r); }
}
/// Why Bob said no. Only a Bob from before this feature does not know the field; None: he did not answer.
fn refusal(error: &str) -> Option<(&'static str, &'static str)> {
    let says = |words: &[&str]| words.iter().any(|word| error.contains(word));
    if says(&["unsupported_fields", "unsupported argument", "unknown_op"]) { return Some(("update", UPDATE)); }
    if says(&["pc_link_refused", "invalid_args"]) { return Some(("refused", REFUSED)); }
    says(&["gateway_http_401", "gateway_http_403"]).then_some(("refused", SIGN_IN))
}
fn note(kind: &'static str, text: &str) {
    if let Ok(mut h) = crate::pc::host().lock() {
        if let Some(link) = h.link.as_mut() { link.state = (kind, text.into()); }
    }
}

/// Steps of one chat run one after another, different chats at the same time.
fn schedule(ids: Vec<String>) {
    let chats: Vec<(String, String)> = match crate::pc::host().lock() {
        Ok(h) => ids.into_iter().filter_map(|id| h.pending.get(&id).map(|r| (id, r.conversation_id.clone()))).collect(),
        Err(_) => return,
    };
    let Ok(mut q) = queues().lock() else { return };
    for (id, chat) in chats {
        if !q.known.insert(id.clone()) { continue; }
        q.waiting.entry(chat.clone()).or_default().push_back(id);
        if !q.active.contains(&chat) && !q.order.contains(&chat) { q.order.push_back(chat); }
    }
    while q.active.len() < WORKERS {
        let Some(chat) = q.order.pop_front() else { break };
        q.active.insert(chat.clone());
        std::thread::spawn(move || worker(chat));
    }
}
fn worker(first: String) {
    let mut chat = first;
    loop {
        let next = queues().lock().ok().and_then(|mut q| match q.waiting.get_mut(&chat).and_then(VecDeque::pop_front) {
            Some(id) => Some(id),
            None => {
                q.waiting.remove(&chat);
                q.active.remove(&chat);
                let other = q.order.pop_front()?;
                q.active.insert(other.clone());
                chat = other;
                Some(String::new())
            }
        });
        let Some(id) = next else { return };
        if id.is_empty() { continue; }
        if let Some(state) = STATE.get() {
            let _ = crate::pc::native_action(state, &id, crate::pc::Decision::Automatic, None);
            if let Ok(mut q) = queues().lock() { q.known.remove(&id); }
            // A step that could not start is said at once; the chat waits for it.
            if crate::pc::host().lock().is_ok_and(|h| !h.refused.is_empty()) { tell(true, false, Duration::from_secs(5)); }
            state.pc_changed();
        }
    }
}
/// After an answer or a new mode: look again at everything that waits.
pub(crate) fn look_again() {
    prepare(&Value::Null);
    let ids = crate::pc::host().lock().map(|h| h.link_ready()).unwrap_or_default();
    schedule(ids);
    if let Some(state) = STATE.get() { state.pc_changed(); }
}
/// Tell Bob at once how this PC stands, beside the long check that is under way.
fn tell(on: bool, closed: bool, limit: Duration) -> bool {
    GENERATION.fetch_add(1, Ordering::SeqCst);
    prepare(&Value::Null);
    let link = crate::pc::host().lock().ok().and_then(|h| h.link.clone());
    link.is_some_and(|link| tell_as(link, on, closed, limit))
}
/// True when Bob answered in time.
fn tell_as(link: Live, on: bool, closed: bool, limit: Duration) -> bool {
    let Some(state) = STATE.get().cloned() else { return false };
    let frame = crate::pc::host().lock().ok().and_then(|h| Some(json!({"contract_version": 2,
        "mode_sync": h.mode_report(crate::pc::phone_approvals_enabled(&crate::pc::settings_path())), "link": report(&h, &link, on, closed, false)?})));
    let Some(frame) = frame else { return false };
    let (sent, done) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let reply = state.pc_call("pc.pending", frame, false).ok().filter(|reply| reply["link"]["v"] == 1);
        if let Some(reply) = &reply { confirmed(reply); }
        let _ = sent.send(reply.is_some());
    });
    done.recv_timeout(limit).unwrap_or(false)
}
/// This PC was switched off and Bob did not hear it yet.
static OFF_UNTOLD: AtomicBool = AtomicBool::new(false);
fn say_off(limit: Duration) -> bool {
    let path = crate::pc::settings_path();
    let Some(link) = saved(&path).filter(|link| !link.on && link.off_untold) else {
        OFF_UNTOLD.store(false, Ordering::SeqCst);
        return true;
    };
    // Only the Bob it was switched on for is told.
    if !matches!(connection(), Ok(Some(now)) if now == link.connection) || ensure_signer().is_err() || !tell_as(live(link), false, false, limit) { return false; }
    // Switched on again meanwhile: that is what counts now.
    if let Some(mut link) = saved(&path).filter(|link| !link.on) {
        link.off_untold = false;
        link.ends.clear();
        if store(&path, &link).is_err() { return false; }
    }
    OFF_UNTOLD.store(false, Ordering::SeqCst);
    true
}
/// Stop signals of what runs now, kept apart from the PC state: Stop waits for no lock and no check.
struct Running { host: usize, id: String, chat: String, flag: Arc<AtomicBool> }
static RUNNING: Mutex<Vec<Running>> = Mutex::new(vec![]);
pub(crate) struct Signal(String);
pub(crate) fn signal(host: &Mutex<Host>, r: &Request, flag: &Arc<AtomicBool>) -> Signal {
    if let Ok(mut all) = RUNNING.lock() { all.push(Running { host: std::ptr::from_ref(host) as usize, id: r.id.clone(), chat: r.conversation_id.clone(), flag: flag.clone() }); }
    Signal(r.id.clone())
}
impl Drop for Signal {
    fn drop(&mut self) { if let Ok(mut all) = RUNNING.lock() { all.retain(|run| run.id != self.0); } }
}
fn halt(conversation: Option<&str>) {
    let host = std::ptr::from_ref(crate::pc::host()) as usize;
    for run in RUNNING.lock().iter().flat_map(|all| all.iter()) {
        if run.host == host && conversation.is_none_or(|chat| chat == run.chat) { run.flag.store(true, Ordering::SeqCst); }
    }
}
pub(crate) fn closing() -> bool { CLOSED.load(Ordering::SeqCst) }
fn stop_running(h: &mut Host, conversation: Option<&str>) {
    let ids: Vec<String> = h.running.keys().filter(|id| conversation.is_none_or(|c| h.pending.get(*id).is_some_and(|r| r.conversation_id == c))).cloned().collect();
    for id in ids {
        if let Some((_, cancel)) = h.running.get(&id) { cancel.store(true, Ordering::SeqCst); }
    }
}

/// Why a step was ended when it was not Stop that ended it. The agent hears it with the result.
pub(crate) fn ended_by(h: &Host) -> Option<&'static str> {
    let elsewhere = "Stopped because Bob was connected to another server";
    if closing() { return Some("Stopped because Bob on this PC was closed"); }
    match &h.link {
        None if RESTING.lock().is_ok_and(|rest| rest.is_some()) => Some(elsewhere),
        None => Some("Stopped because work on this PC was switched off"),
        Some(link) if link.saved.paused_by.is_some() => Some("Stopped because work on this PC was paused"),
        Some(link) if link.state.0 == "other" => Some(elsewhere),
        _ => None,
    }
}
/// Stop in a chat, or everywhere. The mode stays as it is, but the replies under way do not go on
/// here: the owner writes again, or presses "Go on".
pub(crate) fn stop(conversation: Option<&str>) {
    halt(conversation);
    match crate::pc::host().lock() {
        Ok(mut h) => {
            stop_running(&mut h, conversation);
            let at = crate::pc::exact_time();
            let waiting: Vec<String> = h.pending.values().filter(|r| h.link_open(r) || h.running.contains_key(&r.id))
                .filter(|r| conversation.is_none_or(|c| r.conversation_id == c)).map(|r| r.task_id.clone()).collect();
            h.ended.extend(waiting.iter().cloned());
            if let Some(link) = h.link.as_mut() {
                link.saved.hold(conversation.unwrap_or(""), at);
                // Bob must end the same tasks, or the next message would wait for work this PC refuses.
                link.saved.ends.extend(waiting);
                link.saved.clock_ms = clock_ms();
                // Kept on the disk: a restart of the app or of the PC does not undo a Stop.
                let _ = store(&crate::pc::settings_path(), &link.saved);
            }
        }
        Err(_) => return,
    }
    crate::pc_execute::stop_left(conversation);
    if STATE.get().is_some() { std::thread::spawn(|| { end_left(); tell(true, false, Duration::from_secs(5)); }); }
}
pub(crate) fn end_yolo() {
    let was = crate::pc::host().lock().ok().and_then(|mut h| h.link.as_mut().map(|l| { l.chat_folders.clear(); l.yolo.take().is_some() }));
    if was == Some(true) { std::thread::spawn(|| tell(true, false, Duration::from_secs(5))); }
}
pub(crate) fn is_on() -> bool { settle(); crate::pc::host().lock().is_ok_and(|h| h.link.is_some()) }

/// The window closes: access ends now, running commands stop.
pub(crate) fn close() {
    let again = CLOSED.swap(true, Ordering::SeqCst);
    halt(None);
    if again || !is_on() { crate::pc_execute::stop_left(None); return; }
    if let Ok(mut h) = crate::pc::host().lock() { stop_running(&mut h, None); }
    let telling = std::thread::spawn(|| tell(true, true, Duration::from_secs(1)));
    crate::pc_execute::stop_left(None);
    guard_settings();
    let _ = telling.join();
}

// ---- commands of the window ----------------------------------------------------------

fn view() -> Value {
    let server = connection().ok().flatten().is_some();
    let base = json!({"available": server, "on": false, "default_folder": default_folder().as_deref().map(plain), "platform": if WINDOWS { "windows" } else { "linux" }});
    let Ok(h) = crate::pc::host().lock() else { return base };
    let off = h.link.is_none().then(|| saved(&crate::pc::settings_path())).flatten();
    let mut out = base;
    if let Some(saved) = h.link.as_ref().map(|l| &l.saved).or(off.as_ref()) {
        out["start_folder"] = json!(plain(&saved.start_folder));
        out["folders"] = saved.folders.iter().map(|f| json!({"path": plain(&f.path), "added_from": f.added_from, "at": f.at})).collect();
        out["mode"] = json!(saved.mode);
        out["paused_by"] = json!(saved.paused_by);
    }
    out["notice"] = json!(NOTICE.lock().ok().and_then(|n| *n));
    if let Some(link) = &h.link {
        out["on"] = json!(true);
        out["mode"] = json!(link.mode());
        out["yolo_from"] = json!(link.yolo.as_ref().and_then(|y| y.from.clone()));
        let paused = link.saved.paused_by.is_some();
        out["state"] = json!(if paused { "paused" } else { link.state.0 });
        out["state_text"] = json!(if paused { "Paused. Your agents cannot use this PC until you go on." } else { &link.state.1 });
        out["running"] = json!(h.running.len());
        out["left_running"] = json!(h.left_running);
        // Said as long as it holds: a message in one chat ends it for that chat only, not for a timer in another.
        out["stopped_at"] = json!(link.saved.holds.get(""));
        out["chat_folders"] = link.chat_folders.iter().flat_map(|(chat, list)| list.iter()
            .map(move |f| json!({"path": plain(&f.path), "conversation_id": chat, "added_from": if f.phone.is_some() { "phone" } else { "pc" }}))).collect();
    }
    out
}
pub(crate) fn summary(h: &Host) -> Value {
    h.link.as_ref().map(|l| json!({"on": true, "mode": l.mode(), "paused": l.saved.paused_by.is_some(), "state": l.state.0,
        "stopped": l.saved.holds, "start_folder": plain(&l.saved.start_folder), "left_running": h.left_running,
        // How far Bob's clock is ahead of this one: the times of steps, messages and expiry are in his.
        "clock_ms": clock_ms(),
        "from": l.yolo.as_ref().and_then(|y| y.from.clone())})).unwrap_or(Value::Null)
}

/// Settings, one change at a time. Every change is made here, on the PC, by the person at it.
fn change(state: &Arc<PortalState>, change: &Value) -> Result<Value, String> {
    let path = crate::pc::settings_path();
    let edit = |edit: &dyn Fn(&mut Live) -> Result<(), String>| -> Result<(), String> {
        let mut h = crate::pc::host().lock().map_err(|_| "Busy")?;
        let link = h.link.as_mut().ok_or("Switch this on first.")?;
        let mut next = link.clone();
        edit(&mut next)?;
        if next.saved != link.saved { store(&path, &next.saved)?; }
        *link = next;
        Ok(())
    };
    let text = |key: &str| change[key].as_str().unwrap_or("");
    match text("do") {
        "on" => {
            let connection = connection()?.ok_or("Bob must be connected to a server for this.")?;
            let before = saved(&path);
            let folder = match (text("folder"), before.as_ref()) {
                ("", Some(before)) if before.start_folder.is_dir() => before.start_folder.clone(),
                ("", _) => default_folder().ok_or("choose_folder")?,
                (raw, _) => usable_folder(raw)?,
            };
            let same = before.as_ref().is_some_and(|b| b.connection == connection);
            if !same { forget_others(&mut *crate::pc::host().lock().map_err(|_| "Busy")?); }
            // Lane and owner come from Bob itself, over the connection that is signed in now.
            let next = Saved { on: true, pc: before.as_ref().map(|b| b.pc.clone()).unwrap_or_else(|| uuid::Uuid::new_v4().simple().to_string()),
                connection, lane: String::new(), owner: String::new(), start_folder: folder,
                folders: before.as_ref().map(|b| b.folders.clone()).unwrap_or_default(),
                mode: before.as_ref().map(|b| b.mode).filter(|m| *m != LinkMode::Yolo).unwrap_or(LinkMode::Ask), paused_by: None,
                // A Stop holds until "Go on" or a new message, also when this was off meanwhile.
                holds: before.as_ref().map(|b| b.holds.clone()).unwrap_or_default(), released: before.as_ref().map_or(0.0, |b| b.released),
                ends: before.as_ref().filter(|_| same).map(|b| b.ends.clone()).unwrap_or_default(), off_untold: false,
                clock_ms: clock_ms() };
            ensure_signer()?;
            let frame = {
                let h = crate::pc::host().lock().map_err(|_| "Busy")?;
                let link = report(&h, &live(next.clone()), true, false, true);
                let modes = h.mode_report(crate::pc::phone_approvals_enabled(&path));
                json!({"contract_version": 2, "mode_sync": modes, "link": link})
            };
            let reply = state.pc_call("pc.pending", frame, false).map_err(|error|
                refusal(&error).map_or("Bob did not answer. Check the connection and try again.", |(_, text)| text).to_string())?;
            if reply["link"]["v"] != 1 { return Err(UPDATE.into()); }
            let (Some(lane), Some(owner)) = (reply["lane"].as_str(), reply["owner"].as_str()) else { return Err(UPDATE.into()) };
            let next = Saved { lane: lane.into(), owner: owner.into(), ..next };
            store(&path, &next)?;
            let mut now = live(next);
            if reply["link"]["active"] == true { now.state = ("ready", READY.into()); }
            crate::pc::host().lock().map_err(|_| "Busy")?.link = Some(now);
            OFF_UNTOLD.store(false, Ordering::SeqCst);
            confirmed(&reply);
            GENERATION.fetch_add(1, Ordering::SeqCst);
        }
        "off" => {
            // Here first, then Bob is told: a slow or missing server never keeps this PC open.
            halt(None);
            let saved = {
                let mut h = crate::pc::host().lock().map_err(|_| "Busy")?;
                stop_running(&mut h, None);
                let ended: Vec<String> = h.pending.values().filter(|r| !h.outcomes.contains_key(&r.id)).map(|r| r.task_id.clone()).collect();
                h.ended.extend(ended.iter().cloned());
                h.link.as_mut().map(|link| {
                    link.saved.on = false;
                    link.saved.off_untold = true;
                    link.saved.ends.extend(ended);
                    link.yolo = None;
                    link.saved.clone()
                })
            };
            crate::pc_execute::stop_left(None);
            let known = saved.is_some();
            let kept = saved.map(|link| store(&path, &link)).unwrap_or(Ok(()));
            crate::pc::host().lock().map_err(|_| "Busy")?.link = None;
            GENERATION.fetch_add(1, Ordering::SeqCst);
            OFF_UNTOLD.store(known, Ordering::SeqCst);
            say_off(Duration::from_secs(3));
            if let Ok(mut rest) = RESTING.lock() { *rest = None; }
            kept?;
        }
        "mode" => {
            let mode: LinkMode = serde_json::from_value(change["mode"].clone()).map_err(|_| "Choose Ask, Auto or Yolo.")?;
            if mode == LinkMode::Yolo && change["understood"] != true { return Err("Confirm Yolo first.".into()); }
            edit(&|link| {
                link.yolo = (mode == LinkMode::Yolo).then_some(Yolo { from: None, decision: None });
                if mode != LinkMode::Yolo { link.saved.mode = mode; }
                Ok(())
            })?;
            tell(true, false, Duration::from_secs(3));
        }
        "yolo_off" => { edit(&|link| { link.yolo = None; Ok(()) })?; tell(true, false, Duration::from_secs(3)); }
        "start_folder" => { let folder = usable_folder(text("folder"))?; edit(&|l| { l.saved.start_folder = folder.clone(); l.instructed.clear(); Ok(()) })?; tell(true, false, Duration::from_secs(3)); }
        "add_folder" => { let folder = usable_folder(text("folder"))?; edit(&|l| l.add_folder(folder.clone(), "pc"))?; tell(true, false, Duration::from_secs(3)); }
        "remove_folder" => { let folder = PathBuf::from(text("folder")); edit(&|l| { l.saved.folders.retain(|f| f.path != folder && plain(&f.path) != text("folder")); Ok(()) })?; tell(true, false, Duration::from_secs(3)); }
        "remove_chat_folder" => { edit(&|l| { if let Some(list) = l.chat_folders.get_mut(text("conversation")) { list.retain(|f| plain(&f.path) != text("folder")); } Ok(()) })?; tell(true, false, Duration::from_secs(3)); }
        "notice_read" => { if let Ok(mut notice) = NOTICE.lock() { *notice = None; } }
        "go_on" => { edit(&|l| { l.saved.go_on(crate::pc::exact_time()); Ok(()) })?; tell(true, false, Duration::from_secs(3)); }
        "stop" => stop(None),
        _ => return Err("Unknown change".into()),
    }
    look_again();
    Ok(view())
}
impl Live {
    fn add_folder(&mut self, folder: PathBuf, from: &str) -> Result<(), String> {
        if self.saved.start_folder == folder || self.saved.folders.iter().any(|f| f.path == folder) { return Ok(()); }
        if self.saved.folders.len() >= ALLOWED_FOLDERS { return Err("Remove a folder from the list first; it holds 50.".into()); }
        self.saved.folders.push(Folder { path: folder, added_from: from.into(), at: crate::pc::now() });
        Ok(())
    }
    /// "For this chat" or "always for this folder". The folder is the one this PC worked out itself.
    pub fn widen(&mut self, r: &Request, verdict: &Verdict, always: bool, phone: Option<&str>, settings: &Path) -> Result<(), String> {
        let folder = verdict.ask.clone().filter(|a| a.reason == "outside").and_then(|a| a.folder)
            .ok_or("This can only be allowed once.")?;
        if always {
            let mut next = self.clone();
            next.add_folder(folder, if phone.is_some() { "phone" } else { "pc" })?;
            store(settings, &next.saved)?;
            *self = next;
        } else {
            let list = self.chat_folders.entry(r.conversation_id.clone()).or_default();
            if !list.iter().any(|f| f.path == folder) { list.push(ChatFolder { path: folder, phone: phone.map(String::from) }); }
        }
        Ok(())
    }
    /// A mode sent by a phone that may decide. None is a pause.
    pub fn from_phone(&mut self, mode: Option<LinkMode>, phone: &str, decision: &str, settings: &Path) -> bool {
        let mut next = self.clone();
        next.yolo = None;
        match mode {
            None => next.saved.paused_by = Some("phone".into()),
            // What was paused at the PC is only resumed at the PC.
            Some(_) if next.saved.paused_by.as_deref().is_some_and(|by| by != "phone") => return false,
            Some(LinkMode::Yolo) => { next.saved.paused_by = None; next.yolo = Some(Yolo { from: Some(phone.into()), decision: Some(decision.into()) }); }
            Some(mode) => { next.saved.paused_by = None; next.saved.mode = mode; }
        }
        if next.saved != self.saved && store(settings, &next.saved).is_err() { return false; }
        *self = next;
        true
    }
}

#[tauri::command]
pub async fn pc_link_get(window: tauri::WebviewWindow) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    tauri::async_runtime::spawn_blocking(view).await.map_err(|_| "This PC did not answer".into())
}
#[tauri::command]
pub async fn pc_link_set(window: tauri::WebviewWindow, state: tauri::State<'_, Arc<PortalState>>, change: Value) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || self::change(&state, &change)).await.map_err(|_| "This PC did not answer".to_string())?
}
#[tauri::command]
pub async fn pc_undo(window: tauri::WebviewWindow, request_id: String) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    tauri::async_runtime::spawn_blocking(move || take_back(&request_id)).await.map_err(|_| "This PC did not answer".to_string())?
}
/// The owner takes a change back: the agent hears it before its next answer.
fn take_back(id: &str) -> Result<Value, String> {
    let done = undo(&crate::pc::directory(), id)?;
    let at = crate::pc::exact_time();
    let server = fs::read(crate::pc::directory().join(format!("{id}.json"))).ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok()).and_then(|saved| saved["server"].as_str().map(String::from));
    let linked = crate::pc::host().lock().is_ok_and(|mut h| {
        if let Some(outcome) = h.outcomes.get_mut(id).filter(|_| done["again"] != true) { outcome["undo"] = json!("done"); }
        let here = belongs_here(&h, server.as_deref());
        if here { h.undone.insert(id.into(), at); }
        here
    });
    if linked { std::thread::spawn(|| tell(true, false, Duration::from_secs(5))); }
    // Bob hears that it was taken back; the person at the PC reads what is missing.
    if let Some(problem) = done["problem"].as_str() { return Err(problem.into()); }
    Ok(done)
}

// ---- results that Bob does not have yet ---------------------------------------------------

/// Which Bob a result belongs to.
pub(crate) fn server_mark(link: &Saved) -> String {
    crate::pc_sign::digest(json!([link.connection, link.lane, link.owner]).to_string().as_bytes())
}
/// A result goes only to the Bob that asked for the step.
pub(crate) fn belongs_here(h: &Host, server: Option<&str>) -> bool {
    server.is_some() && h.link.as_ref().map(|link| server_mark(&link.saved)).as_deref() == server
}
/// Switched on for another server: what waits for the first one stays in its files, and is looked up there again.
fn forget_others(h: &mut Host) {
    h.unsent.clear();
    h.undone.clear();
    h.refused.clear();
    if let Some(link) = h.link.as_mut() { link.looked_back = false; }
}
/// Change a stored result; an undo and a sent receipt may come at the same time.
pub(crate) fn amend(receipts: &Path, id: &str, change: impl FnOnce(&mut Value)) {
    static ONE: Mutex<()> = Mutex::new(());
    let _one = ONE.lock();
    let path = receipts.join(format!("{id}.json"));
    if let Some(mut saved) = fs::read(&path).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok()).filter(Value::is_object) {
        change(&mut saved);
        let _ = crate::pc::save(&path, &saved);
    }
}
fn stored_results(receipts: &Path, days: u64) -> Vec<(String, Value)> {
    fs::read_dir(receipts).into_iter().flatten().flatten().filter_map(|file| {
        let path = file.path();
        let meta = file.metadata().ok()?;
        let id = path.file_stem()?.to_str()?.to_owned();
        if path.extension().and_then(|s| s.to_str()) != Some("json") || id.len() != 32 || meta.len() > 2 * 1024 * 1024
            || meta.modified().ok()?.elapsed().is_ok_and(|age| age.as_secs() > days * 86400) { return None; }
        Some((id, serde_json::from_slice(&fs::read(&path).ok()?).ok()?))
    }).collect()
}
/// At the start: programs an earlier run left behind are ended, and a step it was in the middle of
/// gets its result. What cannot be ended is listed.
pub(crate) fn recover(receipts: &Path) -> Vec<Value> {
    let known = |id: &str| id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit()) && receipts.join(format!("{id}.json")).is_file();
    let alive = crate::pc_execute::end_marked(&known);
    let mut left = vec![];
    for (id, saved) in stored_results(receipts, UNDO_DAYS) {
        let still = alive.contains(&id);
        if still {
            let words = saved["request"]["args"]["argv"].as_array().and_then(|a| a.last()).and_then(Value::as_str).unwrap_or("");
            left.push(json!({"id": id, "conversation_id": saved["request"]["conversation_id"], "what": shown(&words.chars().take(200).collect::<String>())}));
        }
        if saved["result"].is_object() || !saved["request"].is_object() { continue; }
        let moved = fs::metadata(receipts.join(format!("{id}.moves"))).is_ok_and(|m| m.len() > 0);
        amend(receipts, &id, |saved| {
            let r = saved["request"].clone();
            saved["result"] = json!({"status": "unknown", "exit_code": null, "agent": r["agent"], "operation": r["operation"], "request_id": r["id"],
                "task_id": r["task_id"], "conversation_id": r["conversation_id"], "time": crate::pc::now(),
                "reason": if still { "Bob on this PC was closed in the middle of this step (a crash, a power cut or a restart). A program it had started still runs and could not be ended." }
                    else { "Bob on this PC was closed in the middle of this step (a crash, a power cut or a restart), so it may be half done. What it had started was ended." }});
            if moved { saved["result"]["undo"] = json!("possible"); }
        });
    }
    left
}
/// What could not be ended at the start: try again now and then, and drop what is gone.
fn end_left() {
    static LAST: Mutex<Option<std::time::Instant>> = Mutex::new(None);
    let ids: HashSet<String> = crate::pc::host().lock().map(|h| h.left_running.iter().filter_map(|row| row["id"].as_str().map(String::from)).collect()).unwrap_or_default();
    if ids.is_empty() || !LAST.lock().is_ok_and(|mut last| last.is_none_or(|at| at.elapsed().as_secs() > 5) && { *last = Some(std::time::Instant::now()); true }) { return; }
    let alive = crate::pc_execute::end_marked(&|id| ids.contains(id));
    if let Ok(mut h) = crate::pc::host().lock() { h.left_running.retain(|row| row["id"].as_str().is_some_and(|id| alive.contains(id))); }
}
/// After a start: which results and undone changes did Bob not confirm.
fn look_back(lane: &str, owner: &str, server: &str) {
    let mut found = (vec![], vec![]);
    for (id, saved) in stored_results(&crate::pc::directory(), OUTPUT_DAYS) {
        if saved["request"]["lane"] != lane || saved["request"]["owner"] != owner || saved["server"] != server { continue; }
        if saved["result"].is_object() && saved["recorded"].is_null() { found.0.push(id.clone()); }
        if let Some(at) = saved["undone_at"].as_f64().filter(|_| saved["undone_told"] != true) { found.1.push((id, at)); }
    }
    if let Ok(mut h) = crate::pc::host().lock() {
        for id in found.0 { if !h.running.contains_key(&id) { h.unsent.entry(id).or_insert((0, 0)); } }
        h.undone.extend(found.1);
    }
    GENERATION.fetch_add(1, Ordering::SeqCst);
}
/// Bob's answer to a receipt that will not change by sending it again.
fn final_answer(error: &str) -> bool {
    ["pc_task_ended", "pc_request_terminal", "pc_request_not_found", "native_host_changed", "invalid_native_receipt", "conversation_not_found"].iter().any(|code| error.contains(code))
}
/// Results that did not reach Bob go again, signed anew, until he has them. One at a time.
fn send_again(state: &Arc<PortalState>, h: &mut Host) {
    static SENDING: AtomicBool = AtomicBool::new(false);
    let now = crate::pc::now();
    let due: Vec<String> = h.unsent.iter().filter(|(_, (_, at))| *at <= now).map(|(id, _)| id.clone()).take(50).collect();
    if due.is_empty() || SENDING.swap(true, Ordering::SeqCst) { return; }
    let state = state.clone();
    std::thread::spawn(move || {
        for id in due {
            if !resend(&id, |op, frame| { ready_to_act()?; let _turn = turn(); state.pc_call(op, frame, true) }) { break; }
        }
        SENDING.store(false, Ordering::SeqCst);
        state.pc_changed();
    });
}
/// False when the line is gone, so that the rest waits too.
pub(crate) fn resend(id: &str, call: impl Fn(&str, Value) -> Result<Value, String>) -> bool {
    let receipts = crate::pc::directory();
    let saved = fs::read(receipts.join(format!("{id}.json"))).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok());
    let frame = crate::pc::host().lock().ok().and_then(|h| crate::pc::receipt_again(&h, saved.as_ref()?, &receipts));
    let reply = frame.map(|frame| call("pc.receipt", frame));
    let (recorded, over) = match &reply {
        None => (false, true),
        Some(Ok(value)) => (value["recorded"] == true, value["recorded"] == true),
        Some(Err(error)) => (false, final_answer(error)),
    };
    if over && reply.is_some() { amend(&receipts, id, |saved| saved["recorded"] = json!(recorded)); }
    if let Ok(mut h) = crate::pc::host().lock() {
        if over { h.unsent.remove(id); }
        else if let Some((tries, at)) = h.unsent.get_mut(id) {
            *tries += 1;
            *at = crate::pc::now() + (5u64 << (*tries).min(9));
        }
        if recorded { if let Some(row) = h.outcomes.get_mut(id) { row["server_receipt_recorded"] = json!(true); } }
    }
    over || matches!(&reply, Some(Err(error)) if error.contains("pc_"))
}

// ---- running one step, and taking it back -----------------------------------------------

/// Run a judged step. Before a file changes, its old bytes are kept beside the receipt.
pub(crate) fn execute(r: &Request, args: &Value, root: &Path, receipts: &Path, cancel: Arc<AtomicBool>) -> Value {
    let changes = matches!(r.operation.as_str(), "pc.write" | "pc.edit");
    let target = PathBuf::from(args["path"].as_str().unwrap_or(""));
    let before = changes.then(|| match fs::symlink_metadata(&target) {
        Ok(meta) if meta.is_file() && meta.len() <= UNDO_BYTES => fs::read(&target).ok().map(Some),
        Ok(_) => None,
        Err(_) => Some(None),
    }).flatten();
    let mut args = args.clone();
    // The chat, so that Stop there ends what its commands left running.
    if r.operation == "pc.run" { args["conversation"] = json!(r.conversation_id); }
    let seen = (r.operation == "pc.run").then(|| crate::pc_changed::look(Path::new(args["cwd"].as_str().unwrap_or("")))).flatten();
    let mut result = match r.operation.as_str() {
        "pc.window" => crate::page::step(r, &args, &cancel),
        "pc.app" => crate::pc_apps::step(r, &args, &cancel),
        "pc.files" => crate::pc_files::step(r, &args, receipts, &cancel),
        _ => crate::pc_execute::execute(&r.id, &r.operation, &args, root, receipts, cancel),
    };
    if let Some(seen) = seen { seen.note(&mut result); }
    if result["status"] == "done" {
        if let Some(before) = before {
            let kept = match before {
                Some(bytes) => write_private(&receipts.join(format!("{}.before", r.id)), &bytes),
                None => write_private(&receipts.join(format!("{}.created", r.id)), plain(&target).as_bytes()),
            };
            if kept.is_ok() { result["undo"] = json!("possible"); }
        }
        if changes || r.operation == "pc.read" { result["path"] = json!(plain(&target)); }
    }
    result
}
fn write_private(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let mut options = fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    { use std::os::unix::fs::OpenOptionsExt; options.mode(0o600); }
    std::io::Write::write_all(&mut options.open(path)?, bytes)
}
/// Put the file back as it was before this step, if nothing changed it since.
pub(crate) fn undo(receipts: &Path, id: &str) -> Result<Value, String> {
    static ONE: Mutex<()> = Mutex::new(());
    let _one = ONE.lock();
    if id.len() != 32 || !id.bytes().all(|b| b.is_ascii_hexdigit()) { return Err("Unknown step".into()); }
    let path = receipts.join(format!("{id}.json"));
    let saved: Value = fs::read(&path).ok().and_then(|b| serde_json::from_slice(&b).ok()).ok_or("The record of this step is gone, so it cannot be undone.")?;
    let result = &saved["result"];
    if result["undo"] == "done" { return Err("This step is already undone.".into()); }
    if saved["request"]["operation"] == "pc.files" { return undo_files(receipts, id, result["undo"] == "possible"); }
    let (Some(target), Some(after)) = (result["path"].as_str().map(PathBuf::from), result["sha256"].as_str()) else { return Err("This step cannot be undone.".into()) };
    if pc_policy::checked_path(&plain(&target)).ok().as_deref().map(plain) != Some(plain(&target)) {
        return Err("The place of this file changed, so nothing was put back.".into());
    }
    let now = fs::read(&target).map_err(|_| "The file is gone, so nothing was put back.")?;
    if crate::pc_sign::digest(&now) != after { return Err("The file changed after this step, so nothing was put back.".into()); }
    let (before, created) = (receipts.join(format!("{id}.before")), receipts.join(format!("{id}.created")));
    if created.is_file() {
        fs::remove_file(&target).map_err(|_| "The new file could not be removed.")?;
    } else {
        let bytes = fs::read(&before).map_err(|_| "The old version is no longer kept (14 days), so it cannot be undone.")?;
        crate::pc_execute::put_back(&target, &bytes)?;
    }
    let at = crate::pc::exact_time();
    amend(receipts, id, |saved| {
        saved["result"]["undo"] = json!("done");
        saved["undone_at"] = json!(at);
    });
    let _ = fs::remove_file(before);
    let _ = fs::remove_file(created);
    Ok(json!({"undone": true, "path": plain(&target)}))
}
/// Moved files go back where they were. What could not go back can be tried again.
fn undo_files(receipts: &Path, id: &str, possible: bool) -> Result<Value, String> {
    if !possible { return Err("This step cannot be undone.".into()); }
    let moves = receipts.join(format!("{id}.moves"));
    let (back, left) = crate::pc_files::put_back(&moves)?;
    let why = left.first().map(|(path, why)| format!("{}: {why}", shown(path))).unwrap_or_default();
    if back == 0 { return Err(format!("Nothing was put back. {why}")); }
    let again = moves.exists();
    let at = crate::pc::exact_time();
    amend(receipts, id, |saved| {
        saved["result"]["undo"] = json!(if again { "possible" } else { "done" });
        saved["undone_at"] = json!(at);
    });
    let mut done = json!({"undone": true, "back": back});
    if !left.is_empty() {
        done["problem"] = json!(format!("{back} {} back. {} not. {why}{}", if back == 1 { "is" } else { "are" },
            if left.len() == 1 { "1 is".into() } else { format!("{} are", left.len()) }, if again { " Press Undo again to try the rest." } else { "" }));
    }
    done["again"] = json!(again);
    Ok(done)
}
/// Bob's own notes about steps do not stay for ever: the output of commands for a week, the results
/// and what an undo needs for two.
fn tidy(receipts: &Path) {
    let running: HashSet<String> = crate::pc::host().lock().map(|h| h.running.keys().cloned().collect()).unwrap_or_default();
    for file in fs::read_dir(receipts).into_iter().flatten().flatten() {
        let path = file.path();
        let days = match path.extension().and_then(|s| s.to_str()) {
            Some("stdout" | "stderr" | "tmp") => OUTPUT_DAYS,
            Some("before" | "created" | "moves" | "json") => UNDO_DAYS,
            _ => continue,
        };
        if path.file_stem().and_then(|s| s.to_str()).is_some_and(|id| running.contains(id)) { continue; }
        let old = file.metadata().and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).is_some_and(|age| age.as_secs() > days * 86400);
        if old { let _ = fs::remove_file(path); }
    }
}

/// Tests that stop everything, or need what they started to stay, take turns.
#[cfg(test)]
pub(crate) fn stop_test_alone() -> std::sync::MutexGuard<'static, ()> {
    static ALONE: Mutex<()> = Mutex::new(());
    ALONE.lock().unwrap_or_else(|e| e.into_inner())
}

#[cfg(test)]
#[path = "pc_link_tests.rs"]
mod tests;
#[cfg(test)]
#[path = "pc_engine_test.rs"]
pub(crate) mod engine;
