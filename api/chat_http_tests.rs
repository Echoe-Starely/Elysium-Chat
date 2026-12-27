use super::*;
use crate::auth::{
    LocalAuthenticationService, PasswordCredential, SystemAuthClock, SystemSecureRandom,
};
use std::cell::RefCell;

#[test]
fn full_legacy_character_description_fits_in_the_native_persona() {
    let mut persona = settings::defaults().persona;
    persona.summary = "🌸".repeat(8000);
    assert!(persona.valid());
    persona.summary.push('字');
    assert!(!persona.valid());
}

#[cfg(target_os = "linux")]
#[test]
fn gateway_checks_the_worker_identity_before_sending_credentials() {
    use std::io::Read;
    use std::os::unix::net::UnixListener;
    let path = std::env::temp_dir().join(format!("chat-identity-{}.sock", std::process::id()));
    let listener = UnixListener::bind(&path).unwrap();
    let wrong_uid = unsafe { libc::geteuid() }.wrapping_add(1);
    assert!(
        runtime::exchange(
            &path,
            wrong_uid,
            "verify",
            json!({"config":{"model":{"apiKey":"test-only"}}})
        )
        .is_err()
    );
    let (mut connection, _) = listener.accept().unwrap();
    let mut bytes = Vec::new();
    connection.read_to_end(&mut bytes).unwrap();
    assert!(bytes.is_empty());
    std::fs::remove_file(path).unwrap();
}

#[cfg(target_os = "linux")]
#[test]
fn settings_and_key_survive_reopen_on_private_storage() {
    use std::fs::{self, File};
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
    if unsafe { libc::geteuid() } != 0 {
        return;
    } // Production records are root-owned.
    let path = std::env::temp_dir().join(format!("elysium-chat-settings-{}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
    let mut legacy = json!(settings::defaults());
    legacy["persona"]["voice"] = json!("保持原样");
    for (name, bytes) in [
        ("chat-state.json", serde_json::to_vec(&legacy).unwrap()),
        ("model-api-key", b"legacy-fixture-key".to_vec()),
    ] {
        fs::write(path.join(name), bytes).unwrap();
        fs::set_permissions(path.join(name), fs::Permissions::from_mode(0o600)).unwrap();
    }
    let store = Store::Disk(File::open(&path).unwrap());
    let mut migrated = store.load().unwrap();
    assert_eq!(migrated.persona.voice, "保持原样");
    assert_eq!(migrated.api_key, "legacy-fixture-key");
    migrated.api_key = "rotated-fixture-key".into();
    store.save(&migrated).unwrap();
    let reopened = Store::Disk(File::open(&path).unwrap()).load().unwrap();
    assert_eq!(reopened.api_key, "rotated-fixture-key");
    assert_eq!(
        fs::metadata(path.join("settings.json"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o600
    );
    let session = TestSession { calls: RefCell::default() };
    let current = store.load().unwrap();
    update("clear-key", json!({}), RuntimeSource::Openwrt, &store, &session, current).unwrap();
    let cleared = store.load().unwrap();
    assert!(cleared.api_key.is_empty() && !cleared.verified);
    assert_eq!(cleared.persona.voice, "保持原样");
    assert!(!path.join("model-api-key").exists());
    assert_eq!(session.calls.borrow()[0].0, "pause");
    for name in ["settings.json", "chat-state.json", "reply-preference.json"] {
        fs::remove_file(path.join(name)).unwrap();
    }
    fs::remove_dir(path).unwrap();
}

#[cfg(target_os = "linux")]
#[test]
#[ignore = "run from the repository root on Linux with Python 3"]
fn native_gateway_worker_exchange() {
    use std::io::{BufRead, BufReader, Write};
    use std::path::PathBuf;
    use std::process::{Command, Stdio};
    struct Connected(PathBuf);
    impl Session for Connected {
        fn call(&self, action: &str, data: Value) -> Result<Runtime, Fault> {
            runtime::exchange(&self.0, unsafe { libc::geteuid() }, action, data)
        }
        fn media(&self, scope: Value) -> Result<media::ImageData, Fault> {
            runtime::exchange_body(&self.0, unsafe { libc::geteuid() }, "media", scope)
        }
        fn start(&self) -> Result<(), Fault> {
            unreachable!()
        }
    }
    let mut driver = Command::new("python3")
        .args(["-B", "tests/native_chat_gateway_fixture.py"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut reader = BufReader::new(driver.stdout.take().unwrap());
    let mut input = driver.stdin.take().unwrap();
    let mut next = || {
        let mut s = String::new();
        reader.read_line(&mut s).unwrap();
        serde_json::from_str::<Value>(&s).unwrap()
    };
    let ready = next();
    let session = Connected(PathBuf::from(ready["path"].as_str().unwrap()));
    let source = RuntimeSource::Openwrt;
    let store = Store::Preview;
    let initial = settings::defaults();
    let login = act(
        "login",
        json!({}),
        source,
        &store,
        &session,
        initial.clone(),
    )
    .unwrap();
    assert!(
        login["login"]["qrDataUrl"]
            .as_str()
            .unwrap()
            .starts_with("data:image/svg+xml;base64,")
    );
    writeln!(input, "online").unwrap();
    assert_eq!(next(), true);
    let live = act("sync", json!({}), source, &store, &session, initial.clone()).unwrap();
    assert_eq!(live["directory"].as_array().unwrap().len(), 2);
    update("config",json!({"model":{"provider":"custom","baseUrl":ready["model"],"model":"fixture"},"apiKey":"model-token"}),source,&store,&session,initial).unwrap();
    update(
        "persona",
        json!({"name":"清风","summary":"","voice":"按我写的语气","boundaries":""}),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    let mut rules = store.load().unwrap().rules;
    rules.trigger = "mention".into();
    rules.group_replies = true;
    rules.instructions = "只用我保存的指引".into();
    update(
        "rules",
        json!(rules),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    update(
        "contacts",
        json!({"accountId":"101101","friends":"202202","groups":"303303"}),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    act(
        "verify",
        json!({}),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    let sent = act(
        "send",
        json!({"kind":"private","targetId":"202202","accountId":"101101","text":"手动消息"}),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    assert_eq!(sent["usage"]["sent"], 1);
    act(
        "enable",
        json!({}),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    writeln!(input, "incoming").unwrap();
    let recorded = next();
    assert_eq!(
        recorded["calls"],
        json!(["send_private_msg", "send_group_msg"])
    );
    let assert_prompt = |prompt: &Value, instructions: &str, message: &str| {
        let messages = prompt.as_array().unwrap();
        assert_eq!(messages.len(), 4);
        assert_eq!(messages[0], json!({"role":"system","content":format!("清风\n\n按我写的语气\n\n{instructions}")}));
        assert_eq!(messages[1]["role"], "user");
        let clock: Value = serde_json::from_str(messages[1]["content"].as_str().unwrap()).unwrap();
        assert_eq!(clock["source"], "Elysium OS 系统时钟");
        assert_eq!(messages[2]["role"], "user");
        let hint: Value = serde_json::from_str(messages[2]["content"].as_str().unwrap()).unwrap();
        assert_eq!(hint["type"], "qq_reply_style");
        assert!(!hint["guidance"].as_str().unwrap().contains(message));
        assert_eq!(messages[3], json!({"role":"user","content":message}));
    };
    assert_prompt(&recorded["prompt"], "只用我保存的指引", "收到的消息 42");
    let observed = poll(&session, source, &store, "state", true).unwrap();
    assert_eq!(observed["usage"]["sent"], 2);
    assert_eq!(observed["usage"]["received"], 1);
    assert_eq!(observed["messages"].as_array().unwrap().len(), 3);
    assert!(!observed.to_string().contains("model-token"));
    use base64::{Engine, engine::general_purpose::STANDARD};
    let mut gif = STANDARD
        .decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
        .unwrap();
    assert_eq!(gif.pop(), Some(0x3b));
    // A valid 1x1 GIF with a 96 KiB comment extension also exercises the large IPC read.
    gif.extend_from_slice(&[0x21, 0xfe]);
    for _ in 0..384 {
        gif.push(255);
        gif.extend_from_slice(&[b'x'; 255]);
    }
    gif.extend_from_slice(&[0, 0x3b]);
    let packet = json!({"accountId":"101101","kind":"private","targetId":"202202","text":"",
        "attachment":{"type":"sticker","dataUrl":format!("data:image/gif;base64,{}",STANDARD.encode(&gif))}});
    let sent = act(
        "send-media",
        packet,
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    let id = sent["messages"]
        .as_array()
        .unwrap()
        .iter()
        .flat_map(|message| message["segments"].as_array().into_iter().flatten())
        .find(|segment| segment["type"] == "sticker")
        .unwrap()["mediaId"]
        .as_str()
        .unwrap();
    let image = media::read(&format!("101101/private/202202/{id}"), &store, &session).unwrap();
    assert_eq!(image.status, 200);
    assert!(
        image
            .headers
            .contains(&("Content-Type".into(), "image/gif".into()))
    );
    assert!(
        image
            .headers
            .contains(&("Cache-Control".into(), "private, no-store".into()))
    );
    assert_eq!(image.body, gif);
    assert!(media::read(&format!("101101/group/303303/{id}"), &store, &session).is_err());
    assert!(matches!(
        media::read(&format!("999999/private/202202/{id}"), &store, &session),
        Err(Fault::Action(403, _, _))
    ));
    let mut revised = store.load().unwrap().rules;
    revised.trigger = "wake-word".into();
    revised.wake_words = "爱莉；\n，，;,, ".into();
    revised.instructions = "仅使用刚保存的指引".into();
    let refreshed = update(
        "rules",
        json!(revised),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    assert_eq!(refreshed["enabled"], true);
    assert!(refreshed.get("resumeToken").is_none());
    writeln!(input, "wake-after-save").unwrap();
    let calls = next();
    let messages = calls.as_array().unwrap();
    assert_eq!(messages.len(), 2);
    for (prompt, text) in messages.iter().zip(["爱莉，能看到信息吗", "，，"]) {
        assert_prompt(prompt, "仅使用刚保存的指引", text);
    }
    act(
        "pause",
        json!({}),
        source,
        &store,
        &session,
        store.load().unwrap(),
    )
    .unwrap();
    let asset = act("library-add", json!({
        "accountId":"101101", "kind":"sticker", "name":"测试动图", "description":"本次测试",
        "dataUrl":"data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
    }),source,&store,&session,store.load().unwrap()).unwrap();
    let saved_id = asset["mediaLibrary"][0]["id"].as_str().unwrap();
    let delivered = act("send-media",json!({"accountId":"101101","kind":"group","targetId":"303303",
        "text":"","attachment":{"type":"library","id":saved_id}}),source,&store,&session,store.load().unwrap()).unwrap();
    assert_eq!(delivered["usage"]["sent"].as_u64().unwrap(), asset["usage"]["sent"].as_u64().unwrap()+1);
    assert!(delivered["usage"]["today"]["groupReceived"].as_u64().unwrap() >= 3);
    let removed = act("library-remove",json!({"accountId":"101101","id":saved_id}),
        source,&store,&session,store.load().unwrap()).unwrap();
    assert_eq!(removed["mediaLibrary"],json!([]));
    drop(input);
    assert!(driver.wait().unwrap().success());
}

struct TestSession {
    calls: RefCell<Vec<(String, Value)>>,
}

#[cfg(target_os = "linux")]
mod reply_persistence {
    use super::*;
    use std::cell::Cell;
    use std::fs::{self, File};
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
    use std::path::PathBuf;

    struct Temp(PathBuf);
    impl Temp {
        fn new(case: &str) -> Self {
            let path = std::env::temp_dir().join(format!("chat-reply-{case}-{}", std::process::id()));
            fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
            Self(path)
        }
        fn open(&self) -> Store { Store::Disk(File::open(&self.0).unwrap()) }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            for name in ["settings.json", "reply-preference.json"] {
                if self.0.join(name).is_file() { fs::remove_file(self.0.join(name)).unwrap(); }
            }
            fs::remove_dir(&self.0).unwrap();
        }
    }

    struct Worker {
        account: Cell<&'static str>, online: Cell<bool>, running: Cell<bool>,
        contacts_ready: Cell<Option<bool>>,
        eligible: Cell<bool>, legacy: Cell<bool>, absent: Cell<bool>, requests: RefCell<Vec<String>>,
    }
    impl Worker {
        fn new() -> Self {
            Self { account: Cell::new("123"), online: Cell::new(true), running: Cell::new(false),
                contacts_ready: Cell::new(Some(false)),
                eligible: Cell::new(true), legacy: Cell::new(false), absent: Cell::new(false),
                requests: RefCell::default() }
        }
        fn count(&self, action: &str) -> usize {
            self.requests.borrow().iter().filter(|value| value.as_str() == action).count()
        }
    }
    impl Session for Worker {
        fn call(&self, action: &str, _: Value) -> Result<Runtime, Fault> {
            self.requests.borrow_mut().push(action.to_owned());
            if self.absent.get() { return Err(Fault::Absent); }
            match action {
                "enable" => self.running.set(true),
                "pause" => self.running.set(false),
                _ => panic!("unexpected runtime action {action}"),
            }
            let mut live = json!(Runtime::offline());
            live["online"] = json!(self.online.get());
            live["connected"] = json!(self.online.get());
            live["enabled"] = json!(self.running.get());
            live["qq"]["accountId"] = json!(self.account.get());
            Ok(serde_json::from_value(live).unwrap())
        }
        fn reply_status(&self, action: &str, data: Value) -> Result<runtime::ReplyStatus, Fault> {
            self.requests.borrow_mut().push(action.to_owned());
            if self.absent.get() { return Err(Fault::Absent); }
            if self.legacy.get() && action == "reply-status" {
                return Err(fail(422, "unknown_action", "legacy"));
            }
            match action {
                "restore-contacts" => {
                    assert!(self.online.get() && !self.running.get() && !self.legacy.get());
                    assert_eq!(self.contacts_ready.get(), Some(false));
                    assert_eq!(data, json!({"contacts":{"accountId":"123","friends":"456","groups":""}}));
                    self.contacts_ready.set(Some(true));
                }
                "restore-enabled" => {
                    assert!(!self.legacy.get() && self.eligible.get() && !self.running.get());
                    assert_eq!(data["accountId"], self.account.get());
                    assert_eq!(data["config"]["contacts"]["accountId"], self.account.get());
                    self.running.set(true);
                }
                "reply-status" => assert_eq!(data, json!({"includeContactsReady":true})),
                "state" => assert_eq!(data, json!({})),
                _ => panic!("unexpected probe {action}"),
            }
            Ok(serde_json::from_value(json!({
                "enabled":self.running.get(), "restoreEligible":self.eligible.get(), "connected":self.online.get(),
                "contactsReady":if self.legacy.get() { None } else { self.contacts_ready.get() },
                "qq":{"phase":if self.online.get() {"online"} else {"offline"}, "accountId":self.account.get()},
            })).unwrap())
        }
        fn start(&self) -> Result<(), Fault> { panic!("unexpected QQ start") }
    }
    fn config() -> Settings {
        let mut cfg = settings::defaults();
        cfg.verified = true;
        cfg.model.model = "fixture".into();
        cfg.contacts = Contacts {account_id:"123".into(), friends:"456".into(), groups:String::new()};
        cfg.rules.trigger = "always".into();
        cfg.rules.private_replies = true;
        cfg
    }

    #[test]
    fn inbox_needs_only_valid_grants_for_the_online_account() {
        if unsafe { libc::geteuid() } != 0 { return; }
        let location = Temp::new("inbox");
        let store = location.open();
        let mut cfg = config();
        cfg.verified = false;
        cfg.model.model.clear();
        cfg.rules.trigger = "manual".into();
        cfg.rules.private_replies = false;
        let mut coordinator = reply_restore::Coordinator::default();
        for preference in [ReplyPreference::Unset, ReplyPreference::Paused,
                           ReplyPreference::Enabled { account_id: "123".into() }] {
            if preference != ReplyPreference::Unset {
                store.set_reply_preference(&preference).unwrap();
            }
            let worker = Worker::new();
            worker.eligible.set(false);
            cfg.contacts.friends = "invalid".into();
            store.save(&cfg).unwrap();
            coordinator.reconcile(&store, &worker).unwrap();
            cfg.contacts.friends = "456".into();
            store.save(&cfg).unwrap();
            worker.online.set(false);
            coordinator.reconcile(&store, &worker).unwrap();
            worker.online.set(true);
            worker.account.set("999");
            coordinator.reconcile(&store, &worker).unwrap();
            worker.account.set("123");
            worker.contacts_ready.set(None); // 1.0.4 worker
            coordinator.reconcile(&store, &worker).unwrap();
            assert_eq!(worker.count("restore-contacts"), 0);
            worker.contacts_ready.set(Some(false));
            coordinator.reconcile(&store, &worker).unwrap();
            coordinator.reconcile(&store, &worker).unwrap();
            assert_eq!(worker.count("restore-contacts"), 1);
            assert_eq!(worker.count("restore-enabled") + worker.count("enable") + worker.count("pause"), 0);
            assert_eq!(store.reply_preference().unwrap(), preference);
        }
        fs::write(location.0.join("reply-preference.json"), b"invalid").unwrap();
        let worker = Worker::new();
        assert!(coordinator.reconcile(&store, &worker).is_err());
        assert_eq!(worker.count("restore-contacts"), 1);
        assert!(!worker.running.get());
    }

    #[test]
    fn confirmed_choice_survives_a_cold_start_without_a_dashboard() {
        if unsafe { libc::geteuid() } != 0 { return; }
        let location = Temp::new("boot");
        let store = location.open();
        let cfg = config();
        store.save(&cfg).unwrap();
        let worker = Worker::new();
        let enabled = act("enable",json!({}),RuntimeSource::Openwrt,&store,&worker,cfg).unwrap();
        assert_eq!(enabled["replyEnabledOnRestart"], true);
        let record = location.0.join("reply-preference.json");
        assert_eq!(fs::metadata(&record).unwrap().permissions().mode() & 0o777, 0o600);
        assert_eq!(serde_json::from_slice::<Value>(&fs::read(record).unwrap()).unwrap(),
                   json!({"mode":"enabled","accountId":"123"}));
        let restarted = Worker::new();
        let store = location.open();
        let mut coordinator = reply_restore::Coordinator::default();
        restarted.absent.set(true);
        assert!(matches!(coordinator.reconcile(&store,&restarted), Err(Fault::Absent)));
        restarted.absent.set(false);
        restarted.online.set(false);
        coordinator.reconcile(&store,&restarted).unwrap();
        restarted.online.set(true);
        restarted.account.set("999");
        coordinator.reconcile(&store,&restarted).unwrap();
        restarted.account.set("123");
        restarted.eligible.set(false);
        coordinator.reconcile(&store,&restarted).unwrap();
        assert_eq!(restarted.count("restore-contacts"), 1);
        restarted.eligible.set(true);
        let mut saved = store.load().unwrap();
        saved.verified = false; store.save(&saved).unwrap();
        coordinator.reconcile(&store,&restarted).unwrap();
        saved.verified = true; saved.contacts.friends.clear(); store.save(&saved).unwrap();
        coordinator.reconcile(&store,&restarted).unwrap();
        assert_eq!(restarted.count("restore-enabled"), 0);
        store.save(&config()).unwrap();
        coordinator.reconcile(&store,&restarted).unwrap();
        coordinator.reconcile(&store,&restarted).unwrap();
        assert_eq!(restarted.count("restore-enabled"), 1);
        assert_eq!(restarted.count("restore-contacts"), 1);
        assert_eq!(restarted.count("enable") + restarted.count("state"), 0);
        restarted.absent.set(true);
        let paused = act("pause",json!({}),RuntimeSource::Openwrt,&store,&restarted,store.load().unwrap()).unwrap();
        assert_eq!(paused["replyEnabledOnRestart"], false);
        restarted.absent.set(false);
        coordinator.reconcile(&location.open(), &restarted).unwrap();
        assert!(!restarted.running.get());
        assert_eq!(restarted.count("restore-enabled"), 1);
        assert_eq!(store.reply_preference().unwrap(), ReplyPreference::Paused);
    }

    #[test]
    fn legacy_migration_requires_a_running_matching_account_and_never_calls_enable() {
        if unsafe { libc::geteuid() } != 0 { return; }
        let location = Temp::new("migration");
        let store = location.open();
        store.save(&config()).unwrap();
        let worker = Worker::new();
        worker.legacy.set(true);
        for (account, online, running) in [("123",true,false),("999",true,true),("123",false,true)] {
            worker.account.set(account); worker.online.set(online); worker.running.set(running);
            let mut coordinator = reply_restore::Coordinator::default();
            let previous = worker.count("state");
            for _ in 0..3 { coordinator.reconcile(&store,&worker).unwrap(); }
            assert_eq!(worker.count("state"), previous + 1);
            assert_eq!(store.reply_preference().unwrap(), ReplyPreference::Unset);
        }
        worker.online.set(true);
        let mut coordinator = reply_restore::Coordinator::default();
        coordinator.reconcile(&store,&worker).unwrap();
        assert_eq!(store.reply_preference().unwrap(), ReplyPreference::Enabled {account_id:"123".into()});
        assert_eq!(worker.count("enable") + worker.count("restore-enabled"), 0);
        worker.absent.set(true);
        assert!(act("stop-environment",json!({}),RuntimeSource::Openwrt,&store,&worker,store.load().unwrap()).is_err());
        assert_eq!(location.open().reply_preference().unwrap(), ReplyPreference::Paused);
    }
}

#[test]
fn a_poll_cannot_reject_a_write_or_reapply_grants_during_it() {
    use std::sync::mpsc;
    use std::time::Duration;

    let gate = Transactions::new();
    let restoring = gate.poll().unwrap().unwrap();
    let (admitted, running) = mpsc::channel();
    let (starting, started) = mpsc::channel();
    std::thread::scope(|scope| {
        let (finished, finish) = mpsc::channel();
        let transactions = &gate;
        scope.spawn(move || {
            starting.send(()).unwrap();
            let result = transactions.change();
            admitted.send(result.is_ok()).unwrap();
            let _ = finish.recv_timeout(Duration::from_secs(5));
        });
        started.recv_timeout(Duration::from_secs(5)).unwrap();
        // Observe the writer's result channel; probing its try-lock can itself reject the writer.
        assert!(matches!(running.recv_timeout(Duration::from_millis(50)), Err(mpsc::RecvTimeoutError::Timeout)));
        drop(restoring);
        assert!(running.recv_timeout(Duration::from_secs(5)).unwrap());
        assert!(gate.poll().unwrap().is_none());
        assert!(matches!(gate.change(), Err(Fault::Action(409, code, _)) if code == "chat_busy"));

        let session = TestSession {
            calls: RefCell::default(),
        };
        for action in ["state", "refresh"] {
            poll(
                &session,
                RuntimeSource::Mock,
                &Store::Preview,
                action,
                false,
            )
            .unwrap();
        }
        assert!(
            session
                .calls
                .borrow()
                .iter()
                .all(|(_, payload)| payload == &json!({}))
        );
        finished.send(()).unwrap();
    });
    assert!(gate.poll().unwrap().is_some());
}

#[cfg(target_os = "linux")]
#[test]
fn read_in_flight_filters_the_worker_snapshot_with_the_latest_grants() {
    use std::fs::{self, File};
    use std::os::unix::fs::DirBuilderExt;
    if unsafe { libc::geteuid() } != 0 {
        return;
    }
    let path = std::env::temp_dir().join(format!("chat-grant-race-{}", std::process::id()));
    fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
    let store = Store::Disk(File::open(&path).unwrap());
    let mut original = settings::defaults();
    original.contacts = Contacts {
        account_id: "12".into(),
        friends: "34".into(),
        groups: String::new(),
    };
    store.save(&original).unwrap();
    struct Revoking<'a>(&'a Store);
    impl Session for Revoking<'_> {
        fn call(&self, action: &str, data: Value) -> Result<Runtime, Fault> {
            assert_eq!((action, data), ("state", json!({})));
            let mut latest = self.0.load().unwrap();
            latest.contacts.friends.clear();
            self.0.save(&latest).unwrap();
            let mut old_snapshot = json!(Runtime::offline());
            old_snapshot["online"] = json!(true);
            old_snapshot["qq"]["accountId"] = json!("12");
            old_snapshot["messages"] = json!([{"id":"m","targetId":"34","kind":"private","direction":"incoming","text":"old","createdAt":"2026-01-01T00:00:00Z"}]);
            Ok(serde_json::from_value(old_snapshot).unwrap())
        }
        fn start(&self) -> Result<(), Fault> {
            unreachable!()
        }
    }
    let response = poll(
        &Revoking(&store),
        RuntimeSource::Mock,
        &store,
        "state",
        false,
    )
    .unwrap();
    assert_eq!(response["messages"], json!([]));
    assert_eq!(response["contacts"]["friends"], "");
    fs::remove_file(path.join("settings.json")).unwrap();
    fs::remove_dir(path).unwrap();
}
impl Session for TestSession {
    fn call(&self, action: &str, data: Value) -> Result<Runtime, Fault> {
        self.calls.borrow_mut().push((action.into(), data));
        let mut state = json!(Runtime::offline());
        state["online"] = json!(true);
        state["connected"] = json!(true);
        state["enabled"] = json!(action == "enable");
        state["qq"] = json!({"phase":"online","accountName":"Test","accountId":"12"});
        state["directory"] = json!([{"id":"34","kind":"private","name":"Friend"},{"id":"34","kind":"group","name":"Group"}]);
        Ok(serde_json::from_value(state).unwrap())
    }
    fn start(&self) -> Result<(), Fault> {
        Ok(())
    }
}

#[test]
fn polling_an_absent_worker_never_starts_qq_and_login_starts_it_once() {
    struct Absent(std::cell::Cell<u32>);
    impl Session for Absent {
        fn call(&self, _: &str, _: Value) -> Result<Runtime, Fault> {
            Err(Fault::Absent)
        }
        fn start(&self) -> Result<(), Fault> {
            self.0.set(self.0.get() + 1);
            Ok(())
        }
    }

    let worker = Absent(std::cell::Cell::new(0));
    for action in ["state", "refresh"] {
        for locked in [false, true] {
            poll(&worker, RuntimeSource::Openwrt, &Store::Preview, action, locked).unwrap();
        }
    }
    assert_eq!(worker.0.get(), 0);
    act("login", json!({}), RuntimeSource::Openwrt, &Store::Preview, &worker, settings::defaults()).unwrap();
    assert_eq!(worker.0.get(), 1);
}

#[test]
fn saved_permissions_prompts_and_key_follow_actual_account() {
    let source = RuntimeSource::Mock;
    let store = Store::Preview;
    let session = TestSession {
        calls: RefCell::default(),
    };
    let mut cfg = settings::defaults();
    cfg.model.model = "local".into();
    cfg.api_key = "test-private-key".into();
    cfg.verified = true;
    cfg.persona.voice = "  原文  ".into();
    cfg.rules.trigger = "always".into();
    cfg.rules.private_replies = true;
    cfg.rules.instructions = "我保存的回复规则".into();
    cfg.contacts = Contacts {
        groups: "".into(),
        friends: "34".into(),
        account_id: "12".into(),
    };
    let response = act("enable", json!({}), source, &store, &session, cfg.clone()).unwrap();
    let config = session.calls.borrow()[0].1["config"].clone();
    assert_eq!(config["model"]["apiKey"], "test-private-key");
    assert_eq!(config["rules"]["instructions"], "我保存的回复规则");
    assert_eq!(config["persona"]["voice"], "  原文  ");
    assert!(!response.to_string().contains("test-private-key"));
    let mut send = json!({"kind":"group","targetId":"34","accountId":"12","text":"smoke"});
    assert!(matches!(
        act("send", send.clone(), source, &store, &session, cfg.clone()),
        Err(Fault::Action(403, _, _))
    ));
    send["kind"] = json!("private");
    send["accountId"] = json!("45");
    assert!(matches!(
        act("send", send.clone(), source, &store, &session, cfg.clone()),
        Err(Fault::Action(403, _, _))
    ));
    send["accountId"] = json!("12");
    act("send", send, source, &store, &session, cfg.clone()).unwrap();
    let unknown = json!({"friends":"77","groups":"","accountId":"12"});
    assert!(matches!(
        update("contacts", unknown, source, &store, &session, cfg),
        Err(Fault::Action(409, _, _))
    ));
}
#[test]
fn legacy_migration_preserves_authored_text_but_requires_new_account_grants() {
    let mut old = json!(settings::defaults());
    old["rules"]["vision"] = json!(true);
    old["rules"]["trigger"] = json!("mention");
    old["persona"]["summary"] = json!("来自旧版的资料");
    old["model"]["verified"] = json!(true);
    old["contacts"] = json!({"friends":"123","groups":"456"});
    old["qq"] = json!({"accountId":"100","bridgeUrl":"example.invalid"});
    let migrated = settings::migrate(old, "migrated-key".into()).unwrap();
    assert_eq!(migrated.persona.summary, "来自旧版的资料");
    assert_eq!(migrated.rules.trigger, "mention");
    assert_eq!(migrated.api_key, "migrated-key");
    assert!(!migrated.verified);
    assert!(migrated.contacts.account_id.is_empty());
}
#[test]
fn public_login_only_contains_an_offline_rendered_qr() {
    let mut input = json!(Runtime::offline());
    input["login"] =
        json!({"phase":"qr","message":"扫码","qrUrl":"https://test.invalid/unique-qq-token"});
    let live: Runtime = serde_json::from_value(input).unwrap();
    let result = live.public(RuntimeSource::Openwrt, &settings::defaults(), None);
    assert!(
        result["login"]["qrDataUrl"]
            .as_str()
            .unwrap()
            .starts_with("data:image/svg+xml;base64,")
    );
    assert!(!result.to_string().contains("unique-qq-token"));
    assert!(!result.to_string().contains("qrUrl"));
}
#[test]
fn actual_routes_require_login_csrf_and_reject_retired_connection_fields() {
    let password =
        PasswordCredential::create_admin(b"chat-native-test", &SystemSecureRandom).unwrap();
    let auth =
        LocalAuthenticationService::new(password, SystemAuthClock, SystemSecureRandom, false);
    let mut req = AuthRequest {
        path: PREFIX,
        method: "GET",
        content_type: Some("application/json"),
        host: Some("router.test"),
        origin: Some("http://router.test"),
        cookie: None,
        csrf_token: None,
        body: &[],
    };
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 401);
    let login = auth.handle(AuthRequest {
        method: "POST",
        path: "/api/v1/auth/login",
        body: br#"{"username":"Elysium","password":"chat-native-test"}"#,
        ..req
    });
    req.cookie = Some(login.headers[0].1.split(';').next().unwrap());
    req.method = "POST";
    req.path = "/api/v1/chat/models";
    req.body = br#"{"provider":"deepseek","baseUrl":"https://api.deepseek.com"}"#;
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 403);
    req.path = "/api/v1/chat/config";
    req.body=br#"{"model":{"provider":"custom","baseUrl":"https://example.invalid","model":"m"},"qq":{"bridgeUrl":"http://elsewhere"}}"#;
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 403);
    req.csrf_token = Some(login.body["csrfToken"].as_str().unwrap());
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 400);
    req.body=br#"{"model":{"provider":"custom","baseUrl":"https://example.invalid","model":"m"},"apiKey":"user-saved-secret"}"#;
    let r = route(req, RuntimeSource::Mock, &auth);
    assert_eq!(r.status, 200);
    let state: Value = serde_json::from_slice(&r.body).unwrap();
    assert_eq!(state["model"]["apiKeyConfigured"], true);
    assert!(!state.to_string().contains("user-saved-secret"));
    assert!(!state["online"].as_bool().unwrap());
    req.body =
        br#"{"model":{"provider":"custom","baseUrl":"https://example.invalid","model":"   "}}"#;
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 422);
    req.path = "/api/v1/chat/rules";
    let mut rules = settings::defaults().rules;
    rules.trigger = "wake-word".into();
    rules.wake_words = " ;；\n ".into();
    let invalid = serde_json::to_vec(&rules).unwrap();
    req.body = &invalid;
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 422);
    let saved = route(
        AuthRequest {
            method: "GET",
            path: PREFIX,
            body: b"",
            ..req
        },
        RuntimeSource::Mock,
        &auth,
    );
    let after: Value = serde_json::from_slice(&saved.body).unwrap();
    assert_eq!(after["model"], state["model"]);
    assert_eq!(after["rules"], state["rules"]);

    // Seed the directory grant normally confirmed by the online QQ worker.
    let mut cfg = Store::Preview.load().unwrap();
    cfg.contacts = Contacts { account_id: "12".into(), friends: "34\n56".into(), ..Contacts::default() };
    Store::Preview.save(&cfg).unwrap();
    let post_rules = |rules: &Value| {
        let body = serde_json::to_vec(rules).unwrap();
        let response = route(AuthRequest { body: &body, ..req }, RuntimeSource::Mock, &auth);
        assert_eq!(response.status, 200);
        let state: Value = serde_json::from_slice(&response.body).unwrap();
        state["rules"].clone()
    };
    let mut rules = json!(cfg.rules);
    let schedule = json!(["09:05", "21:30"]);
    rules["behavior"]["closeFriendQq"] = json!("34");
    rules["behavior"]["closeFriendAccountId"] = json!("12");
    rules["behavior"]["closeFriendTimes"] = schedule.clone();
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendTimes"], schedule);
    rules["behavior"].as_object_mut().unwrap().remove("closeFriendTimes");
    rules["memory"] = json!(true);
    let legacy_edit = post_rules(&rules);
    assert_eq!(legacy_edit["memory"], true);
    assert_eq!(legacy_edit["behavior"]["closeFriendTimes"], schedule);
    rules["behavior"]["closeFriendQq"] = json!("56");
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendTimes"], json!([]));
    assert!(Store::Preview.load().unwrap().rules.behavior.close_friend_times.is_empty());

    rules["behavior"]["closeFriendIntervalMinutes"] = json!(75);
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendIntervalMinutes"], 75);
    rules["behavior"].as_object_mut().unwrap().remove("closeFriendIntervalMinutes");
    rules["behavior"]["closeFriendTimes"] = json!([]);
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendIntervalMinutes"], 75);
    let mut old = rules.clone();
    for field in ["closeFriendTimes", "closeFriendQq", "closeFriendAccountId"] {
        old["behavior"].as_object_mut().unwrap().remove(field);
    }
    assert_eq!(post_rules(&old)["behavior"]["closeFriendIntervalMinutes"], 75);
    old.as_object_mut().unwrap().remove("behavior");
    assert_eq!(post_rules(&old)["behavior"]["closeFriendIntervalMinutes"], 75);
    rules["behavior"]["closeFriendTimes"] = json!(["07:45"]);
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendIntervalMinutes"], 0);
    rules["behavior"]["closeFriendIntervalMinutes"] = json!(60);
    let conflict = serde_json::to_vec(&rules).unwrap();
    assert_eq!(route(AuthRequest { body: &conflict, ..req }, RuntimeSource::Mock, &auth).status, 422);
    assert_eq!(Store::Preview.load().unwrap().rules.behavior.close_friend_times, ["07:45"]);
    rules["behavior"]["closeFriendTimes"] = json!([]);
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendIntervalMinutes"], 60);
    rules["behavior"]["closeFriendIntervalMinutes"] = json!(0);
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendIntervalMinutes"], 0);
    rules["behavior"]["closeFriendIntervalMinutes"] = json!(90);
    post_rules(&rules);
    rules["behavior"]["closeFriendQq"] = json!("34");
    rules["behavior"].as_object_mut().unwrap().remove("closeFriendIntervalMinutes");
    assert_eq!(post_rules(&rules)["behavior"]["closeFriendIntervalMinutes"], 0);
    rules["behavior"]["closeFriendAccountId"] = json!("999");
    let foreign = serde_json::to_vec(&rules).unwrap();
    assert_eq!(route(AuthRequest { body: &foreign, ..req }, RuntimeSource::Mock, &auth).status, 422);

    req.path = "/api/v1/chat/actions/login";
    req.body = b"{}";
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 503);
    req.path = "/api/v1/chat/actions/refresh-qr";
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 503);
    req.body = br#"{"force":true}"#;
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 400);
    req.csrf_token = None;
    assert_eq!(route(req, RuntimeSource::Mock, &auth).status, 403);
}

#[test]
fn catalog_uses_only_the_secret_bound_to_the_requested_service() {
    let mut cfg = settings::defaults();
    cfg.api_key = "private-fixture-key".into();
    let body = json!({"provider":cfg.model.provider,"baseUrl":format!("{}/",cfg.model.base_url)});
    let (model, key) = catalog_request(body, &cfg).unwrap();
    assert!(model.model.is_empty());
    assert_eq!(key, cfg.api_key);
    let other = json!({"provider":"custom","baseUrl":"https://other.invalid"});
    assert!(catalog_request(other, &cfg).unwrap().1.is_empty());
    let changed = json!({"provider":"custom","baseUrl":cfg.model.base_url});
    assert!(catalog_request(changed, &cfg).unwrap().1.is_empty());
    let keyless = json!({"provider":"deepseek","baseUrl":"https://other.invalid"});
    assert!(
        matches!(catalog_request(keyless, &cfg), Err(Fault::Action(422,code,_)) if code == "model_key_required")
    );
    let fresh = json!({"provider":"custom","baseUrl":"https://other.invalid","apiKey":"draft-key"});
    assert_eq!(catalog_request(fresh, &cfg).unwrap().1, "draft-key");
    assert_eq!(cfg.api_key, "private-fixture-key");
}

#[test]
fn media_send_checks_account_and_target_and_cannot_regrant_contacts() {
    let source = RuntimeSource::Mock;
    let session = TestSession {
        calls: RefCell::default(),
    };
    let mut cfg = settings::defaults();
    cfg.contacts = Contacts {
        account_id: "12".into(),
        friends: "34".into(),
        groups: String::new(),
    };
    let mut packet = json!({"accountId":"12","kind":"private","targetId":"34","text":"","attachment":{"type":"face","id":"14"}});
    assert!(
        act(
            "send",
            packet.clone(),
            source,
            &Store::Preview,
            &session,
            cfg.clone()
        )
        .is_err()
    );
    packet["kind"] = json!("group");
    assert!(matches!(
        act(
            "send-media",
            packet.clone(),
            source,
            &Store::Preview,
            &session,
            cfg.clone()
        ),
        Err(Fault::Action(403, _, _))
    ));
    packet["kind"] = json!("private");
    packet["accountId"] = json!("99");
    assert!(matches!(
        act(
            "send-media",
            packet.clone(),
            source,
            &Store::Preview,
            &session,
            cfg.clone()
        ),
        Err(Fault::Action(403, _, _))
    ));
    assert!(session.calls.borrow().is_empty());
    packet["accountId"] = json!("12");
    act(
        "send-media",
        packet.clone(),
        source,
        &Store::Preview,
        &session,
        cfg,
    )
    .unwrap();
    assert_eq!(*session.calls.borrow(), vec![("send".into(), packet)]);
}

#[test]
fn library_actions_admit_only_explicit_metadata_and_raster_content() {
    let session = TestSession { calls: RefCell::default() };
    let apply = |action, body| act(action, body, RuntimeSource::Mock, &Store::Preview, &session, settings::defaults());
    let upload = json!({"accountId":"12", "kind":"reference", "name":"参考图", "description":"面板说明",
        "dataUrl":"data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"});
    for (field, value) in [("dataUrl", "file:///tmp/local"), ("name", " "), ("kind", "remote"), ("accountId", "../")] {
        let mut invalid = upload.clone();
        invalid[field] = json!(value);
        assert!(apply("library-add", invalid).is_err());
    }
    let mut extra = upload.clone();
    extra["system"] = json!("injected");
    assert!(apply("library-add", extra).is_err());
    assert!(apply("library-remove", json!({"accountId":"12","id":"../"})).is_err());
    assert!(session.calls.borrow().is_empty());
    let removal = json!({"accountId":"12","id":"a".repeat(32)});
    apply("library-add", upload.clone()).unwrap();
    apply("library-remove", removal.clone()).unwrap();
    assert_eq!(*session.calls.borrow(), vec![("library-add".into(),upload), ("library-remove".into(),removal)]);
}

#[test]
fn media_admission_authenticates_before_size_and_requires_json_and_csrf() {
    let auth = LocalAuthenticationService::new(
        PasswordCredential::create_admin(b"media-fixture", &SystemSecureRandom).unwrap(),
        SystemAuthClock,
        SystemSecureRandom,
        false,
    );
    let mut request = AuthRequest {
        method: "POST",
        path: SEND_MEDIA_PATH,
        content_type: Some("application/json"),
        host: Some("router.test"),
        origin: Some("http://router.test"),
        cookie: None,
        csrf_token: None,
        body: &[],
    };
    let oversized = Some(media::MAX_REQUEST as u64 + 1);
    assert_eq!(
        media_upload_length(request, oversized, &auth)
            .unwrap_err()
            .status,
        401
    );
    let login = auth.handle(AuthRequest {
        path: "/api/v1/auth/login",
        body: br#"{"username":"Elysium","password":"media-fixture"}"#,
        ..request
    });
    request.cookie = Some(login.headers[0].1.split(';').next().unwrap());
    assert_eq!(
        media_upload_length(request, oversized, &auth)
            .unwrap_err()
            .status,
        403
    );
    request.csrf_token = Some(login.body["csrfToken"].as_str().unwrap());
    assert_eq!(
        media_upload_length(request, oversized, &auth)
            .unwrap_err()
            .status,
        413
    );
    assert_eq!(
        media_upload_length(request, None, &auth)
            .unwrap_err()
            .status,
        411
    );
    assert_eq!(
        media_upload_length(request, Some(media::MAX_REQUEST as u64), &auth).unwrap(),
        media::MAX_REQUEST
    );
    request.content_type = Some("text/html");
    assert_eq!(
        media_upload_length(request, Some(10), &auth)
            .unwrap_err()
            .status,
        415
    );
    let get = AuthRequest {
        method: "GET",
        path: "/api/v1/chat/media/12/private/34/abcdef0123456789abcdef0123456789",
        cookie: None,
        ..request
    };
    assert_eq!(route(get, RuntimeSource::Mock, &auth).status, 401);
}

#[test]
fn live_http_reads_large_chat_bodies_only_after_authentication() {
    use crate::{
        http_transport::Connection, network_gateway::DisabledNetworkBusinessGateway,
        package_recovery::DisabledRecovery,
    };
    use std::{
        io::{Read, Write},
        net::{TcpListener, TcpStream},
        sync::Arc,
        time::Duration,
    };
    let auth: Arc<dyn AuthenticationService> = Arc::new(LocalAuthenticationService::new(
        PasswordCredential::create_admin(b"media-transport-fixture", &SystemSecureRandom).unwrap(),
        SystemAuthClock,
        SystemSecureRandom,
        false,
    ));
    let login = auth.handle(AuthRequest {
        method: "POST",
        path: "/api/v1/auth/login",
        host: Some("router.test"),
        origin: Some("http://router.test"),
        content_type: Some("application/json"),
        cookie: None,
        csrf_token: None,
        body: br#"{"username":"Elysium","password":"media-transport-fixture"}"#,
    });
    let cookie = login.headers[0].1.split(';').next().unwrap();
    let csrf = login.body["csrfToken"].as_str().unwrap();
    let request = |headers: &str, length: usize, body: &[u8]| {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (server, _) = listener.accept().unwrap();
        client
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        std::thread::scope(|scope| {
            scope.spawn(|| {
                super::super::handle_connection(
                    Connection::new(server),
                    RuntimeSource::Mock,
                    &DisabledNetworkBusinessGateway,
                    &auth,
                    &DisabledRecovery,
                    (None, None),
                    None,
                )
                .unwrap()
            });
            write!(client,"POST {SEND_MEDIA_PATH} HTTP/1.1\r\nHost: router.test\r\nOrigin: http://router.test\r\nContent-Type: application/json\r\n{headers}Content-Length: {length}\r\n\r\n").unwrap();
            client.write_all(body).unwrap();
            let mut response = String::new();
            client.read_to_string(&mut response).unwrap();
            response
        })
    };
    // No body is sent in either of these cases; a server that tries to read it
    // before rejecting the request will time out.
    assert!(request("", media::MAX_REQUEST, &[]).starts_with("HTTP/1.1 401 "));
    let headers = format!("Cookie: {cookie}\r\n");
    assert!(request(&headers, media::MAX_REQUEST, &[]).starts_with("HTTP/1.1 403 "));
    let headers = format!("{headers}X-Elysium-CSRF: {csrf}\r\n");
    assert!(request(&headers, media::MAX_REQUEST + 1, &[]).starts_with("HTTP/1.1 413 "));
    let mut raster = base64::Engine::decode(
        &base64::engine::general_purpose::STANDARD,
        "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7",
    )
    .unwrap();
    raster.resize(96 * 1024, 0);
    let data = format!(
        "data:image/gif;base64,{}",
        base64::Engine::encode(&base64::engine::general_purpose::STANDARD, raster)
    );
    let body = serde_json::to_vec(
        &json!({"accountId":"9191919191","kind":"private","targetId":"3434","text":"",
        "attachment":{"type":"image","dataUrl":data}}),
    )
    .unwrap();
    let response = request(&headers, body.len(), &body);
    assert!(response.starts_with("HTTP/1.1 403 "));
    assert!(response.contains("target_not_allowed"));
}

include!("chat_model_independence_tests.rs");
