use super::*;

struct Sandbox(PathBuf);
impl Sandbox {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!("pc-phone-test-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&path).unwrap();
        Self(path)
    }
}
impl Drop for Sandbox {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn request(operation: &str, args: Value) -> Request {
    Request {
        id: uuid::Uuid::new_v4().simple().to_string(),
        task_id: uuid::Uuid::new_v4().simple().to_string(),
        operation: operation.into(),
        args_sha256: digest(&serde_json::to_vec(&json!([operation, args])).unwrap()),
        args,
        expires_at: (now() + 600) as f64,
        lane: "lane".into(),
        owner: "dad".into(),
        agent: "assistant".into(),
        principal: "dad".into(),
        conversation_id: uuid::Uuid::new_v4().to_string(),
        credential_epoch: 7,
    }
}

fn record(r: &Request, denied: bool) -> Value {
    json!({
        "id":r.id, "task_id":r.task_id, "args_sha256":r.args_sha256, "operation":r.operation,
        "state":if denied { "denied" } else { "pending" }, "expires_at":r.expires_at,
        "agent":r.agent, "conversation_id":r.conversation_id,
        "phone_decision":{
            "decision":if denied { "deny" } else { "allow_once" }, "channel":"telegram",
            "principal":"channel:telegram:dad", "account_id_stated":"123",
            "decided_at":r.expires_at - 300.25,
        }
    })
}

fn feed(rows: &[&Request], decisions: Option<Value>) -> Value {
    let mut value = json!({"lane":"lane", "owner":"dad", "credential_epoch":7, "requests":rows, "ended_tasks":[], "receipt_authorization":true});
    if let Some(decisions) = decisions {
        value["request_decisions"] = decisions;
    }
    value
}

#[test]
fn phone_pickup_requires_current_matching_valid_pending_request() {
    let work = Sandbox::new();
    let r = request("pc.info", json!({}));
    let approval = record(&r, false);
    for (field, invalid) in [
        ("id", json!("f".repeat(32))),
        ("task_id", json!("f".repeat(32))),
        ("args_sha256", json!("f".repeat(64))),
        ("operation", json!("pc.read")),
        ("state", json!("running")),
        ("agent", json!("builder")),
        ("conversation_id", json!(uuid::Uuid::new_v4())),
        ("expires_at", json!(r.expires_at - 1.0)),
    ] {
        let mut h = Host::default();
        let mut modified = approval.clone();
        modified[field] = invalid;
        let work_items =
            apply_queue(&mut h, &feed(&[&r], Some(json!([modified]))), &work.0, true).unwrap();
        assert!(
            work_items.0.is_empty() && work_items.1.is_empty(),
            "{field}"
        );
        assert_eq!(queue_view(&h)["requests"][0]["request"]["id"], r.id);
    }

    let mut h = Host::default();
    apply_queue(&mut h, &feed(&[&r], None), &work.0, true).unwrap();
    let result = apply_queue(
        &mut h,
        &feed(&[], Some(json!([approval.clone()]))),
        &work.0,
        true,
    )
    .unwrap();
    assert!(
        result.1.is_empty(),
        "a cached native request cannot authorize pickup"
    );

    let r2 = request("pc.list", json!({"path":work.0}));
    let result = apply_queue(
        &mut h,
        &feed(&[&r2], Some(json!([record(&r2, false)]))),
        &work.0,
        true,
    )
    .unwrap();
    assert_eq!(result.1.len(), 1, "folder listing is phone eligible");

    let decoded = serde_json::from_value(approval.clone()).unwrap();
    assert!(h.phone_eligible(&r, &decoded, &work.0));
    let mut invalid = r.clone();
    invalid.args = json!({"extra":true});
    assert!(
        !h.phone_eligible(&invalid, &decoded, &work.0),
        "native validation"
    );
    let mut expired = r.clone();
    expired.expires_at = (now() - 1) as f64;
    let expired_record = serde_json::from_value(record(&expired, false)).unwrap();
    assert!(
        !h.phone_eligible(&expired, &expired_record, &work.0),
        "expiry"
    );

    h.ended.insert(r.task_id.clone());
    assert!(!h.phone_eligible(&r, &decoded, &work.0), "ended");
    h.ended.clear();
    h.running.insert(
        r.id.clone(),
        (r.task_id.clone(), Arc::new(AtomicBool::new(false))),
    );
    assert!(!h.phone_eligible(&r, &decoded, &work.0), "running");
    h.running.clear();
    h.outcomes.insert(r.id.clone(), json!({"status":"done"}));
    assert!(!h.phone_eligible(&r, &decoded, &work.0), "outcome");
    h.outcomes.clear();
    fs::write(work.0.join(format!("{}.json", r.id)), b"{}").unwrap();
    assert!(!h.phone_eligible(&r, &decoded, &work.0), "receipt");
}

#[test]
fn phone_folder_for_run_and_read_uses_containing_active_grant_or_requested_parent() {
    let work = Sandbox::new();
    let grant = work.0.join("grant");
    let inner = grant.join("inner");
    let other = work.0.join("other");
    fs::create_dir_all(&inner).unwrap();
    fs::create_dir(&other).unwrap();
    for operation in ["pc.run", "pc.read"] {
        let args = |folder: &Path| {
            if operation == "pc.run" {
                json!({"cwd":folder,"shell":"cmd","argv":["/C","echo hello"],"timeout_s":5})
            } else {
                json!({"path":folder.join("file.txt")})
            }
        };
        let mut r = request(operation, args(&inner));
        let mut h = Host::default();
        assert_eq!(h.phone_root(&r).unwrap(), fs::canonicalize(&inner).unwrap());
        h.mode(&TaskBinding::from(&r), Mode::Approve, grant.to_str().unwrap(), false, None)
            .unwrap();
        assert_eq!(h.phone_root(&r).unwrap(), fs::canonicalize(&grant).unwrap());
        r.args = args(&other);
        assert_eq!(h.phone_root(&r).unwrap(), fs::canonicalize(&other).unwrap());
        r.args = args(&inner);
        h.grants.get_mut(&r.key()).unwrap().deadline = Instant::now();
        assert_eq!(h.phone_root(&r).unwrap(), fs::canonicalize(&inner).unwrap());
    }
    let r = request("pc.info", json!({}));
    assert!(Host::default()
        .phone_root(&r)
        .unwrap()
        .as_os_str()
        .is_empty());
}

#[test]
fn phone_folder_failures_and_protected_commands_stay_pending_without_retry() {
    let work = Sandbox::new();
    let missing = work.0.join("missing");
    let relative = request("pc.read", json!({"path":"relative.txt"}));
    let protected = request(
        "pc.run",
        json!({"cwd":work.0,"argv":["Get-Content .ssh/id_rsa"]}),
    );
    let bad_cwd = request("pc.run", json!({"cwd":missing,"argv":["echo hello"]}));
    let bad_parent = request("pc.read", json!({"path":missing.join("file.txt")}));
    let requests = [&relative, &protected, &bad_cwd, &bad_parent];
    let value = feed(
        &requests,
        Some(Value::Array(
            requests.iter().map(|r| record(r, false)).collect(),
        )),
    );
    let mut h = Host::default();
    let r = apply_queue(&mut h, &value, &work.0, true).unwrap();
    assert!(r.0.is_empty() && r.1.is_empty());
    let original_reasons = h.phone_review.clone();
    assert_eq!(original_reasons.len(), 4);
    assert!(original_reasons[&protected.id].contains("protected"));
    assert!(original_reasons[&bad_cwd.id].contains("existing directory"));
    fs::create_dir(&missing).unwrap();
    assert!(
        h.phone_root(&bad_cwd).is_ok(),
        "the next poll would pass if it retried"
    );
    assert!(apply_queue(&mut h, &value, &work.0, true)
        .unwrap()
        .1
        .is_empty());
    assert_eq!(h.phone_review, original_reasons);
    assert_eq!(queue_view(&h)["requests"].as_array().unwrap().len(), 4);
}

#[test]
fn phone_switch_defaults_on_and_off_leaves_native_cards() {
    let work = Sandbox::new();
    let path = work.0.join("pc-settings.json");
    assert!(phone_approvals_enabled(&path), "fresh install");
    save(&path, &json!({})).unwrap();
    assert!(
        phone_approvals_enabled(&path),
        "older settings without the key"
    );
    save(&path, &json!({"phone_approvals":false})).unwrap();
    let r = request("pc.info", json!({}));
    let value = feed(&[&r], Some(json!([record(&r, false)])));
    let mut h = Host::default();
    h.mode(&TaskBinding::from(&r), Mode::Auto, "", false, None).unwrap();
    let jobs = apply_queue(&mut h, &value, &work.0, phone_approvals_enabled(&path)).unwrap();
    assert!(jobs.0.is_empty() && jobs.1.is_empty());
    let row = &queue_view(&h)["requests"][0];
    assert_eq!(row["running"], false);
    assert_eq!(
        row["phone_approval"]["review_reason"],
        "phone approvals are turned off on this PC."
    );
    assert!(
        h.phone_review.is_empty(),
        "the off switch does not permanently mark the request"
    );
    save(&path, &json!({"phone_approvals":true})).unwrap();
    let jobs = apply_queue(&mut h, &value, &work.0, phone_approvals_enabled(&path)).unwrap();
    assert!(jobs.0.is_empty());
    assert_eq!(jobs.1.len(), 1);
    fs::write(&path, b"{invalid").unwrap();
    assert!(!phone_approvals_enabled(&path));
}

#[test]
fn phone_rejection_removes_cached_card_and_has_no_native_action() {
    let work = Sandbox::new();
    let r = request("pc.info", json!({}));
    let mut h = Host::default();
    apply_queue(&mut h, &feed(&[&r], None), &work.0, true).unwrap();
    assert_eq!(queue_view(&h)["requests"][0]["request"]["id"], r.id);
    let mut decision = record(&r, true);
    decision["phone_decision"]["channel"] = json!("discord");
    let jobs = apply_queue(&mut h, &feed(&[], Some(json!([decision]))), &work.0, false).unwrap();
    assert!(jobs.0.is_empty() && jobs.1.is_empty(), "no claim scheduled");
    assert!(!h.pending.contains_key(&r.id));
    let result = queue_view(&h);
    assert_eq!(result["requests"], json!([]));
    let outcome = &result["outcomes"][&r.id];
    assert_eq!(outcome["status"], "denied");
    assert_eq!(outcome["phone_rejection"]["channel"], "discord");
    let reason = outcome["reason"].as_str().unwrap();
    assert!(reason.starts_with("Rejected from Discord at ") && reason.ends_with('.'));
    assert_eq!(fs::read_dir(&work.0).unwrap().count(), 0);
    let mut other_epoch = feed(&[], None);
    other_epoch["credential_epoch"] = json!(8);
    apply_queue(&mut h, &other_epoch, &work.0, true).unwrap();
    assert!(queue_view(&h)["outcomes"].get(&r.id).is_none());
}

#[test]
fn malformed_oversized_and_absent_phone_decisions_keep_the_native_queue() {
    let work = Sandbox::new();
    let r = request("pc.info", json!({}));
    let mut invalid_channel = record(&r, false);
    invalid_channel["phone_decision"]["channel"] = json!("other");
    for decisions in [
        None,
        Some(json!({"bad":"shape"})),
        Some(json!([false, null, {}, invalid_channel])),
        Some(Value::Array(vec![record(&r, false); 101])),
    ] {
        let mut h = Host::default();
        let jobs = apply_queue(&mut h, &feed(&[&r], decisions.clone()), &work.0, true).unwrap();
        assert!(jobs.0.is_empty() && jobs.1.is_empty());
        let result = queue_view(&h);
        assert_eq!(result["requests"][0]["request"]["id"], r.id);
        assert!(result["requests"][0].get("phone_approval").is_none());
        assert_eq!(result["outcomes"], json!({}));
        h.mode(&TaskBinding::from(&r), Mode::Auto, "", false, None).unwrap();
        assert_eq!(
            apply_queue(&mut h, &feed(&[&r], decisions), &work.0, true)
                .unwrap()
                .0,
            vec![r.id.clone()]
        );
    }
    let value = feed(&[&r], Some(json!([null, record(&r, false)])));
    assert_eq!(
        apply_queue(&mut Host::default(), &value, &work.0, true)
            .unwrap()
            .1
            .len(),
        1
    );
}

#[cfg(windows)]
#[test]
fn phone_claim_signs_authorization_executes_once_and_preserves_grants() {
    use crate::pc_sign::tests::verifies;
    let work = Sandbox::new();
    let receipts = work.0.join("receipts");
    let file = work.0.join("file.txt");
    fs::write(&file, "hello from CH8").unwrap();
    for with_grant in [false, true] {
        let r = if with_grant {
            request(
                "pc.run",
                json!({"cwd":work.0,"shell":"cmd","argv":["/C","echo hello from CH8"],"timeout_s":10}),
            )
        } else {
            request("pc.read", json!({"path":file}))
        };
        let value = feed(&[&r], Some(json!([record(&r, false)])));
        let mut h = Host {
            signer: Some(Signer::new().unwrap()),
            ..Default::default()
        };
        if with_grant {
            h.mode(&TaskBinding::from(&r), Mode::Auto, work.0.to_str().unwrap(), false, None)
                .unwrap();
            h.grants
                .get_mut(&r.key())
                .unwrap()
                .actions
                .insert("pc.run".into());
        }
        let prior = h.grants.get(&r.key()).cloned();
        let jobs = apply_queue(&mut h, &value, &receipts, true).unwrap();
        assert!(jobs.0.is_empty());
        let record = &jobs.1[0];
        assert_eq!(queue_view(&h)["requests"][0]["running"], true);
        assert!(
            apply_queue(&mut h, &value, &receipts, true)
                .unwrap()
                .1
                .is_empty(),
            "duplicate poll while picking up"
        );
        let host = Mutex::new(h);
        let calls = std::cell::RefCell::new(Vec::new());
        let result = perform_action(
            &host,
            &receipts,
            &r.id,
            Decision::PhoneOnce(record),
            None,
            |op, frame| {
                calls.borrow_mut().push(op.to_string());
                let h = host.lock().unwrap();
                let signer = h.signer.as_ref().unwrap();
                let payload = &frame["payload"];
                let signature = frame["signature"].as_str().unwrap();
                assert!(verifies(signer, payload, signature));
                if op == "pc.claim" {
                    assert_eq!(payload["authorization"], "phone_once");
                    let mut tampered = payload.clone();
                    tampered.as_object_mut().unwrap().remove("authorization");
                    assert!(!verifies(signer, &tampered, signature));
                    assert!(
                        signed(&h, "pc.claim", &r, None, Decision::AllowOnce).unwrap()["payload"]
                            .get("authorization")
                            .is_none()
                    );
                    Ok(json!({"claimed":true,"request_id":r.id}))
                } else {
                    assert_eq!(payload["authorization"]["decision"], "phone_once");
                    assert_eq!(payload["authorization"]["mode"], if with_grant { "auto" } else { "approve" });
                    assert_eq!(payload["authorization"]["channel"], "telegram");
                    let mut tampered = payload.clone();
                    tampered["authorization"]["mode"] = json!("yolo");
                    assert!(!verifies(signer, &tampered, signature));
                    assert!(payload["result"].get("phone_approval").is_none());
                    if with_grant {
                        assert_eq!(
                            payload["result"]["stdout"].as_str().unwrap().trim(),
                            "hello from CH8"
                        );
                    } else {
                        assert_eq!(payload["result"]["content"], "hello from CH8");
                    }
                    Ok(json!({"recorded":true,"request_id":r.id}))
                }
            },
        )
        .unwrap();
        assert_eq!(&*calls.borrow(), &["pc.claim", "pc.receipt"]);
        assert_eq!(result["status"], "done");
        assert_eq!(result["phone_approval"]["channel"], "telegram");
        let saved: Value =
            serde_json::from_slice(&fs::read(receipts.join(format!("{}.json", r.id))).unwrap())
                .unwrap();
        assert_eq!(saved["authorization"]["decision"], "phone_once");
        assert_eq!(saved["authorization"]["channel"], "telegram");
        assert_eq!(
            saved["authorization"]["decided_at"],
            record.phone_decision.origin.decided_at
        );
        let mut h = host.into_inner().unwrap();
        h.phone_pickup.remove(&r.id);
        let after = h.grants.get(&r.key());
        assert_eq!(h.grants.len(), usize::from(with_grant));
        assert_eq!(
            json!(prior),
            json!(after),
            "grant fields and remembered actions are unchanged"
        );
        assert_eq!(
            prior.as_ref().map(|g| g.deadline),
            after.map(|g| g.deadline)
        );
        assert!(
            apply_queue(&mut h, &value, &receipts, true)
                .unwrap()
                .1
                .is_empty(),
            "second poll after completion"
        );
        let mut restarted = Host::default();
        assert!(
            apply_queue(&mut restarted, &value, &receipts, true)
                .unwrap()
                .1
                .is_empty(),
            "receipt prevents replay after restart"
        );
        assert_eq!(
            queue_view(&restarted)["outcomes"][&r.id]["phone_approval"]["channel"],
            "telegram"
        );
    }
}

#[cfg(windows)]
#[test]
fn refused_or_mismatched_phone_claim_does_not_dispatch() {
    let work = Sandbox::new();
    for broker_error in [true, false] {
        let r = request("pc.read", json!({"path":work.0.join("would-be-read.txt")}));
        let record = serde_json::from_value(record(&r, false)).unwrap();
        let mut h = Host {
            signer: Some(Signer::new().unwrap()),
            ..Default::default()
        };
        apply_queue(&mut h, &feed(&[&r], None), &work.0, true).unwrap();
        let host = Mutex::new(h);
        let result = perform_action(
            &host,
            &work.0,
            &r.id,
            Decision::PhoneOnce(&record),
            None,
            |op, _| {
                if op == "pc.receipt" {
                    return Ok(json!({"recorded":false}));
                }
                if broker_error {
                    Err("pc_phone_approval_required".into())
                } else {
                    Ok(json!({"claimed":true,"request_id":"different-request"}))
                }
            },
        )
        .unwrap();
        assert_eq!(result["status"], "unknown");
        assert!(result["reason"]
            .as_str()
            .unwrap()
            .contains("No PC action was dispatched"));
        assert!(host.lock().unwrap().tainted.contains(&r.task_id));
    }
}

#[cfg(windows)]
#[test]
fn stopping_during_a_phone_claim_prevents_dispatch() {
    let work = Sandbox::new();
    let r = request("pc.read", json!({"path":work.0.join("test-file.txt")}));
    let record = serde_json::from_value(record(&r, false)).unwrap();
    let mut h = Host {
        signer: Some(Signer::new().unwrap()),
        ..Default::default()
    };
    apply_queue(&mut h, &feed(&[&r], None), &work.0, true).unwrap();
    let host = Mutex::new(h);
    let result = perform_action(
        &host,
        &work.0,
        &r.id,
        Decision::PhoneOnce(&record),
        None,
        |op, _| {
            if op == "pc.claim" {
                host.lock().unwrap().revoke_task(&r.task_id);
                Ok(json!({"claimed":true,"request_id":r.id}))
            } else {
                Ok(json!({"recorded":true,"request_id":r.id}))
            }
        },
    )
    .unwrap();
    assert_eq!(result["status"], "stopped");
    assert_eq!(
        result["reason"],
        "The native task was stopped before dispatch"
    );
}

#[test]
fn pc1_native_mode_requires_confirmed_current_record_and_rejects_replay() {
    let work = Sandbox::new();
    let r = request("pc.info", json!({}));
    let mut h = Host::default();
    let tick = unix_time().as_secs_f64();
    let mut frame = feed(&[&r], None);
    let id = "a".repeat(32);
    let decision = json!({
        "id":id, "task_id":r.task_id, "agent":r.agent, "principal":r.principal,
        "conversation_id":r.conversation_id, "mode":"yolo", "folder":work.0,
        "native_session":h.mode_sync.session(), "native_revision":0,
        "created_at":tick-1.0, "expires_at":tick+40.0, "confirmed_at":tick,
        "origin":{"channel":"telegram", "principal":"channel:telegram:dad",
            "link_generation":"generation", "pairing_generation":"b".repeat(32), "account_id_stated":"123"}
    });
    let tasks = json!({r.task_id.clone():{"conversation_id":r.conversation_id,"agent":r.agent,"principal":r.principal}});
    frame["mode_sync"] = json!({"decisions":[decision], "tasks":tasks, "revoked":[], "acknowledged":[]});
    for (field, bad) in [
        ("confirmed_at", Value::Null),
        ("expires_at", json!(tick-0.5)),
        ("folder", json!("relative")),
        ("native_revision", json!(7)),
        ("native_session", json!("f".repeat(32))),
        ("task_id", json!("c".repeat(32))),
        ("conversation_id", json!(uuid::Uuid::new_v4())),
        ("principal", json!("different-account")),
    ] {
        let mut bad_frame = frame.clone();
        bad_frame["mode_sync"]["decisions"][0][field] = bad;
        apply_queue(&mut h, &bad_frame, &work.0, true).unwrap();
        assert!(h.grants.is_empty(), "{field}");
        h.mode_sync.acknowledgements.clear();
    }
    apply_queue(&mut h, &frame, &work.0, false).unwrap();
    assert!(h.grants.is_empty());
    h.mode_sync.acknowledgements.clear();
    h.ended.insert(r.task_id.clone());
    apply_queue(&mut h, &frame, &work.0, true).unwrap();
    assert!(h.grants.is_empty());
    h.ended.clear();
    h.mode_sync.acknowledgements.clear();
    h.tainted.insert(r.task_id.clone());
    apply_queue(&mut h, &frame, &work.0, true).unwrap();
    assert!(h.grants.is_empty());
    h.tainted.clear();
    h.mode_sync.acknowledgements.clear();

    apply_queue(&mut h, &frame, &work.0, true).unwrap();
    let grant = &h.grants[&r.key()];
    assert_eq!(grant.mode, Mode::Yolo);
    assert!((now()+1798..=now()+1800).contains(&grant.until));
    assert_eq!(grant.origin.as_ref().unwrap().phone.channel, PhoneChannel::Telegram);
    assert_eq!(h.mode_sync.revision(&r.conversation_id), 1);
    assert_eq!(queue_view(&h)["mode_grants"][0]["phone_origin"]["channel"], "telegram");
    frame["mode_sync"]["acknowledged"] = json!([id]);
    apply_queue(&mut h, &frame, &work.0, true).unwrap();
    assert_eq!(h.mode_sync.revision(&r.conversation_id), 1);

    let mut another_agent = r.clone();
    another_agent.task_id = "f".repeat(32);
    another_agent.agent = "builder".into();
    h.mode(&TaskBinding::from(&another_agent), Mode::Auto, work.0.to_str().unwrap(), false, None).unwrap();
    let mut delegated = r.clone();
    delegated.task_id = "e".repeat(32);
    delegated.principal = "delegate".into();
    h.mode(&TaskBinding::from(&delegated), Mode::Auto, work.0.to_str().unwrap(), false, None).unwrap();
    let decision = &mut frame["mode_sync"]["decisions"][0];
    decision["id"] = json!("c".repeat(32));
    decision["mode"] = json!("off");
    decision["confirmed_at"] = Value::Null;
    decision["folder"] = Value::Null;
    decision["native_revision"] = json!(h.mode_sync.revision(&r.conversation_id));
    apply_queue(&mut h, &frame, &work.0, true).unwrap();
    assert!(!h.grants.contains_key(&r.key()) && !h.grants.contains_key(&another_agent.key()));
    assert!(h.grants.contains_key(&delegated.key()));
    h.grants.remove(&delegated.key());

    frame["mode_sync"]["decisions"] = json!([]);
    frame["mode_sync"]["revoked"] = json!([id]);
    apply_queue(&mut h, &frame, &work.0, true).unwrap();
    assert!(h.grants.is_empty());
}

#[test]
fn pc1_a_service_clock_slightly_ahead_of_windows_still_applies_but_far_ahead_or_expired_does_not() {
    let work = Sandbox::new();
    let r = request("pc.info", json!({}));
    let tick = unix_time().as_secs_f64();
    for (created, confirmed, expires, applied) in [
        (tick + 20.0, tick + 21.0, tick + 110.0, true),
        (tick + 45.0, tick + 46.0, tick + 135.0, false),
        (tick - 95.0, tick - 94.0, tick - 5.0, false),
    ] {
        let mut h = Host::default();
        let mut frame = feed(&[&r], None);
        let decision = json!({
            "id":"a".repeat(32), "task_id":r.task_id, "agent":r.agent, "principal":r.principal,
            "conversation_id":r.conversation_id, "mode":"yolo", "folder":work.0,
            "native_session":h.mode_sync.session(), "native_revision":0,
            "created_at":created, "expires_at":expires, "confirmed_at":confirmed,
            "origin":{"channel":"telegram", "principal":"channel:telegram:dad",
                "link_generation":"generation", "pairing_generation":"b".repeat(32), "account_id_stated":"123"}
        });
        let tasks = json!({r.task_id.clone():{"conversation_id":r.conversation_id,"agent":r.agent,"principal":r.principal}});
        frame["mode_sync"] = json!({"decisions":[decision], "tasks":tasks, "revoked":[], "acknowledged":[]});
        apply_queue(&mut h, &frame, &work.0, true).unwrap();
        assert_eq!(h.grants.contains_key(&r.key()), applied, "created {created} against {tick}");
        assert_eq!(h.mode_sync.acknowledgements["a".repeat(32).as_str()], if applied { "applied" } else { "refused" });
    }
}

#[test]
fn pc1_list_write_and_open_are_phone_eligible_but_a_protected_path_needs_windows() {
    let work = Sandbox::new();
    let path = work.0.join("fixture.txt");
    let secrets = work.0.join(".ssh");
    fs::create_dir(&secrets).unwrap();
    let list = request("pc.list", json!({"path":work.0}));
    let write = request("pc.write", json!({"path":path,"content":"hello"}));
    let open = request("pc.open", json!({"path":path}));
    let protected = request("pc.write", json!({"path":secrets.join("test"),"content":"fixture"}));
    let requests = [&list, &write, &open, &protected];
    let decisions: Vec<_> = requests.iter().map(|r| record(r, false)).collect();
    let mut h = Host::default();
    let (_, jobs) = apply_queue(&mut h, &feed(&requests, Some(json!(decisions))), &work.0, true).unwrap();
    assert_eq!(jobs.len(), 3);
    assert!(h.phone_review[&protected.id].contains("fresh native approval"));
}

#[cfg(windows)]
#[test]
fn pc1_faulty_mode_record_keeps_ordinary_approval_and_signs_actual_authorization() {
    let work = Sandbox::new();
    let file = work.0.join("ordinary.txt");
    fs::write(&file, "native result").unwrap();
    let request = request("pc.read", json!({"path":file}));
    let mut frame = feed(&[&request], None);
    frame["mode_sync"] = json!({"decisions":[{"mode":"yolo"},false]});
    let mut h = Host::default();
    h.signer = Some(Signer::new().unwrap());
    apply_queue(&mut h, &frame, &work.0, true).unwrap();
    assert!(h.grants.is_empty());
    let host = Mutex::new(h);
    let result = perform_action(&host, &work.0, &request.id, Decision::AllowOnce, work.0.to_str(),
        |op, frame| {
            assert!(!frame["signature"].as_str().unwrap().is_empty());
            match op {
                "pc.claim" => Ok(json!({"claimed":true,"request_id":request.id})),
                "pc.receipt" => {
                    let authorization = &frame["payload"]["authorization"];
                    assert_eq!(authorization["decision"], "allow_once");
                    assert_eq!(authorization["mode"], "approve");
                    assert!(authorization["channel"].is_null());
                    assert!(authorization["decided_at_ms"].as_u64().unwrap() > 0);
                    Ok(json!({"recorded":true,"request_id":request.id}))
                }
                _ => unreachable!(),
            }
        }).unwrap();
    assert_eq!(result["status"], "done");
    assert_eq!(result["content"], "native result");
    assert_eq!(result["server_receipt_recorded"], true);
}

#[test]
fn server_descriptions_reach_the_card_and_clear_with_the_next_queue() {
    let work = Sandbox::new();
    let r = request("pc.info", json!({}));
    let mut value = feed(&[&r], None);
    value["request_about"] = json!({&r.id: {"title": "Read this PC's details?"}});
    value["mode_sync"] = json!({"about": {"m1": {"title": "Turn on Auto?"}}});
    let mut h = Host::default();
    apply_queue(&mut h, &value, &work.0, true).unwrap();
    let view = queue_view(&h);
    assert_eq!(view["request_about"][&r.id]["title"], "Read this PC's details?");
    assert_eq!(view["mode_sync"]["about"]["m1"]["title"], "Turn on Auto?");
    apply_queue(&mut h, &feed(&[&r], None), &work.0, true).unwrap();
    assert!(queue_view(&h)["request_about"].is_null());
}
