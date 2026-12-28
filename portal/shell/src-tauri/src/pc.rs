//! PC authority belongs to this native process. WSL has a request queue only.
use crate::{
    pc_policy,
    pc_sign::{digest, Signer},
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    fs,
    io::Write,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, OnceLock,
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::State;

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub id: String,
    pub task_id: String,
    pub operation: String,
    pub args: Value,
    pub args_sha256: String,
    pub expires_at: f64,
    pub lane: String,
    pub owner: String,
    pub agent: String,
    pub principal: String,
    pub conversation_id: String,
    pub credential_epoch: i64,
}
/// FB F3: field shapes for the paged read, search and edit (the core validates the same).
fn args_ok(op: &str, a: &Value) -> bool {
    let Some(o) = a.as_object() else { return false };
    let text = |k: &str| o.get(k).is_some_and(|v| v.is_string());
    let opt = |k: &str, f: &dyn Fn(&Value) -> bool| o.get(k).map_or(true, |v| v.is_null() || f(v));
    let int = |lo: u64, hi: u64| move |v: &Value| v.as_u64().is_some_and(|n| (lo..=hi).contains(&n));
    let allowed = |keys: &[&str]| o.keys().all(|k| keys.contains(&k.as_str()));
    match op {
        "pc.read" => allowed(&["path", "offset", "limit"]) && text("path")
            && opt("offset", &int(1, u32::MAX as u64)) && opt("limit", &int(1, 2000)),
        "pc.search" => allowed(&["path", "pattern", "literal", "glob", "mode", "context", "case_insensitive", "offset", "limit"])
            && text("path") && o["pattern"].as_str().is_some_and(|p| !p.is_empty() && p.len() <= 1000)
            && opt("literal", &|v| v.is_boolean()) && opt("case_insensitive", &|v| v.is_boolean())
            && opt("glob", &|v| v.as_str().is_some_and(|g| !g.is_empty() && g.len() <= 200))
            && opt("mode", &|v| matches!(v.as_str(), Some("content" | "files" | "count")))
            && opt("context", &int(0, 5)) && opt("offset", &int(0, u32::MAX as u64)) && opt("limit", &int(1, 2000)),
        "pc.edit" => allowed(&["path", "old", "new", "replace_all"]) && text("path")
            && o["old"].as_str().is_some_and(|s| !s.is_empty()) && text("new")
            && opt("replace_all", &|v| v.is_boolean()),
        _ => true,
    }
}
impl Request {
    fn key(&self) -> String {
        TaskBinding::from(self).key()
    }
    fn validate(&self) -> bool {
        let id = |s: &str| s.len() == 32 && s.bytes().all(|c| c.is_ascii_hexdigit());
        let label = |s: &str| !s.is_empty() && s.len() <= 256 && !s.chars().any(char::is_control);
        id(&self.id)
            && id(&self.task_id)
            && label(&self.lane)
            && label(&self.owner)
            && label(&self.agent)
            && label(&self.principal)
            && uuid::Uuid::parse_str(&self.conversation_id).is_ok()
            && self.credential_epoch >= 0
            && self.expires_at.is_finite()
            && self.args_sha256
                == digest(&serde_json::to_vec(&json!([self.operation, self.args])).unwrap())
            && matches!(
                self.operation.as_str(),
                "pc.run" | "pc.read" | "pc.write" | "pc.list" | "pc.open" | "pc.info" | "pc.local"
                    | "pc.search" | "pc.edit"
            )
            && self.args.as_object().is_some_and(|o| o.len() <= if self.operation == "pc.search" { 9 } else { 5 })
            && args_ok(&self.operation, &self.args)
            && (self.operation != "pc.info" || self.args.as_object().is_some_and(|o| o.is_empty()))
            && (self.operation != "pc.local" || crate::local_pc::validate(&self.args).is_ok())
            && self.args.to_string().len() < 192 * 1024
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum PhoneChannel {
    Telegram,
    Discord,
    App,
}
impl PhoneChannel {
    fn name(self) -> &'static str {
        match self {
            Self::Telegram => "Telegram",
            Self::Discord => "Discord",
            Self::App => "App",
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
struct PhoneOrigin {
    channel: PhoneChannel,
    decided_at: f64,
}

#[derive(Clone, Debug, Deserialize)]
struct PhoneDecision {
    decision: String,
    principal: String,
    account_id_stated: String,
    #[serde(flatten)]
    origin: PhoneOrigin,
}

#[derive(Clone, Debug, Deserialize)]
struct DecisionRecord {
    id: String,
    task_id: String,
    args_sha256: String,
    operation: String,
    state: String,
    expires_at: f64,
    agent: String,
    conversation_id: String,
    phone_decision: PhoneDecision,
}
impl DecisionRecord {
    fn valid(&self) -> bool {
        let hex = |s: &str, len| s.len() == len && s.bytes().all(|b| b.is_ascii_hexdigit());
        let label = |s: &str| !s.is_empty() && s.len() <= 256 && !s.chars().any(char::is_control);
        hex(&self.id, 32)
            && hex(&self.task_id, 32)
            && hex(&self.args_sha256, 64)
            && matches!(self.operation.as_str(), "pc.run" | "pc.read" | "pc.write" | "pc.list" | "pc.open" | "pc.info" | "pc.local" | "pc.search" | "pc.edit")
            && uuid::Uuid::parse_str(&self.conversation_id).is_ok()
            && label(&self.agent)
            && label(&self.phone_decision.principal)
            && label(&self.phone_decision.account_id_stated)
            && self.expires_at.is_finite()
            && self.phone_decision.origin.decided_at > 0.0
            && self.phone_decision.origin.decided_at <= self.expires_at
            && matches!(
                (self.state.as_str(), self.phone_decision.decision.as_str()),
                ("pending", "allow_once") | ("denied", "deny")
            )
    }

    fn matches(&self, r: &Request) -> bool {
        self.id == r.id
            && self.task_id == r.task_id
            && self.args_sha256 == r.args_sha256
            && self.operation == r.operation
            && self.agent == r.agent
            && self.conversation_id == r.conversation_id
            && self.expires_at == r.expires_at
    }
}

#[derive(Clone, Copy)]
enum Decision<'a> {
    AllowOnce,
    AllowTask,
    Deny,
    Automatic,
    PhoneOnce(&'a DecisionRecord),
}
impl Decision<'_> {
    fn name(self) -> &'static str {
        match self {
            Self::AllowOnce => "allow_once",
            Self::AllowTask => "allow_task",
            Self::Deny => "deny",
            Self::Automatic => "automatic",
            Self::PhoneOnce(_) => "phone_once",
        }
    }
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    Suggest,
    Approve,
    Auto,
    Yolo,
}
#[derive(Clone, Debug)]
struct TaskBinding {
    agent: String,
    principal: String,
    conversation_id: String,
    task_id: String,
    lane: String,
    owner: String,
    credential_epoch: i64,
}

impl TaskBinding {
    fn key(&self) -> String {
        json!([self.agent, self.principal, self.conversation_id, self.task_id,
               self.lane, self.owner, self.credential_epoch]).to_string()
    }

    fn owner_assistant(&self) -> bool {
        self.agent == "assistant" && self.principal == self.owner
    }

    fn scope(&self) -> String {
        phone_scope(&self.lane, &self.owner, self.credential_epoch)
    }
}

impl From<&Request> for TaskBinding {
    fn from(request: &Request) -> Self {
        Self {
            agent: request.agent.clone(), principal: request.principal.clone(),
            conversation_id: request.conversation_id.clone(), task_id: request.task_id.clone(),
            lane: request.lane.clone(), owner: request.owner.clone(),
            credential_epoch: request.credential_epoch,
        }
    }
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ModeOrigin {
    channel: PhoneChannel,
    principal: String,
    link_generation: String,
    pairing_generation: String,
    account_id_stated: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ModeDecision {
    id: String,
    task_id: String,
    agent: String,
    principal: String,
    conversation_id: String,
    mode: String,
    folder: Option<String>,
    native_session: String,
    native_revision: u64,
    created_at: f64,
    expires_at: f64,
    confirmed_at: Option<f64>,
    origin: ModeOrigin,
}

const MODE_CLOCK_SKEW_SECONDS: f64 = 30.0;

fn hex_id(s: &str) -> bool {
    s.len() == 32 && s.bytes().all(|byte| byte.is_ascii_hexdigit())
}

impl ModeDecision {
    fn mode(&self) -> Option<Option<Mode>> {
        match self.mode.as_str() {
            "approve" => Some(Some(Mode::Approve)),
            "auto" => Some(Some(Mode::Auto)),
            "yolo" => Some(Some(Mode::Yolo)),
            "off" => Some(None),
            _ => None,
        }
    }

    fn target(&self, value: &Value, tick: f64) -> Option<TaskBinding> {
        let lane = value["lane"].as_str()?;
        let owner = value["owner"].as_str()?;
        let credential_epoch = value["credential_epoch"].as_i64()?;
        let channel = self.origin.channel.name().to_ascii_lowercase();
        let mode = self.mode()?;
        // The service runs in WSL, whose clock can run ahead of Windows for a while after the PC
        // wakes. A decision stamped a little in the future is still the owner's; refusing it
        // would make /pc silently do nothing. The expiry stays strict.
        let ahead = tick + MODE_CLOCK_SKEW_SECONDS;
        let timely = self.created_at > 0.0 && self.created_at <= ahead
            && self.expires_at > tick && self.expires_at - self.created_at <= 90.001;
        let confirmed = self.confirmed_at.is_some_and(|time| {
            self.created_at <= time && time <= ahead && time < self.expires_at
        });
        if !hex_id(&self.id) || !hex_id(&self.task_id) || !timely
            || self.agent != "assistant" || self.principal != owner
            || self.origin.principal != format!("channel:{channel}:{owner}")
            || self.origin.link_generation.is_empty() || !hex_id(&self.origin.pairing_generation)
            || !self.origin.account_id_stated.parse::<u64>().is_ok_and(|id| id > 0 && id < 1 << 63)
            || uuid::Uuid::parse_str(&self.conversation_id).is_err() || credential_epoch < 0
            || (mode == Some(Mode::Yolo) && !confirmed)
            || (mode != Some(Mode::Yolo) && self.confirmed_at.is_some())
            || (mode.is_some() && !self.folder.as_deref().is_some_and(|s| !s.trim().is_empty() && s.len() <= 4096))
            || (mode.is_none() && self.folder.is_some())
        {
            return None;
        }
        Some(TaskBinding {
            agent: self.agent.clone(), principal: self.principal.clone(),
            conversation_id: self.conversation_id.clone(), task_id: self.task_id.clone(),
            lane: lane.into(), owner: owner.into(), credential_epoch,
        })
    }
}

#[derive(Clone, Debug, Serialize)]
struct GrantOrigin {
    #[serde(skip)]
    id: String,
    #[serde(flatten)]
    phone: PhoneOrigin,
}

#[derive(Default)]
struct ModeSync {
    session: OnceLock<String>,
    revisions: HashMap<String, u64>,
    recent: HashMap<String, (u64, PathBuf)>,
    acknowledgements: HashMap<String, &'static str>,
    enabled: bool,
}

impl ModeSync {
    fn session(&self) -> &str {
        self.session.get_or_init(|| uuid::Uuid::new_v4().simple().to_string())
    }

    fn revision(&self, conversation: &str) -> u64 {
        self.revisions.get(conversation).copied().unwrap_or(0)
    }

    fn bump(&mut self, conversation: &str) {
        *self.revisions.entry(conversation.into()).or_default() += 1;
    }
}

impl Host {
    fn mode_report(&self, enabled: bool) -> Value {
        let active = self.grants.values().filter(|grant| {
            grant.active(now()) && grant.task.owner_assistant()
                && self.phone_scope.as_deref() == Some(grant.task.scope().as_str())
        });
        let mut conversations = serde_json::Map::new();
        for grant in active {
            let conversation = &grant.task.conversation_id;
            conversations.insert(conversation.clone(), json!({
                "revision": self.mode_sync.revision(conversation),
                "last_folder": self.mode_sync.recent.get(conversation).map(|(_, path)| display_folder(path)),
                "grant": {"mode": grant.mode, "folder": (!grant.root.as_os_str().is_empty()).then(|| display_folder(&grant.root)),
                          "until": grant.until, "origin_id": grant.origin.as_ref().map(|origin| &origin.id)}
            }));
        }
        let mut known: Vec<_> = self.mode_sync.revisions.keys().collect();
        known.sort_by_key(|key| std::cmp::Reverse(self.mode_sync.recent.get(*key).map(|(time, _)| *time)));
        for conversation in known {
            if conversations.len() >= 50 {
                break;
            }
            conversations.entry(conversation.clone()).or_insert_with(|| json!({
                "revision": self.mode_sync.revision(conversation),
                "last_folder": self.mode_sync.recent.get(conversation).map(|(_, path)| display_folder(path))
            }));
        }
        // Prefer older bounded records only after live grants and recent native choices.
        let conversations: serde_json::Map<_, _> = conversations.into_iter().take(50).collect();
        let acks: HashMap<_, _> = self.mode_sync.acknowledgements.iter().take(50).collect();
        json!({"session": self.mode_sync.session(), "enabled": enabled,
               "conversations": conversations, "acks": acks, "scope": self.phone_scope})
    }

    fn remove_phone_grants(&mut self, ids: Option<&[Value]>) {
        self.grants.retain(|_, grant| !grant.origin.as_ref().is_some_and(|origin| {
            ids.is_none_or(|ids| ids.iter().any(|id| id == &origin.id))
        }));
        for (request, grant) in &self.phone_grant_running {
            if ids.is_none_or(|ids| ids.iter().any(|id| id == grant)) {
                if let Some((_, cancel)) = self.running.get(request) {
                    cancel.store(true, Ordering::SeqCst);
                }
            }
        }
    }

    fn apply_mode_sync(&mut self, value: &Value, enabled: bool) {
        self.mode_sync.enabled = enabled;
        if !enabled || !value["mode_sync"].is_object() {
            self.remove_phone_grants(None);
        }
        let sync = &value["mode_sync"];
        if let Some(ids) = sync["revoked"].as_array().filter(|ids| ids.len() <= 50) {
            self.remove_phone_grants(Some(ids));
        }
        if let Some(ids) = sync["acknowledged"].as_array().filter(|ids| ids.len() <= 50) {
            for id in ids.iter().filter_map(Value::as_str) {
                self.mode_sync.acknowledgements.remove(id);
            }
        }
        let Some(rows) = sync["decisions"].as_array().filter(|rows| rows.len() <= 50) else { return; };
        for row in rows {
            let Ok(decision) = serde_json::from_value::<ModeDecision>(row.clone()) else { continue; };
            if !hex_id(&decision.id) || self.mode_sync.acknowledgements.contains_key(&decision.id)
                || decision.native_session != self.mode_sync.session()
            {
                continue;
            }
            let active = &sync["tasks"][&decision.task_id];
            let applied = enabled && active["conversation_id"] == decision.conversation_id
                && active["agent"] == decision.agent && active["principal"] == decision.principal
                && decision.target(value, unix_time().as_secs_f64())
                    .is_some_and(|target| self.apply_phone_mode(&target, &decision));
            self.mode_sync.acknowledgements.insert(decision.id, if applied { "applied" } else { "refused" });
        }
    }

    fn apply_phone_mode(&mut self, task: &TaskBinding, decision: &ModeDecision) -> bool {
        if self.ended.contains(&task.task_id) || self.tainted.contains(&task.task_id)
            || decision.native_revision != self.mode_sync.revision(&task.conversation_id)
        {
            return false;
        }
        if let Some(Some(mode)) = decision.mode() {
            let origin = GrantOrigin {
                id: decision.id.clone(),
                phone: PhoneOrigin { channel: decision.origin.channel,
                    decided_at: decision.confirmed_at.unwrap_or(decision.created_at) },
            };
            if self.mode(task, mode, decision.folder.as_deref().unwrap_or_default(),
                         decision.confirmed_at.is_some(), Some(origin)).is_err() {
                return false;
            }
        } else {
            let owner_task = |candidate: &TaskBinding| {
                candidate.lane == task.lane && candidate.owner == task.owner
                    && candidate.principal == task.owner && candidate.credential_epoch == task.credential_epoch
                    && candidate.conversation_id == task.conversation_id
            };
            let mut revoked: HashSet<_> = self.grants.values().filter(|grant| owner_task(&grant.task))
                .map(|grant| grant.task.task_id.clone()).collect();
            revoked.extend(self.pending.values().map(TaskBinding::from)
                .filter(owner_task).map(|task| task.task_id));
            self.grants.retain(|_, grant| !revoked.contains(&grant.task.task_id));
            self.mode_sync.bump(&task.conversation_id);
            for (running_task, cancel) in self.running.values() {
                if revoked.contains(running_task) {
                    cancel.store(true, Ordering::SeqCst);
                }
            }
            return true;
        }
        for (running_task, cancel) in self.running.values() {
            if *running_task == task.task_id {
                cancel.store(true, Ordering::SeqCst);
            }
        }
        true
    }
}

#[derive(Clone, Serialize)]
struct Grant {
    mode: Mode,
    root: PathBuf,
    until: u64,
    #[serde(skip)]
    deadline: Instant,
    actions: HashSet<String>,
    #[serde(skip)]
    task: TaskBinding,
    #[serde(skip)]
    origin: Option<GrantOrigin>,
}
impl Grant {
    fn active(&self, tick: u64) -> bool {
        tick < self.until && Instant::now() < self.deadline
    }
}
fn unix_time() -> Duration {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
}
fn display_folder(path: &Path) -> String {
    let value = path.to_string_lossy();
    value.strip_prefix(r"\\?\").unwrap_or(&value).to_owned()
}
fn now() -> u64 {
    unix_time().as_secs()
}
#[derive(Default)]
struct Host {
    pending: HashMap<String, Request>,
    grants: HashMap<String, Grant>,
    ended: HashSet<String>,
    tainted: HashSet<String>,
    running: HashMap<String, (String, Arc<AtomicBool>)>,
    outcomes: HashMap<String, Value>,
    phone_cards: HashMap<String, (PhoneOrigin, Option<String>)>,
    phone_review: HashMap<String, String>,
    phone_pickup: HashSet<String>,
    mode_sync: ModeSync,
    phone_grant_running: HashMap<String, String>,
    receipt_authorization: bool,
    phone_scope: Option<String>,
    phone_outcome_scopes: HashMap<String, String>,
    /// The server's plain descriptions, by request ID. Shown only, never part of a decision.
    request_about: Value,
    mode_about: Value,
    session_generation: u64,
    signer: Option<Signer>,
    recovered_scopes: HashSet<String>,
}
static HOST: OnceLock<Mutex<Host>> = OnceLock::new();
static SIGNER_INIT: Mutex<()> = Mutex::new(());
fn host() -> &'static Mutex<Host> {
    HOST.get_or_init(|| Mutex::new(Host::default()))
}
fn directory() -> PathBuf {
    crate::portal::data_root().join("pc-receipts")
}
fn save(path: &Path, value: &Value) -> Result<(), String> {
    fs::create_dir_all(path.parent().ok_or("Missing receipt directory")?)
        .map_err(|_| "Cannot create native receipt directory")?;
    let temp = path.with_extension(format!("{}.tmp", uuid::Uuid::new_v4()));
    let mut file = fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(&temp)
        .map_err(|_| "Cannot create native receipt")?;
    file.write_all(&serde_json::to_vec_pretty(value).map_err(|_| "Invalid native receipt")?)
        .and_then(|_| file.sync_all())
        .map_err(|_| "Cannot persist native receipt")?;
    drop(file);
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
                wide(&temp).as_ptr(),
                wide(path).as_ptr(),
                MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
            )
        } == 0
        {
            return Err("Cannot commit native receipt".into());
        }
    }
    #[cfg(not(windows))]
    fs::rename(temp, path).map_err(|_| "Cannot commit native receipt")?;
    Ok(())
}
fn settings_path() -> PathBuf {
    crate::portal::data_root().join("pc-settings.json")
}

fn phone_scope(lane: &str, owner: &str, epoch: i64) -> String {
    json!([lane, owner, epoch]).to_string()
}

fn phone_approvals_enabled(path: &Path) -> bool {
    match fs::read(path) {
        Ok(bytes) => serde_json::from_slice::<Value>(&bytes)
            .ok()
            .filter(Value::is_object)
            .is_some_and(|settings| {
                settings.get("phone_approvals").map_or(true, |value| value == true)
            }),
        Err(error) => error.kind() == std::io::ErrorKind::NotFound,
    }
}

fn signed(
    h: &Host,
    kind: &str,
    r: &Request,
    result: Option<(Value, &Value)>,
    decision: Decision<'_>,
) -> Result<Value, String> {
    let signer = h
        .signer
        .as_ref()
        .ok_or("Native signer has not been initialized")?;
    let mut payload = json!({"kind":kind,"request_id":r.id,"task_id":r.task_id,"args_sha256":r.args_sha256,
        "host_id":digest(&signer.public_blob),"iat":now(),"exp":now()+60,"nonce":uuid::Uuid::new_v4().simple().to_string()});
    if let Some((result, authority)) = result {
        payload["result"] = result;
        if h.receipt_authorization {
            payload["authorization"] = json!({
                "decision": authority["decision"], "mode": authority["mode"],
                "channel": authority["channel"], "decided_at_ms": authority["decided_at_ms"]
            });
        }
    }
    if kind == "pc.claim" {
        if matches!(decision, Decision::PhoneOnce(_)) {
            payload["authorization"] = json!("phone_once");
        }
        if matches!(decision, Decision::Automatic) {
            if let Some(origin) = h.grants.get(&r.key()).and_then(|grant| grant.origin.as_ref()) {
                payload["grant_decision_id"] = json!(origin.id);
            }
        }
    }
    Ok(json!({"contract_version":2,"signature":signer.sign(&payload)?,"payload":payload}))
}
fn action_key(r: &Request) -> String {
    if r.operation == "pc.local" {
        return crate::local_pc::action_key(&r.args);
    }
    r.operation.clone()
}
impl Host {
    fn phone_eligible(&self, r: &Request, record: &DecisionRecord, receipts: &Path) -> bool {
        record.valid()
            && record.state == "pending"
            && record.matches(r)
            && r.validate()
            && r.expires_at > unix_time().as_secs_f64()
            && !self.ended.contains(&r.task_id)
            && !self.running.contains_key(&r.id)
            && !self.outcomes.contains_key(&r.id)
            && !receipts.join(format!("{}.json", r.id)).try_exists().unwrap_or(true)
    }

    fn phone_root(&self, r: &Request) -> Result<PathBuf, String> {
        if r.operation == "pc.info" || r.operation == "pc.local" {
            return pc_policy::protected(&r.operation, &r.args, None)
                .map_or_else(|| Ok(PathBuf::new()), |reason| Err(reason.into()));
        }
        let checked = |raw| pc_policy::checked_path(raw)
            .map_err(|why| format!("Windows could not use the requested path. {why}."));
        let raw = r.args[if r.operation == "pc.run" { "cwd" } else { "path" }]
            .as_str().unwrap_or_default();
        if r.operation == "pc.open" && (raw.starts_with("https://") || raw.starts_with("http://")) {
            if let Some(reason) = pc_policy::protected(&r.operation, &r.args, None) {
                return Err(reason.into());
            }
            return self.grants.get(&r.key()).filter(|g| g.active(now()) && g.root.is_dir())
                .map(|g| Ok(g.root.clone())).unwrap_or_else(|| {
                    fs::canonicalize(std::env::temp_dir()).map_err(|_| "Native temp directory unavailable".into())
                });
        }
        let path = checked(raw)?;
        let folder = if matches!(r.operation.as_str(), "pc.run" | "pc.list") || r.operation == "pc.search" && path.is_dir() {
            path.as_path()
        } else {
            path.parent().ok_or("The requested file needs an existing parent folder.")?
        };
        if !folder.is_dir() {
            return Err("The requested folder must be an existing directory.".into());
        }
        let root = match self.grants.get(&r.key()).filter(|g| {
            g.active(now()) && !g.root.as_os_str().is_empty() && pc_policy::in_root(&path, &g.root)
        }) {
            Some(grant) => grant.root.clone(),
            None => folder.to_path_buf(),
        };
        // The resolved path has passed checked_path, including its ancestors.
        // Screen it too, since a working folder or a canonical spelling can
        // name a protected location independently of the command text.
        if let Some(reason) = pc_policy::protected(&r.operation, &r.args, Some(&root))
            .or_else(|| pc_policy::protected("pc.read", &json!({"path":path}), Some(&root)))
        {
            return Err(reason.into());
        }
        Ok(root)
    }

    fn revoke_task(&mut self, task: &str) {
        self.ended.insert(task.into());
        self.grants.retain(|_, grant| grant.task.task_id != task);
        for (id, cancel) in self.running.values() {
            if id == task {
                cancel.store(true, Ordering::SeqCst);
            }
        }
    }
    fn automatic(&self, r: &Request, tick: u64) -> bool {
        if self.ended.contains(&r.task_id) || self.tainted.contains(&r.task_id) {
            return false;
        }
        let Some(g) = self.grants.get(&r.key()).filter(|g| g.active(tick)) else {
            return false;
        };
        if r.operation == "pc.info" {
            return r.args.as_object().is_some_and(|o| o.is_empty())
                && (matches!(g.mode, Mode::Auto | Mode::Yolo)
                    || g.mode == Mode::Approve && g.actions.contains("pc.info"));
        }
        // Local models (LT5): status is a read like the hardware summary; start, stop, test and
        // bench are reversible and need yolo or an earlier "Allow for this task" for that action;
        // install always asks.
        if r.operation == "pc.local" {
            if pc_policy::protected(&r.operation, &r.args, None).is_some() {
                return false;
            }
            return g.mode == Mode::Yolo
                || crate::local_pc::is_read(&r.args) && g.mode == Mode::Auto
                || g.actions.contains(&action_key(r));
        }
        // A hardware-only grant never supplies filesystem authority.
        if g.root.as_os_str().is_empty() { return false; }
        if pc_policy::protected(&r.operation, &r.args, Some(&g.root)).is_some() {
            return false;
        }
        let raw = r.args[if r.operation == "pc.run" {
            "cwd"
        } else {
            "path"
        }]
        .as_str()
        .unwrap_or("");
        if !raw.starts_with("https://") && !raw.starts_with("http://") {
            let Ok(path) = pc_policy::checked_path(raw) else {
                return false;
            };
            if !pc_policy::in_root(&path, &g.root) {
                return false;
            }
            let mut resolved = r.args.clone();
            resolved["path"] = json!(path);
            if pc_policy::protected(&r.operation, &resolved, Some(&g.root)).is_some() {
                return false;
            }
        }
        g.mode == Mode::Yolo
            || g.mode == Mode::Auto
                && (matches!(r.operation.as_str(), "pc.read" | "pc.list" | "pc.search")
                    || g.actions.contains(&action_key(r)))
    }
    fn mode(&mut self, task: &TaskBinding, mode: Mode, root: &str, ack: bool, origin: Option<GrantOrigin>) -> Result<(), String> {
        if self.ended.contains(&task.task_id) {
            return Err("This task ended. Request a new task.".into());
        }
        if mode == Mode::Yolo && !ack {
            return Err("PC yolo needs its own native risk acknowledgement".into());
        }
        let root = if root.is_empty() { PathBuf::new() } else { pc_policy::checked_path(root)? };
        if !root.as_os_str().is_empty() && !root.is_dir() {
            return Err("Choose an existing task folder".into());
        }
        if task.principal == task.owner {
            self.mode_sync.bump(&task.conversation_id);
            if task.owner_assistant() && !root.as_os_str().is_empty() {
                self.mode_sync.recent.insert(task.conversation_id.clone(), (now(), root.clone()));
            }
        }
        self.grants.insert(
            task.key(),
            Grant {
                mode,
                root,
                until: now() + if mode == Mode::Yolo { 1800 } else { 7200 },
                deadline: Instant::now()
                    + Duration::from_secs(if mode == Mode::Yolo { 1800 } else { 7200 }),
                actions: HashSet::new(),
                task: task.clone(),
                origin,
            },
        );
        self.tainted.remove(&task.task_id);
        Ok(())
    }
}
pub(crate) fn revoke_all() {
    if let Ok(mut h) = host().lock() {
        for (_, cancel) in h.running.values() {
            cancel.store(true, Ordering::SeqCst);
        }
        h.grants.clear();
        h.mode_sync = ModeSync::default();
        h.session_generation += 1;
        h.phone_scope = None;
        h.phone_cards.clear();
        let tasks: Vec<_> = h.pending.values().map(|r| r.task_id.clone()).collect();
        h.ended.extend(tasks);
    }
}
pub(crate) fn revoke_conversation(conversation: &str) {
    if let Ok(mut h) = host().lock() {
        h.mode_sync.bump(conversation);
        let tasks: HashSet<_> = h.pending.values()
            .filter(|r| r.conversation_id == conversation).map(|r| r.task_id.clone())
            .chain(h.grants.values().filter(|g| g.task.conversation_id == conversation)
                .map(|g| g.task.task_id.clone()))
            .collect();
        for task in tasks {
            h.revoke_task(&task);
        }
    }
}
fn native_action(
    state: &crate::portal::PortalState,
    id: &str,
    decision: Decision<'_>,
    root_override: Option<&str>,
) -> Result<Value, String> {
    crate::portal::local_model_lane()?;
    {
        let h = host().lock().map_err(|_| "Native PC state is busy")?;
        let r = h.pending.get(id).ok_or("PC request is no longer pending")?;
        if !r.validate() || h.ended.contains(&r.task_id) {
            return Err("A valid native PC decision on an active task is required".into());
        }
    }
    // Enrollment may wait for WSL; never hold the grant/cancellation mutex then.
    {
        let _initializing = SIGNER_INIT
            .lock()
            .map_err(|_| "Native signer initialization failed")?;
        let needs = host()
            .lock()
            .map_err(|_| "Native PC state is busy")?
            .signer
            .is_none();
        if needs {
            let signer = Signer::new()?;
            crate::pc_sign::enroll(&signer)?;
            host().lock().map_err(|_| "Native PC state is busy")?.signer = Some(signer);
        }
    }
    perform_action(host(), &directory(), id, decision, root_override,
        |op, frame| state.pc_call(op, frame, true))
}

fn perform_action(
    host: &Mutex<Host>,
    receipts: &Path,
    id: &str,
    decision: Decision<'_>,
    root_override: Option<&str>,
    call: impl Fn(&str, Value) -> Result<Value, String>,
) -> Result<Value, String> {
    let (r, root, cancel, claim, authority) = {
        let mut h = host.lock().map_err(|_| "Native PC state is busy")?;
        let r = h
            .pending
            .get(id)
            .ok_or("PC request is no longer pending")?
            .clone();
        if !r.validate() || h.ended.contains(&r.task_id) {
            return Err("PC task ended or request is invalid".into());
        }
        if h.outcomes.contains_key(id) || h.running.contains_key(id) {
            return Err("This request already has a native receipt. It cannot run again.".into());
        }
        if matches!(decision, Decision::Automatic)
            && (h.phone_cards.contains_key(id) || !h.automatic(&r, now()))
        {
            return Err("A native approval is required".into());
        }
        let root = if let Decision::PhoneOnce(record) = decision {
            if !h.mode_sync.enabled || !h.phone_eligible(&r, record, receipts) {
                return Err("This phone approval no longer matches an active PC request.".into());
            }
            h.phone_root(&r)?
        } else if r.operation == "pc.info" || r.operation == "pc.local" {
            h.grants.get(&r.key()).map(|g| g.root.clone()).unwrap_or_default()
        } else if matches!(decision, Decision::Deny) {
            fs::canonicalize(std::env::temp_dir())
                .map_err(|_| "Native temp directory unavailable")?
        } else if let Some(raw) = root_override {
            pc_policy::checked_path(raw)?
        } else {
            h.grants
                .get(&r.key())
                .map(|g| g.root.clone())
                .ok_or("Choose the task folder in the native card")?
        };
        if r.operation != "pc.info" && r.operation != "pc.local" && !root.is_dir() {
            return Err("Choose an existing task folder".into());
        }
        let path = receipts.join(format!("{}.json", r.id));
        if path.exists() {
            h.tainted.insert(r.task_id.clone());
            return Err(
                "A native receipt already exists. Inspect it; this mutation is never replayed."
                    .into(),
            );
        }
        let claim = signed(&h, "pc.claim", &r, None, decision)?;
        let mut authority = json!({"decision":decision.name(),"decided_at_ms":unix_time().as_millis() as u64,"mode":h.grants.get(&r.key()).filter(|g|g.active(now())).map(|g|g.mode).unwrap_or(Mode::Approve),
            "grant_until":h.grants.get(&r.key()).map(|g|g.until),"agent":r.agent,"task_id":r.task_id,"task_folder":root});
        if let Decision::PhoneOnce(record) = decision {
            authority["channel"] = json!(record.phone_decision.origin.channel);
            authority["decided_at"] = json!(record.phone_decision.origin.decided_at);
            authority["decided_at_ms"] = json!((record.phone_decision.origin.decided_at * 1000.0) as u64);
        }
        if claim["payload"]["grant_decision_id"].is_string() {
            if let Some(origin) = h.grants.get(&r.key()).and_then(|grant| grant.origin.as_ref()) {
                authority["channel"] = json!(origin.phone.channel);
            }
        }
        let cancel = Arc::new(AtomicBool::new(false));
        save(
            &path,
            &json!({"request":r,"authorization":authority,"status":"unknown","stage":"claiming","time":now(),"note":"Crash or lost reply never authorizes replay"}),
        )?;
        h.running
            .insert(id.into(), (r.task_id.clone(), cancel.clone()));
        if let Some(grant_id) = claim["payload"]["grant_decision_id"].as_str() {
            h.phone_grant_running.insert(r.id.clone(), grant_id.to_owned());
        }
        if !matches!(decision, Decision::PhoneOnce(_)) {
            h.phone_cards.remove(id);
            h.phone_pickup.remove(id);
        }
        if matches!(decision, Decision::AllowTask)
            && pc_policy::protected(&r.operation, &r.args, Some(&root)).is_none()
        {
            let hardware_only = r.operation == "pc.info" || r.operation == "pc.local";
            if hardware_only && !h.grants.contains_key(&r.key()) {
                h.mode(&TaskBinding::from(&r), Mode::Approve, "", false, None)?;
            }
            if let Some(grant) = h.grants.get_mut(&r.key()).filter(|g| g.mode == Mode::Auto || hardware_only) {
                if grant.root != root {
                    grant.root = root.clone();
                    grant.actions.clear();
                }
                grant.actions.insert(action_key(&r));
            }
        }
        (r, root, cancel, claim, authority)
    };
    let claim_result = call("pc.claim", claim.clone());
    // WSL reply latency cannot extend a host grant. Recheck after the signed
    // claim round trip, immediately before any Windows effect.
    let automatic_current = !matches!(decision, Decision::Automatic)
        || host
            .lock()
            .map(|h| h.automatic(&r, now()))
            .unwrap_or(false);
    let mut result = if !matches!(claim_result,Ok(ref v) if v["claimed"]==true&&v["request_id"]==r.id)
    {
        json!({"status":"unknown","reason":"Native claim was not established. No PC action was dispatched; inspect the queue before proposing another action."})
    } else if r.expires_at <= unix_time().as_secs_f64() {
        json!({"status":"expired","reason":"The request expired before execution"})
    } else if cancel.load(Ordering::SeqCst) {
        json!({"status":"stopped","reason":"The native task was stopped before dispatch"})
    } else if !automatic_current {
        json!({"status":"expired","reason":"The native PC grant ended before dispatch. Request a fresh native grant."})
    } else if matches!(decision, Decision::Deny) {
        json!({"status":"denied","reason":"Denied in the native Windows app"})
    } else if r.operation == "pc.edit" && edit_changed_since_card(&r) {
        json!({"status":"failed","exit_code":null,
               "reason":"preimage_conflict: the file changed after the approval card was shown. Read it again and request the edit again."})
    } else {
        crate::pc_execute::execute(&r.id, &r.operation, &r.args, &root, receipts, cancel)
    };
    result["agent"] = json!(r.agent);
    result["operation"] = json!(r.operation);
    result["request_id"] = json!(r.id);
    result["task_id"] = json!(r.task_id);
    result["conversation_id"] = json!(r.conversation_id);
    result["time"] = json!(now());
    let path = receipts.join(format!("{}.json", r.id));
    let frame = {
        let mut h = host.lock().map_err(|_| "Native PC state unavailable")?;
        h.running.remove(&r.id);
        h.phone_grant_running.remove(&r.id);
        if result["status"] == "unknown"
            || result["reason"]
                .as_str()
                .is_some_and(|s| s.starts_with("preimage_conflict"))
        {
            h.tainted.insert(r.task_id.clone());
            if !matches!(decision, Decision::PhoneOnce(_)) {
                h.grants.remove(&r.key());
            }
        }
        let mut wire = result.clone();
        if serde_json::to_vec(&wire)
            .map_err(|_| "Invalid native output")?
            .len()
            > 128 * 1024
        {
            if let Some(content) = wire["content"].as_str() {
                wire["content"] = json!(content.chars().take(8192).collect::<String>());
            }
            if let Some(entries) = wire["entries"].as_array() {
                wire["entries"] = json!(entries.iter().take(100).cloned().collect::<Vec<_>>());
            }
            wire["truncated_for_broker"] = json!(true);
            wire["full_native_receipt"] = json!(path);
        }
        let frame = signed(&h, "pc.receipt", &r, Some((wire, &authority)), decision)?;
        save(
            &path,
            &json!({"request":r,"authorization":authority,"decision":decision.name(),"task_folder":root,"claim":claim,"signed_receipt":frame,
            "public_blob":crate::pc_sign::hex(&h.signer.as_ref().unwrap().public_blob),"result":result,"time":now()}),
        )?;
        result["receipt_path"] = json!(path);
        add_phone_outcome(&mut result, &authority);
        h.remember_phone_scope(&r, &result);
        h.outcomes.insert(r.id.clone(), result.clone());
        frame
    };
    if claim_result.is_ok() {
        let recorded = matches!(call("pc.receipt", frame),Ok(ref value) if value["recorded"]==true && value["request_id"]==r.id);
        result["server_receipt_recorded"] = json!(recorded);
        if let Ok(mut h) = host.lock() {
            h.outcomes.insert(r.id.clone(), result.clone());
        }
    }
    Ok(result)
}

fn add_phone_outcome(result: &mut Value, authority: &Value) {
    if authority["decision"] == "phone_once" {
        if let Ok(origin) = serde_json::from_value::<PhoneOrigin>(authority.clone()) {
            result["phone_approval"] = json!(origin);
        }
    }
}
fn decision_records(value: &Value) -> impl Iterator<Item = DecisionRecord> + '_ {
    value["request_decisions"]
        .as_array()
        .filter(|rows| rows.len() <= 100)
        .into_iter()
        .flatten()
        .filter_map(|row| serde_json::from_value::<DecisionRecord>(row.clone()).ok())
        .filter(DecisionRecord::valid)
}

impl Host {
    fn remember_phone_scope(&mut self, r: &Request, outcome: &Value) {
        if outcome.get("phone_approval").is_some() {
            self.phone_outcome_scopes.insert(
                r.id.clone(),
                phone_scope(&r.lane, &r.owner, r.credential_epoch),
            );
        }
    }
}

fn request_scope(r: &Request, value: &Value) -> bool {
    value["lane"] == r.lane
        && value["owner"] == r.owner
        && value["credential_epoch"] == r.credential_epoch
}

fn apply_queue(
    h: &mut Host,
    value: &Value,
    receipts: &Path,
    enabled: bool,
) -> Result<(Vec<String>, Vec<DecisionRecord>), String> {
    let rows = value["requests"]
        .as_array()
        .filter(|v| v.len() <= 50)
        .ok_or("Invalid PC queue")?;
    let mut native_rows = HashMap::new();
    for raw in rows {
        let r: Request =
            serde_json::from_value(raw.clone()).map_err(|_| "Invalid native PC request")?;
        if !r.validate() || !request_scope(&r, value) {
            return Err("PC identity binding is invalid".into());
        }
        native_rows.insert(r.id.clone(), r);
    }
    let incoming_scope = match (
        value["lane"].as_str(),
        value["owner"].as_str(),
        value["credential_epoch"].as_i64(),
    ) {
        (Some(lane), Some(owner), Some(epoch))
            if !lane.is_empty() && !owner.is_empty() && epoch >= 0 =>
        {
            Some(phone_scope(lane, owner, epoch))
        }
        _ => None,
    };

    if h.phone_scope.is_some() && h.phone_scope != incoming_scope {
        h.remove_phone_grants(None);
        h.mode_sync = ModeSync::default();
    }
    h.phone_scope = incoming_scope;
    h.receipt_authorization = value["receipt_authorization"] == true;
    h.request_about = value["request_about"].clone();
    h.mode_about = value["mode_sync"]["about"].clone();
    let scope = json!([value["lane"], value["owner"]]).to_string();
    if h.recovered_scopes.insert(scope) {
        if let Ok(files) = fs::read_dir(receipts) {
            for file in files.flatten().take(1000) {
                let path = file.path();
                if path.extension().and_then(|s| s.to_str()) != Some("json")
                    || file
                        .metadata()
                        .map(|m| m.len() > 2 * 1024 * 1024)
                        .unwrap_or(true)
                {
                    continue;
                }
                let Some(saved) = fs::read(&path)
                    .ok()
                    .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
                else {
                    continue;
                };
                let Ok(r) = serde_json::from_value::<Request>(saved["request"].clone()) else {
                    continue;
                };
                if !r.validate()
                    || saved["request"]["lane"] != value["lane"]
                    || saved["request"]["owner"] != value["owner"]
                {
                    continue;
                }
                let mut result = if saved["result"].is_object() {
                    saved["result"].clone()
                } else {
                    json!({"status":"unknown","reason":"Interrupted native request. Inspect this receipt; nothing will be replayed."})
                };
                result["receipt_path"] = json!(path);
                result["agent"] = json!(r.agent);
                result["operation"] = json!(r.operation);
                result["conversation_id"] = json!(r.conversation_id);
                result["task_id"] = json!(r.task_id);
                result["time"] = saved["time"].clone();
                add_phone_outcome(&mut result, &saved["authorization"]);
                if !h.outcomes.contains_key(&r.id) {
                    h.remember_phone_scope(&r, &result);
                }
                if result["status"] == "unknown" {
                    h.tainted.insert(r.task_id);
                }
                h.outcomes.entry(r.id).or_insert(result);
            }
        }
    }
    let expired: Vec<_> = h
        .pending
        .values()
        .filter(|r| {
            r.expires_at <= now() as f64
                && !h.running.contains_key(&r.id)
                && !h.outcomes.contains_key(&r.id)
        })
        .cloned()
        .collect();
    for r in expired {
        h.outcomes.insert(r.id.clone(),json!({"status":"expired","agent":r.agent,"conversation_id":r.conversation_id,"task_id":r.task_id,"time":now(),"operation":r.operation,"reason":"Request expired; it was not dispatched."}));
    }
    if let Some(ended) = value["ended_tasks"].as_array() {
        for task in ended.iter().filter_map(Value::as_str) {
            h.revoke_task(task);
            let stopped: Vec<_> = h
                .pending
                .values()
                .filter(|r| {
                    r.task_id == task
                        && !h.outcomes.contains_key(&r.id)
                        && !h.running.contains_key(&r.id)
                })
                .cloned()
                .collect();
            for r in stopped {
                h.outcomes.insert(r.id.clone(),json!({"status":"stopped","agent":r.agent,"operation":r.operation,"conversation_id":r.conversation_id,"task_id":r.task_id,"time":now(),"reason":"Task ended before dispatch."}));
            }
        }
    }
    for r in native_rows.values() {
        if r.expires_at <= now() as f64
            || h.ended.contains(&r.task_id)
            || h.outcomes.contains_key(&r.id)
        {
            continue;
        }
        if h.running.contains_key(&r.id) {
            continue;
        }
        let receipt = receipts.join(format!("{}.json", r.id));
        if receipt.exists() {
            let saved = fs::read(&receipt)
                .ok()
                .and_then(|v| serde_json::from_slice::<Value>(&v).ok());
            let mut outcome=saved.as_ref().and_then(|v|v.get("result").cloned()).unwrap_or(json!({"status":"unknown","reason":"Interrupted native request; inspect its receipt. Nothing will be replayed."}));
            if let Some(saved) = &saved {
                add_phone_outcome(&mut outcome, &saved["authorization"]);
            }
            h.remember_phone_scope(r, &outcome);
            if outcome["status"] == "unknown" {
                h.tainted.insert(r.task_id.clone());
                if outcome.get("phone_approval").is_none() {
                    h.grants.remove(&r.key());
                }
            }
            h.outcomes.insert(r.id.clone(), outcome);
            continue;
        }
        h.pending.insert(r.id.clone(), r.clone());
    }

    h.apply_mode_sync(value, enabled);
    h.phone_cards.retain(|id, _| h.phone_pickup.contains(id));
    h.phone_review
        .retain(|id, _| h.pending.contains_key(id) && !h.outcomes.contains_key(id));
    let mut phone = Vec::new();
    let current_scope = h.phone_scope.clone();
    for record in decision_records(value).filter(|_| current_scope.is_some()) {
        let origin = record.phone_decision.origin;
        if record.state == "denied" {
            if native_rows.contains_key(&record.id)
                || h.running.contains_key(&record.id)
                || h.pending
                    .get(&record.id)
                    .is_some_and(|r| !request_scope(r, value) || !record.matches(r))
            {
                continue;
            }
            let Some(time) = chrono::DateTime::from_timestamp(origin.decided_at as i64, 0) else {
                continue;
            };
            let local = time.with_timezone(&chrono::Local).format("%H:%M");
            let mut outcome = json!({
                "status":"denied", "reason":format!("Rejected from {} at {local}.", origin.channel.name()),
                "operation":record.operation, "agent":record.agent, "task_id":record.task_id,
                "conversation_id":record.conversation_id, "time":origin.decided_at,
                "phone_rejection":origin,
            });
            if let Some(path) = h
                .outcomes
                .get(&record.id)
                .and_then(|prior| prior.get("receipt_path"))
            {
                outcome["receipt_path"] = path.clone();
            }
            h.outcomes.insert(record.id.clone(), outcome);
            h.phone_outcome_scopes
                .insert(record.id.clone(), current_scope.clone().unwrap());
            h.pending.remove(&record.id);
            h.phone_review.remove(&record.id);
            continue;
        }
        let Some(r) = native_rows.get(&record.id) else {
            continue;
        };
        if h.phone_pickup.contains(&r.id) || !h.phone_eligible(r, &record, receipts) {
            continue;
        }
        let reason = if !enabled {
            Some("phone approvals are turned off on this PC.".into())
        } else if let Some(reason) = h.phone_review.get(&r.id) {
            Some(reason.clone())
        } else {
            h.phone_root(r).err().inspect(|reason| {
                h.phone_review.insert(r.id.clone(), reason.clone());
            })
        };
        if reason.is_none() {
            h.phone_pickup.insert(r.id.clone());
            phone.push(record);
        }
        h.phone_cards.insert(r.id.clone(), (origin, reason));
    }
    let automatic = native_rows
        .values()
        .filter(|r| {
            h.pending.contains_key(&r.id)
                && !h.phone_cards.contains_key(&r.id)
                && !h.running.contains_key(&r.id)
                && !h.outcomes.contains_key(&r.id)
                && r.expires_at > now() as f64
                && h.automatic(r, now())
        })
        .map(|r| r.id.clone())
        .collect();
    Ok((automatic, phone))
}

/// Per request: the diff shown on the card and the file's sha256 when it was computed.
type EditSeen = (Option<String>, Option<String>);
fn edit_cache() -> &'static Mutex<HashMap<String, EditSeen>> {
    static CACHE: OnceLock<Mutex<HashMap<String, EditSeen>>> = OnceLock::new();
    CACHE.get_or_init(Default::default)
}

/// The diff an edit would make now, computed once per request (the card is polled).
fn edit_preview(r: &Request) -> Option<String> {
    let mut map = edit_cache().lock().ok()?;
    if map.len() > 64 {
        map.clear();
    }
    map.entry(r.id.clone())
        .or_insert_with(|| (crate::pc_execute::edit_preview(&r.args), crate::pc_execute::file_digest(&r.args)))
        .0
        .clone()
}

/// An approved edit runs only on the file the owner saw on its card.
fn edit_changed_since_card(r: &Request) -> bool {
    let seen = edit_cache().lock().ok().and_then(|map| map.get(&r.id).map(|(_, digest)| digest.clone()));
    match seen {
        Some(Some(digest)) => crate::pc_execute::file_digest(&r.args).as_deref() != Some(digest.as_str()),
        _ => false,
    }
}

fn queue_view(h: &Host) -> Value {
    let mode_grants: Vec<_> = h.grants.values().filter(|grant| grant.active(now()) && grant.task.owner_assistant()
        && h.phone_scope.as_deref() == Some(grant.task.scope().as_str()))
        .map(|grant| json!({"conversation_id": grant.task.conversation_id, "mode": grant.mode,
            "folder": display_folder(&grant.root), "until": grant.until, "phone_origin": grant.origin})).collect();
    let rows:Vec<_>=h.pending.values().filter(|r|!h.outcomes.contains_key(&r.id)&&!h.ended.contains(&r.task_id)).map(|r|{
        let grant=h.grants.get(&r.key()).filter(|g|g.active(now()));
        let mut card = json!({"request":r,"mode":grant.map(|g|g.mode).unwrap_or(Mode::Approve),"root":grant.map(|g|g.root.clone()),
            "until":grant.map(|g|g.until),"protected_reason":pc_policy::protected(&r.operation,&r.args,grant.map(|g|g.root.as_path())),"running":h.running.contains_key(&r.id) || h.phone_pickup.contains(&r.id)});
        if let Some((origin, reason)) = h.phone_cards.get(&r.id) {
            card["phone_approval"] = json!({"channel":origin.channel,"decided_at":origin.decided_at,"review_reason":reason});
        }
        if r.operation == "pc.edit" && card["protected_reason"].is_null() {
            card["preview"] = json!(edit_preview(r));
        }
        card
    }).collect();
    let mut seen = HashSet::new();
    let tasks: Vec<_> = h.pending.values().filter(|r| !h.ended.contains(&r.task_id) && seen.insert(r.key())).map(|r| {
        let g=h.grants.get(&r.key()).filter(|g|g.active(now()));
        json!({"request":r,"mode":g.map(|g|g.mode).unwrap_or(Mode::Approve),"root":g.map(|g|g.root.clone()),"until":g.map(|g|g.until),"protected_reason":null,"running":false})
    }).collect();
    // UI-only association data: signed broker receipts remain unchanged.
    let outcomes: HashMap<_, _> = h
        .outcomes
        .iter()
        .filter(|(id, _)| {
            h.phone_outcome_scopes
                .get(*id)
                .is_none_or(|scope| h.phone_scope.as_ref() == Some(scope))
        })
        .map(|(id, result)| {
            let mut row = result.clone();
            if let Some(request) = h.pending.get(id) {
                row["request_args"] = request.args.clone();
            }
            (id.clone(), row)
        })
        .collect();
    json!({"requests":rows,"outcomes":outcomes,"tasks":tasks,"mode_grants":mode_grants,
        "request_about":h.request_about,"mode_sync":{"about":h.mode_about}})
}

struct PollStamp {
    at: Instant,
    generation: u64,
    delay: Duration,
    background: bool,
    success: bool,
}
static LAST_POLL: Mutex<Option<PollStamp>> = Mutex::new(None);

fn poll(state: &Arc<crate::portal::PortalState>, background: bool) -> Result<Value, String> {
    let (automatic, phone) = {
        // Actions on this PC only exist when Bob runs on this PC. On a server connection there is
        // nothing to ask for, which is an empty list and not a failed check.
        if !crate::portal::connected_to_this_pc()? {
            return Ok(json!({"requests": [], "outcomes": {}, "tasks": []}));
        }
        crate::portal::local_model_lane()?;
        let mut last = LAST_POLL
            .lock()
            .map_err(|_| "Native PC polling unavailable")?;
        let enabled = phone_approvals_enabled(&settings_path());
        let (generation, report) = {
            let h = host().lock().map_err(|_| "Native PC state unavailable")?;
            (h.session_generation, h.mode_report(enabled))
        };
        if let Some(stamp) = last.as_ref().filter(|stamp| stamp.generation == generation) {
            if background && stamp.at.elapsed() < stamp.delay {
                return Ok(Value::Null);
            }
            if !background
                && stamp.background
                && stamp.success
                && stamp.at.elapsed() < Duration::from_secs(2)
            {
                let h = host().lock().map_err(|_| "Native PC state unavailable")?;
                return Ok(queue_view(&h));
            }
        }
        let result = state.pc_call("pc.pending", json!({"contract_version":2,"mode_sync":report}), false)
            .or_else(|error| {
                if error.contains("invalid_args") || error.contains("422") {
                    state.pc_call("pc.pending", json!({"contract_version":2}), false)
                } else {
                    Err(error)
                }
            });
        let mut h = host().lock().map_err(|_| "Native PC state unavailable")?;
        if h.session_generation != generation {
            return Err("The PC session changed while checking requests.".into());
        }
        let result = result.and_then(|value| {
            if background && value.get("request_decisions").is_none() {
                return Ok(None);
            }
            apply_queue(
                &mut h,
                &value,
                &directory(),
                phone_approvals_enabled(&settings_path()),
            )
            .map(Some)
        });
        let waiting = !h.mode_sync.acknowledgements.is_empty() || h.pending.values().any(|r| {
            !h.outcomes.contains_key(&r.id)
                && !h.ended.contains(&r.task_id)
                && (h.running.contains_key(&r.id) || r.expires_at > now() as f64)
        });
        *last = Some(PollStamp {
            at: Instant::now(),
            generation,
            delay: Duration::from_secs(if waiting { 5 } else { 15 }),
            background,
            success: matches!(result, Ok(Some(_))),
        });
        let Some(jobs) = result? else {
            return Ok(Value::Null);
        };
        jobs
    };
    for record in phone {
        let state = state.clone();
        tauri::async_runtime::spawn_blocking(move || {
            let approval = native_action(&state, &record.id, Decision::PhoneOnce(&record), None);
            if let Ok(mut h) = host().lock() {
                h.phone_pickup.remove(&record.id);
                if approval.is_err() && !h.outcomes.contains_key(&record.id)
                    && !h.running.contains_key(&record.id)
                {
                    if let Some(r) = h.pending.get(&record.id) {
                        let reason = h.phone_root(r).err().unwrap_or_else(|| {
                            "Windows could not prepare the native claim.".into()
                        });
                        h.phone_review.insert(record.id.clone(), reason.clone());
                        h.phone_cards
                            .insert(record.id, (record.phone_decision.origin, Some(reason)));
                    }
                }
            }
        });
    }
    let state = state.clone();
    let run_automatic = move || {
        for id in automatic {
            let _ = native_action(&state, &id, Decision::Automatic, None);
        }
    };
    if background {
        tauri::async_runtime::spawn_blocking(run_automatic);
        return Ok(Value::Null);
    }
    run_automatic();
    let h = host().lock().map_err(|_| "Native PC state unavailable")?;
    Ok(queue_view(&h))
}

#[cfg(windows)]
pub(crate) fn start_background_poll(
    state: Arc<crate::portal::PortalState>,
    closing: &'static AtomicBool,
) {
    // The Windows webview may throttle timers while hidden. Share its poll
    // clock so a healthy foreground timer does not generate a second feed read.
    std::thread::spawn(move || {
        while !closing.load(Ordering::SeqCst) {
            if state.pc_has_live_link() {
                let _ = poll(&state, true);
            }
            std::thread::sleep(Duration::from_secs(1));
        }
    });
}
#[tauri::command]
pub async fn pc_poll(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<crate::portal::PortalState>>,
) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || poll(&state, false))
        .await
        .map_err(|_| "PC poll failed")?
}
#[tauri::command]
pub async fn pc_decide(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<crate::portal::PortalState>>,
    request_id: String,
    decision: String,
    task_folder: String,
) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    let decision = match decision.as_str() {
        "allow_once" => Decision::AllowOnce,
        "allow_task" => Decision::AllowTask,
        "deny" => Decision::Deny,
        "automatic" => Decision::Automatic,
        _ => return Err("Invalid native PC decision".into()),
    };
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        native_action(&state, &request_id, decision, Some(&task_folder))
    })
    .await
    .map_err(|_| "PC action failed")?
}

#[tauri::command]
pub fn pc_phone_approvals(
    window: tauri::WebviewWindow,
    enabled: Option<bool>,
) -> Result<bool, String> {
    crate::runtime::main_window(&window)?;
    let path = settings_path();
    if let Some(enabled) = enabled {
        let mut h = host().lock().map_err(|_| "Native PC state unavailable")?;
        save(&path, &json!({"phone_approvals":enabled}))
            .map_err(|_| "Could not save phone approvals on this PC.")?;
        if h.mode_sync.enabled != enabled {
            h.mode_sync.session.take();
            h.mode_sync.enabled = enabled;
        }
        if !enabled {
            h.remove_phone_grants(None);
        }
    }
    Ok(phone_approvals_enabled(&path))
}
#[tauri::command]
pub fn pc_set_mode(
    window: tauri::WebviewWindow,
    request_id: String,
    mode: Mode,
    task_folder: String,
    yolo_acknowledged: bool,
) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    let mut h = host().lock().map_err(|_| "Native PC state unavailable")?;
    let r = h
        .pending
        .get(&request_id)
        .ok_or("Choose a current native PC request")?
        .clone();
    // A native mode change revokes the previous grant. Only this explicit IPC sets it.
    h.grants.remove(&r.key());
    for (task, cancel) in h.running.values() {
        if *task == r.task_id {
            cancel.store(true, Ordering::SeqCst);
        }
    }
    let task = TaskBinding::from(&r);
    let no_folder = r.operation == "pc.info" || r.operation == "pc.local";
    if !no_folder && task_folder.trim().is_empty() {
        return Err("Choose an existing task folder".into());
    }
    // A hardware or Local request may still carry a folder for Auto or Yolo (2026-12-02), so the
    // listings and commands that follow it in the task do not ask again.
    h.mode(&task, mode, if no_folder && task_folder.trim().is_empty() { "" } else { &task_folder },
           yolo_acknowledged, None)?;
    Ok(json!({"mode":mode,"until":h.grants[&r.key()].until}))
}
#[tauri::command]
pub async fn pc_revoke(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<crate::portal::PortalState>>,
    conversation_id: Option<String>,
) -> Result<Value, String> {
    crate::runtime::main_window(&window)?;
    if let Some(conversation) = conversation_id {
        revoke_conversation(&conversation);
        let state = state.inner().clone();
        let _ = tauri::async_runtime::spawn_blocking(move || {
            state.pc_call(
                "pc.end",
                json!({"contract_version":2,"conversation_id":conversation}),
                true,
            )
        })
        .await;
    } else {
        revoke_all();
    }
    Ok(json!({"revoked":true}))
}

#[cfg(test)]
#[path = "pc_phone_tests.rs"]
mod phone_tests;

#[cfg(test)]
mod tests {
    use super::*;
    fn request(path: &Path) -> Request {
        let args = json!({"path":path,"content":"hello","preimage_sha256":null});
        let operation = "pc.write".to_string();
        Request {
            id: "a".repeat(32),
            task_id: "b".repeat(32),
            args_sha256: digest(&serde_json::to_vec(&json!([operation, args])).unwrap()),
            args,
            operation,
            expires_at: (now() + 600) as f64,
            lane: "lane".into(),
            owner: "dad".into(),
            agent: "assistant".into(),
            principal: "dad".into(),
            conversation_id: uuid::Uuid::new_v4().to_string(),
            credential_epoch: 1,
        }
    }
    fn with(r: &Request, op: &str, args: Value) -> Request {
        let mut r = r.clone();
        r.operation = op.into();
        r.args = args;
        r.args_sha256 = digest(&serde_json::to_vec(&json!([r.operation, r.args])).unwrap());
        r
    }
    #[test]
    fn search_edit_and_paged_read_validate_and_follow_the_mode() {
        let root = std::env::temp_dir().join(format!("bob-pc-mode-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        let file = root.join("a.txt");
        fs::write(&file, "one\n").unwrap();
        let base = request(&file);
        for (op, args, valid) in [
            ("pc.read", json!({"path":file,"offset":1,"limit":2000}), true),
            ("pc.read", json!({"path":file,"limit":2001}), false),
            ("pc.read", json!({"path":file,"offset":0}), false),
            ("pc.read", json!({"path":file,"extra":1}), false),
            ("pc.search", json!({"path":root,"pattern":"x","literal":true,"glob":"*.rs","mode":"count",
                "context":5,"case_insensitive":false,"offset":0,"limit":10}), true),
            ("pc.search", json!({"path":root,"pattern":""}), false),
            ("pc.search", json!({"path":root,"pattern":"x","mode":"lines"}), false),
            ("pc.search", json!({"path":root,"pattern":"x","context":6}), false),
            ("pc.edit", json!({"path":file,"old":"one","new":"two","replace_all":true}), true),
            ("pc.edit", json!({"path":file,"old":"","new":"two"}), false),
            ("pc.edit", json!({"path":file,"old":"one"}), false),
        ] {
            assert_eq!(with(&base, op, args.clone()).validate(), valid, "{op} {args}");
        }
        let read = with(&base, "pc.read", json!({"path":file,"offset":1}));
        let search = with(&base, "pc.search", json!({"path":root,"pattern":"one"}));
        let edit = with(&base, "pc.edit", json!({"path":file,"old":"one","new":"two"}));
        let mut h = Host::default();
        for (mode, reads, edits) in [(Mode::Approve,false,false),(Mode::Auto,true,false),(Mode::Yolo,true,true)] {
            h.mode(&TaskBinding::from(&base), mode, root.to_str().unwrap(), mode == Mode::Yolo, None).unwrap();
            assert_eq!(h.automatic(&read, now()), reads, "read {mode:?}");
            assert_eq!(h.automatic(&search, now()), reads, "search {mode:?}");
            assert_eq!(h.automatic(&edit, now()), edits, "edit {mode:?}");
        }
        h.mode(&TaskBinding::from(&base), Mode::Auto, root.to_str().unwrap(), false, None).unwrap();
        h.grants.get_mut(&base.key()).unwrap().actions.insert("pc.edit".into());
        assert!(h.automatic(&edit, now()), "Allow for this task covers later edits, as for writes");
        // A search outside the task folder is never automatic.
        let outside = with(&base, "pc.search", json!({"path":std::env::temp_dir(),"pattern":"one"}));
        assert!(!h.automatic(&outside, now()));
        // The card preview shows the diff the edit would make.
        assert!(edit_preview(&edit).unwrap().contains("-one\n+two\n"));
        // An approved edit refuses to run on a file that changed after its card was shown.
        assert!(!edit_changed_since_card(&edit));
        fs::write(&file, "one\nchanged by someone else\n").unwrap();
        assert!(edit_changed_since_card(&edit));
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn hardware_validation_and_scoped_authority() {
        let mut r = request(&std::env::temp_dir());
        r.operation = "pc.info".into();
        for (args, valid) in [(json!({}), true), (json!({"path":"C:\\"}), false), (json!([]), false), (Value::Null, false)] {
            r.args = args;
            r.args_sha256 = digest(&serde_json::to_vec(&json!([r.operation, r.args])).unwrap());
            assert_eq!(r.validate(), valid);
        }
        r.args = json!({});
        r.args_sha256 = digest(&serde_json::to_vec(&json!([r.operation, r.args])).unwrap());
        let mut h = Host::default();
        assert!(!h.automatic(&r, now()), "no grant");
        for (mode, automatic) in [(Mode::Suggest,false),(Mode::Approve,false),(Mode::Auto,true),(Mode::Yolo,true)] {
            h.mode(&TaskBinding::from(&r), mode, "", mode == Mode::Yolo, None).unwrap();
            assert_eq!(h.automatic(&r, now()), automatic, "{mode:?}");
            let mut other = r.clone(); other.agent = "builder".into();
            assert!(!h.automatic(&other, now()), "another agent");
            other = r.clone(); other.task_id = "f".repeat(32);
            assert!(!h.automatic(&other, now()), "another task");
            other = r.clone(); other.conversation_id = uuid::Uuid::new_v4().to_string();
            assert!(!h.automatic(&other, now()), "another conversation");
            other = r.clone(); other.operation = "pc.list".into(); other.args = json!({"path":std::env::temp_dir()});
            assert!(!h.automatic(&other, now()), "hardware-only grant cannot authorize paths");
            assert!(!h.automatic(&r, now()+7201), "expired");
        }
        h.mode(&TaskBinding::from(&r), Mode::Approve, "", false, None).unwrap();
        h.grants.get_mut(&r.key()).unwrap().actions.insert("pc.info".into());
        assert!(h.automatic(&r, now()), "explicit Allow for this task covers hardware only");
        h.tainted.insert(r.task_id.clone()); assert!(!h.automatic(&r, now()));
        h.tainted.clear(); h.pending.insert(r.id.clone(), r.clone()); h.revoke_task(&r.task_id);
        assert!(!h.automatic(&r, now()), "revoked");
    }
    #[test]
    fn local_model_requests_follow_the_mode_per_action_and_install_always_asks() {
        let mut r = request(&std::env::temp_dir());
        r.operation = "pc.local".into();
        let set = |r: &mut Request, args: Value| {
            r.args = args;
            r.args_sha256 = digest(&serde_json::to_vec(&json!([r.operation, r.args])).unwrap());
        };
        for (args, valid) in [
            (json!({"action":"status"}), true),
            (json!({"action":"bench","engine":"llamacpp-1","model":"q","bench":"speed-short"}), true),
            (json!({"action":"status","path":"C:\\"}), false),
            (json!({"action":"format"}), false),
            (json!({}), false),
        ] {
            set(&mut r, args);
            assert_eq!(r.validate(), valid);
        }
        let status = { let mut s = r.clone(); set(&mut s, json!({"action":"status"})); s };
        let test = { let mut s = r.clone(); set(&mut s, json!({"action":"test","engine":"llamacpp-1","model":"q"})); s };
        let install = { let mut s = r.clone(); set(&mut s, json!({"action":"install","flavour":"cpu"})); s };
        let mut h = Host::default();
        for (mode, status_auto, test_auto) in [(Mode::Suggest,false,false),(Mode::Approve,false,false),(Mode::Auto,true,false),(Mode::Yolo,true,true)] {
            h.mode(&TaskBinding::from(&r), mode, "", mode == Mode::Yolo, None).unwrap();
            assert_eq!(h.automatic(&status, now()), status_auto, "status {mode:?}");
            assert_eq!(h.automatic(&test, now()), test_auto, "test {mode:?}");
            assert!(!h.automatic(&install, now()), "install never runs by itself, even in {mode:?}");
            let mut other = status.clone(); other.operation = "pc.list".into(); other.args = json!({"path":std::env::temp_dir()});
            assert!(!h.automatic(&other, now()), "a local grant never authorizes paths");
        }
        // LT6-C: reading the OpenDeck list is a read; linking one follows the mode like start.
        let list = { let mut s = r.clone(); set(&mut s, json!({"action":"link"})); s };
        let link = { let mut s = r.clone(); set(&mut s, json!({"action":"link","plugin":"local.myengine.toggle"})); s };
        assert!(list.validate() && link.validate());
        for (mode, list_auto, link_auto) in [(Mode::Approve,false,false),(Mode::Auto,true,false),(Mode::Yolo,true,true)] {
            h.mode(&TaskBinding::from(&r), mode, "", mode == Mode::Yolo, None).unwrap();
            assert_eq!((h.automatic(&list, now()), h.automatic(&link, now())), (list_auto, link_auto), "link {mode:?}");
        }
        h.mode(&TaskBinding::from(&r), Mode::Approve, "", false, None).unwrap();
        h.grants.get_mut(&r.key()).unwrap().actions.insert(action_key(&test));
        assert!(h.automatic(&test, now()), "Allow for this task covers that action");
        let bench = { let mut s = r.clone(); set(&mut s, json!({"action":"bench","engine":"llamacpp-1","model":"q","bench":"speed-short"})); s };
        assert!(!h.automatic(&bench, now()), "and no other action");
        h.grants.get_mut(&r.key()).unwrap().actions.insert(action_key(&install));
        assert!(!h.automatic(&install, now()), "install still asks");
        assert!(pc_policy::protected("pc.local", &install.args, None).is_some());
    }
    #[test]
    fn pc_grants_are_agent_task_lane_conversation_epoch_bound_and_expire() {
        let root = std::env::temp_dir();
        let r = request(&root.join("pc.txt"));
        let mut h = Host::default();
        h.mode(&TaskBinding::from(&r), Mode::Yolo, root.to_str().unwrap(), false, None)
            .unwrap_err();
        h.mode(&TaskBinding::from(&r), Mode::Yolo, root.to_str().unwrap(), true, None)
            .unwrap();
        assert!(h.automatic(&r, now()));
        assert!(!h.automatic(&r, now() + 1801));
        h.grants.get_mut(&r.key()).unwrap().deadline = Instant::now() - Duration::from_secs(1);
        assert!(
            !h.automatic(&r, now()),
            "a wall-clock rollback cannot extend the monotonic PC lease"
        );
        h.mode(&TaskBinding::from(&r), Mode::Yolo, root.to_str().unwrap(), true, None)
            .unwrap();
        for field in ["agent", "task", "lane", "conversation", "epoch"] {
            let mut other = r.clone();
            match field {
                "agent" => other.agent = "builder".into(),
                "task" => other.task_id = "c".repeat(32),
                "lane" => other.lane = "other".into(),
                "conversation" => other.conversation_id = uuid::Uuid::new_v4().to_string(),
                _ => other.credential_epoch += 1,
            }
            assert!(!h.automatic(&other, now()), "{field}");
        }
        let mut secret = r.clone();
        secret.args["path"] = json!(root.join(".ssh/id_rsa"));
        assert!(!h.automatic(&secret, now()));
        h.pending.insert(r.id.clone(), r.clone());
        h.revoke_task(&r.task_id);
        assert!(!h.automatic(&r, now()));
    }
    #[test]
    fn auto_reads_are_free_writes_need_scope_and_unknown_closes_grants() {
        let root = std::env::temp_dir();
        let mut r = request(&root.join("pc.txt"));
        let mut h = Host::default();
        h.mode(&TaskBinding::from(&r), Mode::Auto, root.to_str().unwrap(), false, None)
            .unwrap();
        assert!(!h.automatic(&r, now()));
        h.grants
            .get_mut(&r.key())
            .unwrap()
            .actions
            .insert("pc.write".into());
        assert!(h.automatic(&r, now()));
        r.operation = "pc.list".into();
        r.args = json!({"path":root});
        assert!(h.automatic(&r, now()));
        h.tainted.insert(r.task_id.clone());
        assert!(!h.automatic(&r, now()));
        h.mode(&TaskBinding::from(&r), Mode::Suggest, root.to_str().unwrap(), false, None)
            .unwrap();
        assert!(!h.automatic(&r, now()));
    }
    #[test]
    fn command_and_open_auto_scope_and_yolo_parity() {
        let root = std::env::temp_dir();
        let mut r = request(&root.join("pc.txt"));
        let mut h = Host::default();
        r.operation = "pc.run".into();
        r.args = json!({"shell":"cmd","argv":["/C","echo","hello"],"cwd":root});
        h.mode(&TaskBinding::from(&r), Mode::Yolo, root.to_str().unwrap(), true, None).unwrap();
        assert!(h.automatic(&r, now()));
        let mut screened = r.clone();
        screened.args["argv"] = json!(["/C","reg","delete",r"HKLM\Software\Test"]);
        assert!(!h.automatic(&screened, now()));
        h.mode(&TaskBinding::from(&r), Mode::Auto, root.to_str().unwrap(), false, None).unwrap();
        assert!(!h.automatic(&r, now()));
        h.grants.get_mut(&r.key()).unwrap().actions.insert(action_key(&r));
        r.args["argv"] = json!(["/C","echo","second"]);
        assert!(h.automatic(&r, now()), "one reviewed operation scope covers another command");
        let mut next = r.clone(); next.task_id = "e".repeat(32);
        assert!(!h.automatic(&next, now()), "new task asks");
        r.operation = "pc.open".into(); r.args = json!({"path":root.join("one.txt")});
        assert!(!h.automatic(&r, now()));
        h.grants.get_mut(&r.key()).unwrap().actions.insert(action_key(&r));
        r.args["path"] = json!(root.join("two.txt"));
        assert!(h.automatic(&r, now()));
        r.args["path"] = json!("https://example.test/another");
        assert!(h.automatic(&r, now()), "URLs share the reviewed open scope");
        h.mode(&TaskBinding::from(&r), Mode::Yolo, root.to_str().unwrap(), true, None).unwrap();
        r.args["path"] = json!(root.join("two.txt")); assert!(h.automatic(&r, now()));
        h.pending.insert(r.id.clone(), r.clone()); h.revoke_task(&r.task_id);
        assert!(!h.automatic(&r, now()));
    }
}
