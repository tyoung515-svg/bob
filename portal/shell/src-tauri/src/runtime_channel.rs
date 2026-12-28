//! Closed Telegram and Discord owner operations. Credentials go only to the child's stdin.
use super::*;

const BUDGET: Duration = Duration::from_secs(180);
static ACTION: Mutex<()> = Mutex::new(());
#[cfg(test)]
const PRIVACY: &str = "Telegram bot chats are not end-to-end encrypted, and chat text and announcement summaries pass through Telegram's servers.";
fn fault(code: &str, detail: &str) -> String { json!({"code":code,"detail":detail}).to_string() }
fn invalid() -> String { fault("channel_output_invalid", "The runtime returned an invalid phone response.") }
fn unsupported(kind: &str) -> String { fault("channel_not_supported", if kind == "discord" { "This Bob cannot connect Discord yet. Update Bob, then try again." } else { "This Bob is older than the app. Update Bob to connect a phone." }) }
pub(super) fn this_pc(mode: &str) -> Result<(), String> {
    if mode == "this_pc" { Ok(()) } else { Err(fault("channel_this_pc_only", "Set up a phone on the Bob server itself.")) }
}
fn detail(kind: &str, code: &str) -> Option<&'static str> {
    if kind == "discord" {
        match code {
            "invalid_token" => return Some("That does not look like a Discord bot token. Copy the whole token from your application's Bot page in the Discord Developer Portal."),
            "discord_token_rejected" => return Some("Discord rejected that token. Reset the token on your application's Bot page, copy the new one and try again."),
            "discord_unreachable" => return Some("Discord could not be reached from this PC. Check the internet connection and try again."),
            "channel_not_available" => return Some("This Bob cannot connect Discord yet. Update Bob, then try again."),
            _ => {},
        }
    }
    Some(match code {
        "root_required" => "The app could not make this change in Bob. Restart the app and try again.",
        "invalid_command" => "This Bob did not understand the request. Update Bob and the app to the same version.",
        "invalid_lane" => "Finish setting up Bob on this PC before connecting a phone.",
        "worker_mode_required" => "This Bob was set up in an older way that cannot connect a phone. Update Bob.",
        "channel_not_available" => "Discord is not available yet.",
        "channel_not_enrolled" => "Connect a bot first.",
        "invalid_token" => "That does not look like a Telegram bot token. Copy the whole token from BotFather.",
        "telegram_unreachable" => "Telegram could not be reached from this PC. Check the internet connection and try again.",
        "telegram_token_rejected" => "Telegram rejected that token. Copy the current token from BotFather and try again.",
        "pair_limit" => "Five phones are paired already. Remove one before pairing another.",
        "invalid_account" => "That phone is not in the list.",
        "channel_storage_failed" => "Bob could not read or save the phone settings. Restart Bob and try again.",
        "channel_mint_failed" => "Bob could not set up the phone's access. Restart Bob and try again.",
        "channel_service_failed" => "The change was saved, but the phone service did not restart. Try again.",
        _ => return None,
    })
}
fn refusal(kind: &str, code: &str) -> String { fault(code, detail(kind, code).unwrap()) }
fn valid_kind(kind: &str) -> bool { matches!(kind, "telegram" | "discord") }
fn account(value: &str) -> bool {
    !value.is_empty() && value.bytes().all(|c| c.is_ascii_digit()) && value.parse::<i64>().is_ok_and(|n| n > 0)
}
fn token_shape(kind: &str, value: &[u8]) -> bool {
    if kind == "discord" {
        let parts = value.split(|b| *b == b'.').collect::<Vec<_>>();
        return value.len() <= 4096 && parts.len() == 3
            && parts[0].len() >= 16 && (4..=12).contains(&parts[1].len()) && parts[2].len() >= 16
            && parts.iter().all(|part| part.iter().all(|b| b.is_ascii_alphanumeric() || b"_-".contains(b)));
    }
    if kind != "telegram" { return false; }
    let Some(colon) = value.iter().position(|b| *b == b':') else { return false; };
    (5..=20).contains(&colon) && value[..colon].iter().all(u8::is_ascii_digit)
        && (20..=200).contains(&(value.len() - colon - 1))
        && value[colon+1..].iter().all(|b| b.is_ascii_alphanumeric() || b"_-".contains(b))
}
fn words(kind: &str, action: &str, lane: &str, approvals: Option<&str>, id: Option<&str>) -> Result<Vec<String>, String> {
    if !valid_kind(kind) { return Err(refusal(kind, "invalid_command")); }
    if !portal::valid_lane(lane) { return Err(refusal(kind, "invalid_lane")); }
    let mut args: Vec<String> = ["bob-channel", action, lane, kind].map(String::from).to_vec();
    match (action, approvals, id) {
        ("status" | "pair" | "clear", None, None) => {},
        ("set-token" | "options", Some(mode @ ("notify" | "decide")), None) => args.push(format!("--approvals={mode}")),
        ("unpair", None, Some(id)) if account(id) => args.push(format!("--account-id={id}")),
        ("unpair", None, Some(_)) => return Err(refusal(kind, "invalid_account")),
        _ => return Err(refusal(kind, "invalid_command")),
    }
    Ok(args)
}
pub(super) fn valid_words(args: &[String]) -> bool {
    if args.len() < 4 || args[0] != "bob-channel" || !valid_kind(&args[3]) { return false; }
    let mode = args.get(4).and_then(|s| s.strip_prefix("--approvals="));
    let id = args.get(4).and_then(|s| s.strip_prefix("--account-id="));
    words(&args[3], &args[1], &args[2], mode, id).is_ok_and(|expected| expected == args)
}
// Bob states the privacy sentence; the app shows it as given, within a plain bound.
fn notice(s: &str) -> bool { (1..=600).contains(&s.chars().count()) && !s.chars().any(char::is_control) }
fn username(s: &str) -> bool {
    (1..=64).contains(&s.len()) && s.as_bytes()[0].is_ascii_alphabetic()
        && s.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
}
fn receipt(kind: &str, action: &str, lane: &str, success: bool, code: Option<i32>, bytes: &[u8]) -> Result<Value, String> {
    if !success && code == Some(127) && bytes.iter().all(u8::is_ascii_whitespace) { return Err(unsupported(kind)); }
    let v: Value = serde_json::from_slice(bytes).map_err(|_| invalid())?;
    // Refusals historically omit kind. If present it must still match the request.
    if v.get("kind").is_some_and(|k| k != kind) { return Err(invalid()); }
    if !success && code == Some(1) && v["ok"] == false {
        let code = v["error"]["code"].as_str().ok_or_else(invalid)?;
        // The app states each refusal in its own words, keyed by the code. The runtime's text is
        // never passed up, so nothing a subprocess printed can reach the page, and a Bob that
        // words a sentence differently still works with this app.
        return Ok(match detail(kind, code) {
            Some(sentence) => json!({"ok":false,"error":{"code":code,"detail":sentence}}),
            None => json!({"ok":false,"error":{"code":"channel_refused","detail":"Bob refused the phone action. Update Bob and the app to the same version, then try again."}}),
        });
    }
    if !success || code != Some(0) || v["ok"] != true || v["lane"] != lane || v["kind"] != kind { return Err(invalid()); }
    let mut out = json!({"ok":true,"lane":lane,"kind":kind});
    match action {
        "clear" => {
            if v["enrolled"] != false || !v["cleared"].is_boolean() { return Err(invalid()); }
            out["enrolled"] = json!(false); out["cleared"] = v["cleared"].clone();
        },
        "unpair" => {
            if !v["account_id"].as_i64().is_some_and(|n| n > 0) || !v["removed"].is_boolean() { return Err(invalid()); }
            out["account_id"] = json!(v["account_id"].as_i64().unwrap().to_string()); out["removed"] = v["removed"].clone();
        },
        "pair" => {
            let pair = v["pair_code"].as_str().ok_or_else(invalid)?;
            if pair.len() != 8 || !pair.bytes().all(|c| c.is_ascii_uppercase() || c.is_ascii_digit())
                || !v["expires_at"].as_u64().is_some_and(|n| n > 0)
                || !v["expires_in_seconds"].as_u64().is_some_and(|n| n > 0 && n <= 600)
                || v["max_attempts"] != 5 { return Err(invalid()); }
            for k in ["pair_code","expires_at","expires_in_seconds","max_attempts"] { out[k] = v[k].clone(); }
        },
        "status" | "set-token" | "options" => {
            let enrolled = v["enrolled"].as_bool().ok_or_else(invalid)?;
            out["link"] = match v.get("link") {
                None => Value::Null, // Older runtimes do not report contact state.
                Some(Value::Null) if !enrolled => Value::Null,
                Some(Value::Object(link)) if enrolled && link.len() == 2
                    && matches!(link.get("state").and_then(Value::as_str), Some("online" | "connecting" | "token_rejected" | "stopped"))
                    && link.get("since").and_then(Value::as_u64).is_some_and(|n| n > 0) => {
                    json!({"state":link["state"],"since":link["since"]})
                },
                _ => return Err(invalid()),
            };
            let rows = v["paired_accounts"].as_array().ok_or_else(invalid)?;
            if rows.len() > 5 || !rows.iter().all(|n| n.as_i64().is_some_and(|id| id > 0))
                || rows.iter().collect::<std::collections::HashSet<_>>().len() != rows.len()
                || v["paired_count"].as_u64() != Some(rows.len() as u64) || v["token_set"] != enrolled
                || !v["privacy_notice"].as_str().is_some_and(notice) { return Err(invalid()); }
            if enrolled {
                if !matches!(v["approvals"].as_str(), Some("notify" | "decide"))
                    || !v["bot"]["id"].as_i64().is_some_and(|n| n > 0)
                    || !v["bot"]["username"].as_str().is_some_and(|s| if kind == "discord" {
                        (1..=80).contains(&s.chars().count()) && !s.chars().any(char::is_control)
                    } else { username(s) }) { return Err(invalid()); }
                out["bot"] = json!({"id":v["bot"]["id"].as_i64().unwrap().to_string(),"username":v["bot"]["username"]});
            } else {
                if action != "status" || v["bot"] != Value::Null || v["approvals"] != Value::Null || !rows.is_empty() { return Err(invalid()); }
                out["bot"] = Value::Null;
            }
            for k in ["enrolled","token_set","paired_count","approvals","privacy_notice"] { out[k] = v[k].clone(); }
            out["paired_accounts"] = json!(rows.iter().map(|id| id.as_i64().unwrap().to_string()).collect::<Vec<_>>());
            // Decimal strings preserve all positive int64 account ids across the JS boundary.
            out["account_ids"] = json!(rows.iter().map(|id| id.as_i64().unwrap().to_string()).collect::<Vec<_>>());
        },
        _ => return Err(invalid()),
    }
    Ok(out)
}
fn helper_present() -> Result<(bool, Vec<u8>, Option<i32>), String> {
    #[cfg(windows)]
    { platform::wsl(&exec_args(Some("root"), &["/usr/bin/test", "-x", "/usr/local/bin/bob-channel"]), None, SESSION_FLOOR) }
    #[cfg(not(windows))]
    {
        let (engine, container) = portal::runtime_engine_container()?;
        let mut cmd = std::process::Command::new(engine);
        cmd.args(["exec", "-i", "-u", "root", &container, "/usr/bin/test", "-x", "/usr/local/bin/bob-channel"]);
        bounded_output(cmd, None, SESSION_FLOOR)
    }
}
fn run(args: &[String], secret: Option<SecretInput>, budget: Duration) -> Result<(bool, Vec<u8>, Option<i32>), String> {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let program = std::path::PathBuf::from(std::env::var_os("SystemRoot").ok_or("SystemRoot unavailable")?).join("System32/wsl.exe");
        let refs = args.iter().map(String::as_str).collect::<Vec<_>>();
        let mut cmd = std::process::Command::new(program);
        cmd.args(exec_args(Some("root"), &refs)).creation_flags(0x0800_0000);
        bounded_private_output(cmd, secret, budget)
    }
    #[cfg(not(windows))]
    {
        let (engine, container) = portal::runtime_engine_container()?;
        let mut cmd = std::process::Command::new(engine);
        cmd.args(unix_admin_args(&container, args)?);
        bounded_private_output(cmd, secret, budget)
    }
}
pub(super) fn request(kind: &str, action: &str, token: Option<SecretInput>, approvals: Option<String>, id: Option<String>) -> Result<Value, String> {
    if !valid_kind(kind) { return Err(refusal(kind, "invalid_command")); }
    let _lock = ACTION.try_lock().map_err(|_| fault("channel_busy", "Wait for the current phone action to finish."))?;
    if (action == "set-token") != token.is_some() || token.as_ref().is_some_and(|s| !token_shape(kind, &s.0)) { return Err(refusal(kind, "invalid_token")); }
    let lane = portal::local_channel_lane()?;
    let args = words(kind, action, &lane, approvals.as_deref(), id.as_deref())?;
    request_with(kind, action, &lane, &args, token, helper_present, run)
}
fn request_with(kind: &str, action: &str, lane: &str, args: &[String], secret: Option<SecretInput>, present: impl FnOnce() -> Result<(bool, Vec<u8>, Option<i32>), String>, run: impl FnOnce(&[String], Option<SecretInput>, Duration) -> Result<(bool, Vec<u8>, Option<i32>), String>) -> Result<Value, String> {
    let started = Instant::now();
    match present()? {
        (true, _, Some(0)) => {},
        (false, _, Some(1)) => return Err(unsupported(kind)),
        _ => return Err(invalid()),
    }
    let remaining = BUDGET.saturating_sub(started.elapsed());
    if remaining < SESSION_FLOOR { return Err(fault("channel_timeout", "The phone action timed out. Check its status before trying again.")); }
    let (ok, bytes, code) = run(args, secret, remaining)?;
    receipt(kind, action, lane, ok, code, &bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn closed_commands_exact_arguments_and_token_shape() {
        for action in ["status", "pair", "clear"] {
            let args = words("telegram", action,"owner",None,None).unwrap();
            assert_eq!(args,["bob-channel",action,"owner","telegram"]);
            assert!(valid_words(&args));
            assert_eq!(&unix_admin_args("bob-runtime", &args).unwrap()[..5],["exec","-i","-u","root","bob-runtime"]);
            assert_eq!(&exec_args(Some("root"), &args.iter().map(String::as_str).collect::<Vec<_>>())[2..4],["-u","root"]);
        }
        for action in ["set-token","options"] {
            for mode in ["notify","decide"] { assert_eq!(words("telegram", action,"owner",Some(mode),None).unwrap(),["bob-channel",action,"owner","telegram",&format!("--approvals={mode}")]); }
            for mode in [None,Some(""),Some("allow"),Some("notify --other")] { assert!(words("telegram", action,"owner",mode,None).is_err()); }
        }
        for id in ["1","9223372036854775807"] { assert_eq!(words("telegram", "unpair","owner",None,Some(id)).unwrap().last().unwrap(),&format!("--account-id={id}")); }
        for id in ["0","-1","1.5","+1","1 --other","9223372036854775808"] { assert!(words("telegram", "unpair","owner",None,Some(id)).is_err()); }
        for action in ["sh","invented","set","--help"] { assert!(words("telegram", action,"owner",None,None).is_err()); }
        assert!(words("telegram", "status","../other",None,None).is_err());
        for args in [vec!["bob-channel","status","owner","slack"],vec!["bob-channel","status","owner","telegram","--approvals=notify"],vec!["bob-channel","pair","owner","telegram","extra"]] { assert!(!valid_words(&args.into_iter().map(String::from).collect::<Vec<_>>())); }
        assert!(token_shape("telegram", b"12345:abcdefghijklmnopqrst"));
        for token in [b"1234:abcdefghijklmnopqrst".as_slice(),b"12345:short",b"12345:abcdefghijklmnopqrst\n",b"12345:abcdefghijklmnopqrst;echo"] { assert!(!token_shape("telegram", token)); }
    }
    #[test]
    fn secret_only_on_stdin_and_bounded_receipts() {
        let args = words("telegram", "set-token","owner",Some("decide"),None).unwrap();
        request_with("telegram", "set-token","owner",&args,Some(SecretInput(b"12345:abcdefghijklmnopqrst".to_vec())),||Ok((true,vec![],Some(0))),|argv,stdin,budget| {
            assert!(!argv.join(" ").contains("abcdefghijklmnopqrst"));
            assert_eq!(stdin.unwrap().0,b"12345:abcdefghijklmnopqrst");
            assert!(budget <= BUDGET && budget >= SESSION_FLOOR);
            Ok((false,serde_json::to_vec(&json!({"ok":false,"error":{"code":"telegram_token_rejected","detail":detail("telegram", "telegram_token_rejected").unwrap()}})).unwrap(),Some(1)))
        }).unwrap();
        assert!(request_with("telegram", "status","owner",&[],None,||Ok((false,vec![],Some(1))),|_,_,_|panic!("old Bob must not run")).unwrap_err().contains("channel_not_supported"));
        assert!(this_pc("server").is_err());
        for (code, sentence) in ["root_required","invalid_command","invalid_lane","worker_mode_required","channel_not_available","channel_not_enrolled","invalid_token","telegram_unreachable","telegram_token_rejected","pair_limit","invalid_account","channel_storage_failed","channel_mint_failed","channel_service_failed"].map(|code|(code,detail("telegram", code).unwrap())) {
            let v=json!({"ok":false,"error":{"code":code,"detail":sentence,"token":"drop"}});
            assert_eq!(receipt("telegram", "status","owner",false,Some(1),&serde_json::to_vec(&v).unwrap()).unwrap(),json!({"ok":false,"error":{"code":code,"detail":sentence}}));
        }
        for bytes in [b"{}".as_slice(),b"{}\n{}",b"not JSON"] { assert!(receipt("telegram", "status","owner",true,Some(0),bytes).is_err()); }
        // The runtime's own text is never passed up: a refusal is stated in the app's words.
        let out = receipt("telegram", "status","owner",false,Some(1),br#"{"ok":false,"error":{"code":"invalid_token","detail":"12345:abcdefghijklmnopqrst"}}"#).unwrap();
        assert_eq!(out["error"]["detail"], detail("telegram", "invalid_token").unwrap());
        assert!(!out.to_string().contains("abcdefghijklmnopqrst"));
        let out = receipt("telegram", "status","owner",false,Some(1),br#"{"ok":false,"error":{"code":"new 12345:abcdefghijklmnopqrst","detail":"x"}}"#).unwrap();
        assert_eq!(out["error"]["code"], "channel_refused");
        assert!(!out.to_string().contains("abcdefghijklmnopqrst"));
        // A Bob that words its privacy sentence differently still reads; an unbounded one does not.
        let mut status = json!({"ok":true,"lane":"owner","kind":"telegram","enrolled":false,"token_set":false,"bot":null,"paired_accounts":[],"paired_count":0,"approvals":null,"privacy_notice":"A newer sentence about privacy."});
        assert_eq!(receipt("telegram", "status","owner",true,Some(0),&serde_json::to_vec(&status).unwrap()).unwrap()["privacy_notice"], "A newer sentence about privacy.");
        status["privacy_notice"] = json!("x".repeat(601));
        assert!(receipt("telegram", "status","owner",true,Some(0),&serde_json::to_vec(&status).unwrap()).is_err());
    }
    #[test]
    fn real_child_receives_one_stdin_line_without_argv_or_environment_secret() {
        for (kind, token) in [("telegram", "12345:abcdefghijklmnopqrst"), ("discord", "ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONMLK")] {
        let args = words(kind, "set-token", "owner", Some("notify"), None).unwrap();
        #[cfg(windows)]
        let mut cmd = {
            let mut cmd = std::process::Command::new("C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe");
            cmd.args(["-NoProfile", "-NonInteractive", "-Command", r#"& { param([Parameter(ValueFromRemainingArguments=$true)][string[]]$words)
$line=[Console]::In.ReadLine()
$kind=$words[3]
$expected=if ($kind -eq 'discord') { 'ABCDEFGHIJKLMNOP.' + 'abcd.' + 'ZYXWVUTSRQPONMLK' } else { '12345:' + (-join (97..116 | ForEach-Object { [char]$_ })) }
if ($line -cne $expected -or [Console]::In.Read() -ne -1) { exit 9 }
if (($words -join ' ') -ne ('bob-channel set-token owner '+$kind+' --approvals=notify')) { exit 10 }
foreach ($value in [Environment]::GetEnvironmentVariables().Values) { if ([string]$value -like ('*'+$line+'*')) { exit 11 } }
[Console]::Out.WriteLine(('{"ok":false,"error":{"code":"'+$kind+'_token_rejected","detail":"untrusted subprocess text"}}'))
exit 1
}"#]);
            cmd
        };
        #[cfg(not(windows))]
        let mut cmd = {
            let mut cmd = std::process::Command::new("python3");
            cmd.args(["-u", "-c", r#"import sys,os,json
kind=sys.argv[4]
expected='ABCDEFGHIJKLMNOP.'+'abcd.'+'ZYXWVUTSRQPONMLK' if kind=='discord' else '12345:'+''.join(chr(n) for n in range(97,117))
assert sys.stdin.read()==expected+'\n'
assert sys.argv[1:]==['bob-channel','set-token','owner',kind,'--approvals=notify']
assert all(expected not in value for value in os.environ.values())
print(json.dumps({'ok':False,'error':{'code':kind+'_token_rejected','detail':'untrusted subprocess text'}}))
raise SystemExit(1)"#]);
            cmd
        };
        cmd.args(&args);
        assert!(!format!("{cmd:?}").contains(token));
        let (ok, bytes, code) = bounded_private_output(cmd, Some(SecretInput(token.as_bytes().to_vec())), Duration::from_secs(10)).unwrap();
        let out = receipt(kind, "set-token", "owner", ok, code, &bytes).unwrap();
        assert_eq!(out["error"]["detail"], detail(kind, &format!("{kind}_token_rejected")).unwrap());
        assert!(!out.to_string().contains(token));
        // Rejected token shapes never start even a presence check.
        assert!(request(kind, "set-token", Some(SecretInput(b"bad".to_vec())), Some("notify".into()), None).unwrap_err().contains("invalid_token"));
        }
    }
    #[test]
    fn link_projection_both_kinds_states_legacy_and_malformed() {
        for kind in ["telegram", "discord"] {
            let enrolled = json!({"ok":true,"lane":"owner","kind":kind,"enrolled":true,"token_set":true,
                "bot":{"id":123456,"username":"owner_bot"},"paired_accounts":[],"paired_count":0,
                "approvals":"notify","privacy_notice":"Privacy."});
            for action in ["status", "set-token", "options"] {
                let project = |v: &Value| receipt(kind, action, "owner", true, Some(0), &serde_json::to_vec(v).unwrap());
                assert_eq!(project(&enrolled).unwrap()["link"], Value::Null);
                for state in ["online", "connecting", "token_rejected", "stopped"] {
                    let mut v = enrolled.clone();
                    v["link"] = json!({"state":state,"since":1795132800});
                    let out = project(&v).unwrap();
                    assert_eq!(out["link"], v["link"]);
                    assert!(out["link"]["since"].is_number());
                }
                for link in [Value::Null, json!(false), json!("online"), json!([]), json!({}),
                    json!({"state":"online"}), json!({"since":1795132800}),
                    json!({"state":"invented","since":1795132800}), json!({"state":null,"since":1}),
                    json!({"state":"online","since":1,"extra":true})] {
                    let mut v = enrolled.clone(); v["link"] = link;
                    assert_eq!(project(&v).unwrap_err(), invalid(), "{kind} {action}: {v}");
                }
                for since in [json!(0), json!(-1), json!(1.5), json!(1.0), json!("1795132800"), Value::Null, json!(true), json!([]), json!({})] {
                    let mut v = enrolled.clone(); v["link"] = json!({"state":"online","since":since});
                    assert_eq!(project(&v).unwrap_err(), invalid(), "{kind} {action}: {v}");
                }
            }
            let mut v = enrolled.clone();
            v["enrolled"] = json!(false); v["token_set"] = json!(false); v["bot"] = Value::Null; v["approvals"] = Value::Null;
            let project = |v: &Value| receipt(kind, "status", "owner", true, Some(0), &serde_json::to_vec(v).unwrap());
            assert_eq!(project(&v).unwrap()["link"], Value::Null);
            v["link"] = Value::Null;
            assert_eq!(project(&v).unwrap()["link"], Value::Null);
            for link in [json!({"state":"online","since":1795132800}), json!({}), json!(false), json!([]), json!(1)] {
                v["link"] = link; assert_eq!(project(&v).unwrap_err(), invalid());
            }
        }
    }
    #[test]
    fn success_shapes_and_precision() {
        let mut v=json!({"ok":true,"lane":"owner","kind":"telegram","enrolled":true,"token_set":true,"bot":{"id":123456,"username":"owner_bot","token":"drop"},"paired_accounts":[9223372036854775807i64],"paired_count":1,"approvals":"notify","privacy_notice":PRIVACY,"token":"drop"});
        for action in ["status","set-token","options"] {
            let out=receipt("telegram", action,"owner",true,Some(0),&serde_json::to_vec(&v).unwrap()).unwrap();
            assert_eq!(out["account_ids"],json!(["9223372036854775807"]));
            assert!(out.get("token").is_none()); assert!(out["bot"].get("token").is_none());
        }
        v["enrolled"]=json!(false);v["token_set"]=json!(false);v["bot"]=Value::Null;v["approvals"]=Value::Null;v["paired_accounts"]=json!([]);v["paired_count"]=json!(0);
        assert!(receipt("telegram", "status","owner",true,Some(0),&serde_json::to_vec(&v).unwrap()).is_ok());
        for (action,fields) in [("pair",json!({"pair_code":"ABCD2345","expires_at":1700000600,"expires_in_seconds":600,"max_attempts":5})),("clear",json!({"enrolled":false,"cleared":true})),("unpair",json!({"account_id":123,"removed":false}))] {
            let mut out=json!({"ok":true,"lane":"owner","kind":"telegram"});
            for (k,v) in fields.as_object().unwrap() { out[k]=v.clone(); }
            let projected = receipt("telegram", action,"owner",true,Some(0),&serde_json::to_vec(&out).unwrap()).unwrap();
            if action == "unpair" { out["account_id"] = json!("123"); }
            assert_eq!(projected,out);
        }
    }

    #[test]
    fn discord_contract_commands_tokens_names_precision_and_refusals() {
        for kind in ["telegram", "discord"] {
            for action in ["status", "pair", "clear", "set-token", "options", "unpair"] {
                let mode = matches!(action, "set-token" | "options").then_some("decide");
                let id = (action == "unpair").then_some("2234567890123456789");
                let args = words(kind, action, "owner", mode, id).unwrap();
                let mut expected = vec!["bob-channel".to_string(), action.into(), "owner".into(), kind.into()];
                if let Some(mode) = mode { expected.push(format!("--approvals={mode}")); }
                if let Some(id) = id { expected.push(format!("--account-id={id}")); }
                assert_eq!(args, expected); assert!(valid_words(&args));
                let mut extra = args.clone(); extra.push("--other".into()); assert!(!valid_words(&extra));
                if mode.is_some() {
                    assert_eq!(words(kind, action, "owner", Some("notify"), None).unwrap().last().unwrap(), "--approvals=notify");
                    for bad in [None, Some(""), Some("allow"), Some("notify --other")] { assert!(words(kind, action, "owner", bad, None).is_err()); }
                }
            }
            for action in ["sh", "invented", "set", "--help"] { assert!(words(kind, action, "owner", None, None).is_err()); }
            assert!(words(kind, "status", "../other", None, None).is_err());
            for id in ["0", "-1", "+1", "1.5", "1 --other", "9223372036854775808"] { assert!(words(kind, "unpair", "owner", None, Some(id)).is_err()); }
        }
        for kind in ["", "Discord", "telegram ", "discord;sh", "slack"] {
            assert!(!valid_kind(kind)); assert!(words(kind, "status", "owner", None, None).is_err());
            assert!(request(kind, "status", None, None, None).unwrap_err().contains("invalid_command"));
        }
        let discord = b"ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONMLK";
        let telegram = b"12345:abcdefghijklmnopqrst";
        assert!(token_shape("discord", discord)); assert!(token_shape("telegram", telegram));
        assert!(!token_shape("telegram", discord)); assert!(!token_shape("discord", telegram));
        for token in ["ABCDEFGHIJKLMNO.abcd.ZYXWVUTSRQPONMLK", "ABCDEFGHIJKLMNOP.abc.ZYXWVUTSRQPONMLK", "ABCDEFGHIJKLMNOP.abcdefghijklm.ZYXWVUTSRQPONMLK", "ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONML", "ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONMLK.extra", "ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONMLK\n", "ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONML!"] {
            assert!(!token_shape("discord", token.as_bytes()));
            // Validation happens before even reading app state or starting a presence probe.
            assert!(request("discord", "set-token", Some(SecretInput(token.as_bytes().to_vec())), Some("notify".into()), None).unwrap_err().contains("invalid_token"));
        }
        let boundary = format!("{}.abcd.{}", "A".repeat(4074), "Z".repeat(16));
        assert_eq!(boundary.len(), 4096); assert!(token_shape("discord", boundary.as_bytes()));
        assert!(!token_shape("discord", format!("A{boundary}").as_bytes()));
        assert!(token_shape("discord", b"_-0123456789ABCD_.a_-9.-_0123456789ABCD_"));

        let mut v = json!({"ok":true,"lane":"owner","kind":"discord","enrolled":true,"token_set":true,"bot":{"id":1234567890123456789i64,"username":"Bob Phone"},"paired_accounts":[2234567890123456789i64],"paired_count":1,"approvals":"notify","privacy_notice":"Discord privacy."});
        for action in ["status", "set-token", "options"] {
            let out = receipt("discord", action, "owner", true, Some(0), &serde_json::to_vec(&v).unwrap()).unwrap();
            assert_eq!(out["bot"]["id"], "1234567890123456789");
            assert_eq!(out["bot"]["username"], "Bob Phone");
            assert_eq!(out["account_ids"], json!(["2234567890123456789"]));
            assert_eq!(out["paired_accounts"], json!(["2234567890123456789"]));
            assert!(receipt("telegram", action, "owner", true, Some(0), &serde_json::to_vec(&v).unwrap()).is_err());
        }
        v["kind"] = json!("telegram");
        assert!(receipt("telegram", "status", "owner", true, Some(0), &serde_json::to_vec(&v).unwrap()).is_err(), "Telegram still refuses a name containing a space");
        assert!(receipt("discord", "status", "owner", true, Some(0), &serde_json::to_vec(&v).unwrap()).is_err());
        v["kind"] = json!("discord");
        for name in ["".to_string(), "x".repeat(81), "Bob\nPhone".into(), "Bob\u{7f}Phone".into()] {
            v["bot"]["username"] = json!(name);
            assert!(receipt("discord", "status", "owner", true, Some(0), &serde_json::to_vec(&v).unwrap()).is_err());
        }
        for name in ["Bob Phone <&>".to_string(), "猫".repeat(80)] {
            v["bot"]["username"] = json!(name);
            assert!(receipt("discord", "status", "owner", true, Some(0), &serde_json::to_vec(&v).unwrap()).is_ok());
        }
        let unpair = br#"{"ok":true,"lane":"owner","kind":"discord","account_id":2234567890123456789,"removed":true}"#;
        assert_eq!(receipt("discord", "unpair", "owner", true, Some(0), unpair).unwrap()["account_id"], "2234567890123456789");
        for (code, sentence) in [
            ("invalid_token", "That does not look like a Discord bot token. Copy the whole token from your application's Bot page in the Discord Developer Portal."),
            ("discord_token_rejected", "Discord rejected that token. Reset the token on your application's Bot page, copy the new one and try again."),
            ("discord_unreachable", "Discord could not be reached from this PC. Check the internet connection and try again."),
            ("channel_not_available", "This Bob cannot connect Discord yet. Update Bob, then try again."),
        ] {
            let v = json!({"ok":false,"error":{"code":code,"detail":"untrusted subprocess text"}});
            assert_eq!(receipt("discord", "status", "owner", false, Some(1), &serde_json::to_vec(&v).unwrap()).unwrap()["error"]["detail"], sentence);
        }
        for code in ["root_required", "invalid_command", "invalid_lane", "worker_mode_required", "channel_not_enrolled", "pair_limit", "invalid_account", "channel_storage_failed", "channel_mint_failed", "channel_service_failed"] {
            let v = json!({"ok":false,"error":{"code":code,"detail":"untrusted subprocess text"}});
            assert_eq!(receipt("discord", "status", "owner", false, Some(1), &serde_json::to_vec(&v).unwrap()).unwrap()["error"]["detail"], detail("discord", code).unwrap());
        }
        assert!(receipt("discord", "status", "owner", false, Some(127), b"").unwrap_err().contains("This Bob cannot connect Discord yet."));
        assert!(request_with("discord", "status", "owner", &[], None, || Ok((false, vec![], Some(1))), |_,_,_| panic!("missing helper must not run")).unwrap_err().contains("This Bob cannot connect Discord yet."));
        let wrong = br#"{"ok":false,"kind":"telegram","error":{"code":"invalid_token"}}"#;
        assert!(receipt("discord", "status", "owner", false, Some(1), wrong).is_err());
    }
}
