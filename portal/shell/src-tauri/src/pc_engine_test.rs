//! The real PC engine without a window, for tests that go through Bob on the server and this app
//! together (backend: bobclaw-gateway/tests/test_pc_with_app.py). Started by that test only: it gives
//! a door on 127.0.0.1 that stands for the broker, and a data folder and home of its own.
use super::*;
use std::io::{BufRead, Write};

/// One call to Bob through the test's door.
pub(crate) fn door(op: &str, args: &Value) -> Option<Result<Value, String>> {
    let port: u16 = std::env::var("BOB_PC_TEST_DOOR").ok()?.parse().ok()?;
    Some((|| {
        let gone = |_| "transport_unavailable".to_string();
        let mut line = std::net::TcpStream::connect(("127.0.0.1", port)).map_err(gone)?;
        writeln!(line, "{}", json!({"op": op, "args": args})).map_err(gone)?;
        let mut answer = String::new();
        std::io::BufReader::new(line).read_line(&mut answer).map_err(gone)?;
        let answer: Value = serde_json::from_str(&answer).map_err(|_| "transport_unavailable")?;
        match answer["error"].as_str() { Some(error) => Err(error.into()), None => Ok(answer["ok"].clone()) }
    })())
}

#[test]
#[ignore = "started by the backend's test_pc_with_app.py"]
fn engine_for_the_joint_tests() {
    assert!(std::env::var("BOB_PC_TEST_DOOR").is_ok() && std::env::var("BOB_PORTAL_DATA_ROOT").is_ok());
    let state = Arc::new(PortalState::default());
    static CLOSING: AtomicBool = AtomicBool::new(false);
    start(state.clone(), &CLOSING);
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        let Ok(asked) = serde_json::from_str::<Value>(&line) else { break };
        let text = |key: &str| asked[key].as_str().unwrap_or("").to_owned();
        let done: Result<Value, String> = match text("do").as_str() {
            "set" => change(&state, &asked["change"]),
            "stop" => { stop(Some(&text("chat"))); Ok(Value::Null) }
            "undo" => take_back(&text("id")),
            "decide" => {
                let decision = match text("decision").as_str() {
                    "deny" => crate::pc::Decision::Deny,
                    "allow_chat" => crate::pc::Decision::AllowWide(false),
                    "allow_folder" => crate::pc::Decision::AllowWide(true),
                    _ => crate::pc::Decision::AllowOnce,
                };
                let done = crate::pc::native_action(&state, &text("id"), decision, None);
                look_again();
                done
            }
            "view" => Ok(crate::pc::host().lock().unwrap().link_view()),
            "settings" => Ok(view()),
            _ => { close(); std::process::exit(0) }
        };
        println!("\n##{}", match done { Ok(value) => json!({"ok": value}), Err(error) => json!({"error": error}) });
        let _ = std::io::stdout().flush();
    }
    std::process::exit(0);
}
