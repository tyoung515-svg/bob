//! Closed argv builders and allowlisted LS1 receipts. No network access from the app.
use super::*;

pub(super) const BUDGET: Duration = Duration::from_secs(180);
fn fault(code: &str, detail: &str) -> String { json!({"code":code,"detail":detail}).to_string() }
fn invalid() -> String { fault("link_output_invalid", "The runtime returned an invalid link response.") }
fn unsupported() -> String { fault("link_not_supported", "This runtime is older than the app. Update the runtime to link a Bob server.") }
pub(super) fn this_pc(mode: &str) -> Result<(), String> {
    if mode == "this_pc" { Ok(()) } else { Err(fault("link_this_pc_only", "Linking a Bob server is available only in This PC mode.")) }
}
fn valid_url(value: &str) -> bool {
    if value.chars().count() > 2048 || value.chars().any(|c| c.is_whitespace() || c.is_control() || "?#\\".contains(c)) { return false; }
    let Some((scheme, rest)) = value.split_once("://") else { return false; };
    if !matches!(scheme.to_ascii_lowercase().as_str(), "http" | "https") { return false; }
    let Some((authority, _)) = rest.split_once('/') else { return false; };
    if authority.is_empty() || authority.contains('@') || authority.contains('%') { return false; }
    if let Some(port) = if authority.starts_with('[') { authority.split_once(']').and_then(|(_, tail)| tail.strip_prefix(':')) } else { authority.split_once(':').map(|(_, p)| p) } {
        if port.is_empty() || !port.bytes().all(|c| c.is_ascii_digit()) || port.parse::<u16>().ok().filter(|p| *p > 0).is_none() { return false; }
    }
    let Ok(parsed) = tauri::Url::parse(value) else { return false; };
    let Some(host) = parsed.host_str() else { return false; };
    if !parsed.username().is_empty() || parsed.password().is_some() { return false; }
    if host.starts_with('[') { return host.trim_matches(['[', ']']).parse::<std::net::Ipv6Addr>().is_ok(); }
    host.len() <= 253 && host.trim_end_matches('.').split('.').all(|part| !part.is_empty() && part.len() <= 63
        && part.as_bytes()[0].is_ascii_alphanumeric() && part.as_bytes()[part.len()-1].is_ascii_alphanumeric()
        && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-'))
}
fn valid_label(value: &str) -> bool {
    // The runtime applies the exact printable-character rule and answers with its own
    // sentence. Only length and control characters are checked here, so no Unicode
    // table has to agree between the app and the runtime.
    (1..=60).contains(&value.chars().count()) && !value.chars().any(char::is_control)
}
fn valid_tool(value: &str) -> bool { (1..=46).contains(&value.len()) && value.bytes().all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c)) }
pub(super) fn words(action: &str, lane: &str, url: Option<&str>, label: Option<&str>, tools: Option<&[String]>, all_tools: bool) -> Result<Vec<String>, String> {
    if !portal::valid_lane(lane) { return Err(fault("invalid_lane", "Choose an existing, enabled worker lane.")); }
    let mut args = vec!["bob-link".into(), action.into(), lane.into()];
    match action {
        "status" | "clear" if url.is_none() && label.is_none() && tools.is_none() && !all_tools => return Ok(args),
        "probe" if label.is_none() && tools.is_none() && !all_tools => {},
        "set" => {},
        _ => return Err(fault("invalid_command", "Use bob-link probe, set, status or clear with a lane and the required options.")),
    }
    let url = url.filter(|s| valid_url(s)).ok_or_else(|| fault("invalid_link_url", "Use an HTTP or HTTPS URL with a host and path, without credentials, query or fragment, up to 2048 characters."))?;
    args.push(format!("--url={url}"));
    if action == "set" {
        let label = label.filter(|s| valid_label(s)).ok_or_else(|| fault("invalid_link_label", "Use a label of one to 60 printable characters."))?;
        args.push(format!("--label={label}"));
        if all_tools && tools.is_none() { args.push("--all-tools".into()); }
        else if !all_tools && tools.is_some_and(|names| (1..=32).contains(&names.len()) && names.iter().all(|s| valid_tool(s)) && names.iter().collect::<std::collections::HashSet<_>>().len() == names.len()) {
            args.push(format!("--tools={}", tools.unwrap().join(",")));
        } else { return Err(fault("invalid_link_tools", "Choose one to 32 distinct tool names containing one to 46 letters, digits, underscores or hyphens.")); }
    }
    Ok(args)
}
fn error_receipt(value: &Value) -> Result<Value, String> {
    let code = value["code"].as_str().filter(|s| matches!(*s,
        "invalid_link_url" | "linked_destination_refused" | "invalid_link_label" | "invalid_link_tools"
        | "linked_tool_missing" | "linked_server_unreachable" | "linked_server_timeout" | "linked_tool_error"
        | "linked_result_invalid" | "invalid_tool_arguments" | "tool_not_bound" | "invalid_link_snapshot"
        | "root_required" | "invalid_command" | "invalid_lane" | "worker_mode_required"
        | "link_storage_failed" | "core_restart_failed" | "link_already_enrolled")).ok_or_else(invalid)?;
    let detail = value["detail"].as_str().filter(|s| !s.is_empty() && s.len() <= 4096 && !s.chars().any(char::is_control)).ok_or_else(invalid)?;
    Ok(json!({"code":code,"detail":detail}))
}
fn server(value: &Value) -> Result<Value, String> {
    let name = value["name"].as_str().ok_or_else(invalid)?;
    let version = value["version"].as_str().ok_or_else(invalid)?;
    Ok(json!({"name":name,"version":version}))
}
pub(super) fn receipt(action: &str, lane: &str, ok: bool, code: Option<i32>, bytes: &[u8]) -> Result<Value, String> {
    // exec reports command-not-found with no stdout; stderr is deliberately never forwarded.
    if !ok && matches!(code, Some(127)) && bytes.iter().all(u8::is_ascii_whitespace) {
        return Err(unsupported());
    }
    let v: Value = serde_json::from_slice(bytes).map_err(|_| invalid())?;
    if !ok && code == Some(1) && v["ok"] == false { return Ok(json!({"ok":false,"error":error_receipt(&v["error"])?})); }
    if !ok || code != Some(0) || v["ok"] != true || v["lane"] != lane { return Err(invalid()); }
    if action == "clear" {
        if v["enrolled"] != false || !v["cleared"].is_boolean() { return Err(invalid()); }
        return Ok(json!({"ok":true,"lane":lane,"enrolled":false,"cleared":v["cleared"]}));
    }
    let probe = action == "probe";
    if !probe && !matches!(action, "set" | "status") { return Err(invalid()); }
    if !probe && v["enrolled"] == false && action == "status" {
        if ["label","url","encrypted","server","reachable","check_error"].iter().any(|k| v.get(k) != Some(&Value::Null)) || v["tools"] != json!([]) { return Err(invalid()); }
        return Ok(json!({"ok":true,"lane":lane,"enrolled":false,"label":null,"url":null,"encrypted":null,"server":null,"tools":[],"reachable":null,"check_error":null}));
    }
    if !probe && v["enrolled"] != true { return Err(invalid()); }
    let url = v["url"].as_str().filter(|s| valid_url(s)).ok_or_else(invalid)?;
    let encrypted = url.to_ascii_lowercase().starts_with("https:");
    if v["encrypted"] != encrypted { return Err(invalid()); }
    let mut result = json!({"ok":true,"lane":lane,"url":url,"encrypted":encrypted,"server":server(&v["server"])?});
    let rows = v["tools"].as_array().ok_or_else(invalid)?;
    let reachable = v["reachable"].as_bool();
    let mut seen = std::collections::HashSet::new();
    let mut tools = Vec::new();
    for row in rows {
        let name = row["name"].as_str().filter(|s| valid_tool(s)).ok_or_else(invalid)?;
        if !seen.insert(name) { return Err(invalid()); }
        let description = row["description"].as_str().ok_or_else(invalid)?;
        let mut tool = json!({"name":name,"description":description});
        if !probe {
            if !row["inputSchema"].is_object() || row["inputSchema"]["type"] != "object" || !matches!((reachable, row["state"].as_str()), (Some(true), Some("unchanged" | "changed" | "missing")) | (Some(false), Some("unknown"))) { return Err(invalid()); }
            tool["inputSchema"] = row["inputSchema"].clone(); tool["state"] = row["state"].clone();
        }
        tools.push(tool);
    }
    result["tools"] = json!(tools);
    if !probe {
        if !(1..=32).contains(&rows.len()) { return Err(invalid()); }
        let label = v["label"].as_str().filter(|s| valid_label(s)).ok_or_else(invalid)?;
        let reachable = reachable.ok_or_else(invalid)?;
        let check = if reachable { if v.get("check_error") != Some(&Value::Null) { return Err(invalid()); } Value::Null } else { error_receipt(&v["check_error"])? };
        result["enrolled"] = json!(true); result["label"] = json!(label); result["reachable"] = json!(reachable); result["check_error"] = check;
    }
    Ok(result)
}
pub(super) fn request(action: &str, url: Option<String>, label: Option<String>, tools: Option<Vec<String>>, all_tools: bool) -> Result<Value, String> {
    let lane = portal::local_link_lane()?;
    let args = words(action, &lane, url.as_deref(), label.as_deref(), tools.as_deref(), all_tools)?;
    request_with(action, &lane, &args, helper_present, |words, budget| admin_run(words, None, budget))
}

// The runtime installs this fixed executable here. A root test avoids relying on the
// platform-specific exit code or stderr of WSL/container exec when a command is absent.
fn helper_present() -> Result<(bool, Vec<u8>, Option<i32>), String> {
    #[cfg(windows)]
    { platform::wsl(&exec_args(Some("root"), &["/usr/bin/test", "-x", "/usr/local/bin/bob-link"]), None, SESSION_FLOOR) }
    #[cfg(not(windows))]
    {
        let (engine, container) = portal::runtime_engine_container()?;
        let mut command = std::process::Command::new(engine);
        command.args(["exec", "-i", "-u", "root", &container, "/usr/bin/test", "-x", "/usr/local/bin/bob-link"]);
        bounded_output(command, None, SESSION_FLOOR)
    }
}
fn request_with(action: &str, lane: &str, args: &[String], present: impl FnOnce() -> Result<(bool, Vec<u8>, Option<i32>), String>, run: impl FnOnce(&[String], Duration) -> Result<(bool, Vec<u8>, Option<i32>), String>) -> Result<Value, String> {
    let started = Instant::now();
    match present()? {
        (true, _, Some(0)) => {},
        (false, _, Some(1)) => return Err(unsupported()),
        _ => return Err(invalid()),
    }
    let remaining = BUDGET.saturating_sub(started.elapsed());
    if remaining < SESSION_FLOOR { return Err(fault("linked_server_timeout", "The linked server call timed out; ask the owner to check the server before retrying.")); }
    let (ok, bytes, code) = run(args, remaining)?;
    receipt(action, lane, ok, code, &bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    const URL: &str = "http://bob-server.example:8443/mcp";
    fn names() -> Vec<String> { vec!["read".into(), "-lookup".into()] }
    fn status() -> Value { json!({"ok":true,"lane":"example","enrolled":true,"label":"Home server","url":URL,"encrypted":false,"server":{"name":"example-bob","version":"1"},"tools":[{"name":"read","description":"Read a source.","inputSchema":{"type":"object"},"state":"unchanged"}],"reachable":true,"check_error":null}) }
    fn read(action: &str, value: Value) -> Result<Value, String> { receipt(action, "example", true, Some(0), &serde_json::to_vec(&value).unwrap()) }
    #[test]
    fn fixed_root_arguments() {
        for action in ["status", "clear"] {
            let args = words(action,"example",None,None,None,false).unwrap();
            assert_eq!(args, ["bob-link",action,"example"]);
            let wsl = exec_args(Some("root"), &args.iter().map(String::as_str).collect::<Vec<_>>());
            assert_eq!(&wsl[2..], ["-u","root","--exec","bob-link",action,"example"]);
            assert_eq!(&unix_admin_args("bob-runtime", &args).unwrap()[..5], ["exec","-i","-u","root","bob-runtime"]);
            assert_eq!(session_budget(&wsl, BUDGET), Duration::from_secs(180));
        }
        assert_eq!(words("probe","example",Some(URL),None,None,false).unwrap(), ["bob-link","probe","example",&format!("--url={URL}")]);
        assert_eq!(words("set","example",Some(URL),Some("-Home server"),Some(&names()),false).unwrap(), ["bob-link","set","example",&format!("--url={URL}"),"--label=-Home server","--tools=read,-lookup"]);
        assert_eq!(words("set","example",Some(URL),Some("Home server"),None,true).unwrap().last().unwrap(), "--all-tools");
        assert!(unix_admin_args("bob-runtime", &["bob-link".into(),"invented".into()]).is_err());
        assert!(BUDGET >= SESSION_FLOOR);
    }
    #[test]
    fn native_refusals_before_launch() {
        for bad in ["", "-http://bob-server.example/mcp", "ftp://bob-server.example/mcp", "http://bob-server.example", "http:///mcp", "http://bob-server.example/mcp?", "http://bob-server.example/mcp#", "http://user@bob-server.example/mcp", "http://:pw@bob-server.example/mcp", "http://bob-server.example/a b", "http://bob-server.example/a\n", "http://bob-server.example/\\mcp", "http://bob-server.example:0/mcp", "http://bob-server.example:65536/mcp", "http://bob-server.example:/mcp", "http://-bob-server.example/mcp", "http://bob_server.example/mcp", "http://[fe80::1%25eth0]/mcp"] {
            assert!(words("probe","example",Some(bad),None,None,false).unwrap_err().contains("invalid_link_url"), "{bad:?}");
        }
        assert!(!valid_url(&format!("{URL}{}", "a".repeat(2048))));
        for good in [URL, "HTTPS://bob-server.example/mcp", "http://[fd00::1]:8443/mcp", "http://bob-server.example/-option"] { assert!(valid_url(good), "{good}"); }
        for bad in ["", "\n", "bad\tname", "bad\u{85}name", &"a".repeat(61)] {
            assert!(words("set","example",Some(URL),Some(bad),None,true).unwrap_err().contains("invalid_link_label"));
        }
        assert!(valid_label("A ‘quoted’ server \\"));
        assert!(valid_label(&"🦉".repeat(60)));
        assert!(valid_label("e\u{301}"));
        assert!(valid_label("☀\u{fe0f}"));
        assert!(!valid_label(&"🦉".repeat(61)));
        // Format and separator characters are left to the runtime's own rule.
        assert!(valid_label("zero\u{200b}width"));
        let limit: Vec<String> = (0..32).map(|n| format!("t{n}")).collect();
        assert!(words("set","example",Some(URL),Some("Home"),Some(&limit),false).is_ok());
        for bad in [vec![], vec!["read".into(),"read".into()], vec!["has space".into()], vec!["a,b".into()], vec!["é".into()], vec!["a".repeat(47)], (0..33).map(|n|format!("t{n}")).collect()] {
            assert!(words("set","example",Some(URL),Some("Home"),Some(&bad),false).unwrap_err().contains("invalid_link_tools"));
        }
        assert!(words("set","example",Some(URL),Some("Home"),Some(&names()),true).is_err());
        assert!(words("set","example",Some(URL),Some("Home"),None,false).is_err());
        assert!(words("probe","../example",Some(URL),None,None,false).is_err());
        assert!(words("invented","example",None,None,None,false).is_err());
        assert!(words("status","example",Some(URL),None,None,false).is_err());
    }
    #[test]
    fn all_ls1_success_shapes_and_field_filtering() {
        let empty = json!({"ok":true,"lane":"example","enrolled":false,"label":null,"url":null,"encrypted":null,"server":null,"tools":[],"reachable":null,"check_error":null});
        assert_eq!(read("status",empty.clone()).unwrap(),empty);
        for cleared in [true,false] { let v = json!({"ok":true,"lane":"example","enrolled":false,"cleared":cleared}); assert_eq!(read("clear",v.clone()).unwrap(),v); }
        for action in ["set","status"] {
            for state in ["unchanged","changed","missing","unknown"] {
                let mut v = status(); v["tools"][0]["state"] = json!(state);
                if state == "unknown" { v["reachable"] = json!(false); v["check_error"] = json!({"code":"linked_server_unreachable","detail":"The linked server could not be reached; ask the owner to check its address and network path."}); }
                assert_eq!(read(action,v.clone()).unwrap(),v);
            }
        }
        let mut v = status(); v["extra"] = json!("drop"); v["server"]["extra"] = json!("drop"); v["tools"][0]["extra"] = json!("drop");
        assert_eq!(read("status",v).unwrap(),status());
        let mut p = json!({"ok":true,"lane":"example","url":URL,"encrypted":false,"server":{"name":"example-bob","version":"1"},"tools":[{"name":"read","description":"Read a source."}]});
        assert_eq!(read("probe",p.clone()).unwrap(),p);
        p["tools"][0]["extra"] = json!(true); assert!(read("probe",p).unwrap()["tools"][0].get("extra").is_none());
    }
    #[test]
    fn refusals_invalid_output_old_runtime_and_server_mode() {
        let v = json!({"ok":false,"error":{"code":"linked_tool_missing","detail":"An enrolled or requested tool is no longer listed by the linked server.","extra":"drop"},"extra":"drop"});
        let result = receipt("set","example",false,Some(1),&serde_json::to_vec(&v).unwrap()).unwrap();
        assert_eq!(result,json!({"ok":false,"error":{"code":"linked_tool_missing","detail":"An enrolled or requested tool is no longer listed by the linked server."}}));
        for bytes in [b"not JSON".as_slice(), b"{}", b"{}\n{}", b"[]", b"null"] { assert!(receipt("status","example",true,Some(0),bytes).unwrap_err().contains("link_output_invalid")); }
        for key in ["ok","lane","enrolled","label","url","encrypted","server","tools","reachable","check_error"] {
            let mut v = status(); v.as_object_mut().unwrap().remove(key); assert!(read("status",v).is_err(),"{key}");
        }
        let mut v = status(); v["lane"] = json!("other"); assert!(read("status",v).is_err());
        let mut v = status(); v["tools"][0]["state"] = json!("invented"); assert!(read("status",v).is_err());
        let mut v = status(); v["reachable"] = json!(false); assert!(read("status",v).is_err());
        assert!(receipt("status","example",false,Some(127),b"").unwrap_err().contains("link_not_supported"));
        assert!(receipt("status","example",false,Some(2),b"").unwrap_err().contains("link_output_invalid"));
        assert!(receipt("status","example",true,Some(0),br#"{"ok":false,"error":{"code":"invalid_lane","detail":"Choose an existing, enabled worker lane."}}"#).is_err());
        assert!(receipt("status","example",false,Some(1),br#"{"ok":false,"error":{"code":"invented","detail":"Invalid."}}"#).is_err());
        assert!(this_pc("server").unwrap_err().contains("link_this_pc_only"));
        assert!(this_pc("this_pc").is_ok());
        assert!(request_with("status","example",&[], || Ok((false,vec![],Some(1))), |_,_| panic!("old runtime must not run bob-link")).unwrap_err().contains("link_not_supported"));
        assert!(request_with("status","example",&[], || Ok((false,vec![],Some(125))), |_,_| panic!("transport failure must not run bob-link")).unwrap_err().contains("link_output_invalid"));
        let output = serde_json::to_vec(&status()).unwrap();
        assert!(request_with("status","example",&["bob-link".into(),"status".into(),"example".into()], || Ok((true,vec![],Some(0))), |args,budget| {
            assert_eq!(args,["bob-link","status","example"]); assert!(budget <= BUDGET && budget >= SESSION_FLOOR);
            Ok((true,output,Some(0)))
        }).is_ok());
    }
}
