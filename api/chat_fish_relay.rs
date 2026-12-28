//! Only the fish's deliberately shared turn can become a QQ private message.
use super::{Fault, Settings, fail, qq_id};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
enum Operation {
    State { uid: String },
    Preview { uid: String },
    Settings { uid: String, enabled: bool },
}
impl Operation {
    fn uid(&self) -> &str {
        match self {
            Self::State { uid } | Self::Preview { uid } | Self::Settings { uid, .. } => uid,
        }
    }
}
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Recipient {
    account: String,
    owner: String,
}
fn recipient(cfg: &Settings) -> Option<Recipient> {
    let rules = &cfg.rules.behavior;
    let account = &cfg.contacts.account_id;
    let owner = &rules.close_friend_qq;
    (qq_id(account)
        && qq_id(owner)
        && account != owner
        && *account == rules.close_friend_account_id
        && cfg.contacts.contains("private", owner))
    .then(|| Recipient {
        account: account.clone(),
        owner: owner.clone(),
    })
}
#[derive(Default, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Ledger {
    grant: Option<Recipient>,
    requested: String,
    draft_key: String,
    text: String,
    failed_key: String,
    retry_at: u64,
    #[serde(default)]
    review_key: String,
    #[serde(default)]
    review_after: u64,
    // A message informed by QQ context must not become a reusable public preview.
    #[serde(skip)]
    reviewed_text: Option<String>,
    // Reserving before QQ dispatch prevents a duplicate after an ambiguous receipt or restart.
    dispatch_day: String,
    dispatch_to: Option<Recipient>,
    #[serde(default)]
    dispatch_text: String,
    confirmed: bool,
}
struct Edition {
    scope: String,
    day: String,
    key: String,
    question: String,
    answer: String,
    links: Vec<String>,
    same_author: bool,
}
fn digest(bytes: impl AsRef<[u8]>) -> String {
    format!("{:x}", Sha256::digest(bytes.as_ref()))
}
#[cfg(any(target_os = "linux", test))]
impl Edition {
    fn from_public(public: &Value, cfg: &Settings) -> Result<Self, Fault> {
        let get = |k: &str| public[k].as_str().ok_or_else(Fault::service);
        let scope = get("scope")?;
        if public["status"] != "ready"
            || scope.len() != 64
            || !scope
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        {
            return Err(Fault::service());
        }
        let day = get("date")?;
        let question = get("question")?;
        let author = public["companion"].as_str();
        let binding = public.get("readingScope");
        let same_author = author == cfg.persona.shared().then(|| cfg.persona.name.trim())
            && binding.is_none_or(|s| {
                s.as_str().is_some_and(|scope| super::reading_memory::matches_owner(cfg, scope))
            });
        let reply = &public["reply"];
        let (answer, links) = if reply.is_null() {
            ("", Vec::new())
        } else {
            let answer = reply["text"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .ok_or_else(Fault::service)?;
            let references = reply["refs"]
                .as_array()
                .filter(|refs| !refs.is_empty() && refs.len() <= 8)
                .ok_or_else(Fault::service)?;
            let sources = public["sources"].as_array().ok_or_else(Fault::service)?;
            let links = references
                .iter()
                .map(|reference| {
                    sources
                        .iter()
                        .find(|source| source["bvid"] == *reference)
                        .and_then(|source| source["url"].as_str())
                        .map(str::to_owned)
                        .ok_or_else(Fault::service)
                })
                .collect::<Result<Vec<_>, _>>()?;
            (answer, links)
        };
        let key = digest(
            serde_json::to_vec(&json!([
                scope,
                day,
                question,
                binding.map_or_else(|| json!(author), |s| json!([author, s])),
                answer,
                links,
                cfg.persona,
                recipient(cfg)
            ]))
            .map_err(|_| Fault::bad())?,
        );
        Ok(Self {
            scope: scope.into(),
            day: day.into(),
            key,
            question: question.into(),
            answer: answer.into(),
            links,
            same_author,
        })
    }
}
impl Ledger {
    fn enabled(&self, to: &Option<Recipient>) -> bool {
        to.is_some() && self.grant == *to
    }
    fn phase(&self, d: &Edition, to: &Option<Recipient>) -> &'static str {
        if self.dispatch_day == d.day && to.is_some() && self.dispatch_to == *to {
            return if self.confirmed {
                "sent"
            } else {
                "unconfirmed"
            };
        }
        if d.answer.is_empty() {
            return "empty";
        }
        if !d.same_author {
            return "previous";
        }
        if self.draft_key == d.key {
            return "draft";
        }
        if self.failed_key == d.key {
            return "failed";
        }
        if self.requested == d.key {
            return "writing";
        }
        "available"
    }
    fn view(&self, d: &Edition, to: &Option<Recipient>) -> Value {
        let phase = self.phase(d, to);
        let visible = if matches!(phase, "sent" | "unconfirmed") {
            &self.dispatch_text
        } else if phase == "draft" {
            &self.text
        } else {
            ""
        };
        json!({"status":"ready","date":d.day,"enabled":self.enabled(to),"canEnable":to.is_some(),
            "phase":phase,"text":visible})
    }
    fn due(&self, d: &Edition, to: &Option<Recipient>, evening: bool, now: u64) -> bool {
        d.same_author && !d.answer.is_empty()
            && (self.requested == d.key || d.day > self.dispatch_day && evening && self.enabled(to))
            && (self.failed_key != d.key || now >= self.retry_at)
            && (self.requested == d.key || self.review_key != d.key || now >= self.review_after)
    }
}
pub(super) fn route(body: Value, source: crate::provider::RuntimeSource) -> Result<Value, Fault> {
    let op: Operation = super::parse(body)?;
    if !qq_id(op.uid()) {
        return Err(Fault::bad());
    }
    if source != crate::provider::RuntimeSource::Openwrt {
        return Err(Fault::service());
    }
    #[cfg(target_os = "linux")]
    return native::route(op, source);
    #[cfg(not(target_os = "linux"))]
    Err(Fault::service())
}
#[cfg(target_os = "linux")]
mod native {
    use super::super::{Managed, Session, Store, TRANSACTION, bili_fish, storage};
    use super::*;
    use crate::provider::RuntimeSource;
    use std::{
        ffi::CString,
        sync::{Mutex, MutexGuard},
        time::{Duration, SystemTime, UNIX_EPOCH},
    };
    static LOCK: Mutex<()> = Mutex::new(());
    fn lock() -> Result<MutexGuard<'static, ()>, Fault> {
        LOCK.lock().map_err(|_| Fault::service())
    }
    fn name(scope: &str) -> Result<CString, Fault> {
        CString::new(format!("fish-relay-{scope}.json")).map_err(|_| Fault::bad())
    }
    fn read(store: &Store, scope: &str) -> Result<Ledger, Fault> {
        let Store::Disk(dir) = store else {
            return Err(Fault::service());
        };
        let raw = crate::system_update_install::read_app_record(dir, &name(scope)?, 8192)
            .map_err(storage)?;
        raw.map(|b| serde_json::from_slice(&b).map_err(|_| Fault::service()))
            .transpose()
            .map(Option::unwrap_or_default)
    }
    fn save(store: &Store, scope: &str, ledger: &Ledger) -> Result<(), Fault> {
        let Store::Disk(dir) = store else {
            return Err(Fault::service());
        };
        crate::system_update_install::replace_app_record(
            dir,
            &name(scope)?,
            c".fish-relay.incoming",
            &serde_json::to_vec(ledger).map_err(|_| Fault::service())?,
        )
        .map_err(storage)
    }
    fn current(store: &Store) -> Result<(Settings, Edition), Fault> {
        let cfg = store.load().map_err(storage)?;
        let public = bili_fish::public_today()?;
        if public["status"] == "idle" {
            return Err(fail(409, "bili_uid_mismatch", "请先登录当前 B 站账号。"));
        }
        let day = Edition::from_public(&public, &cfg)?;
        Ok((cfg, day))
    }
    pub(super) fn route(op: Operation, source: RuntimeSource) -> Result<Value, Fault> {
        let store = Store::open(source).map_err(storage)?;
        let _guard = lock()?;
        let (cfg, day) = current(&store)?;
        if digest(op.uid()) != day.scope {
            return Err(fail(
                409,
                "bili_uid_mismatch",
                "B 站账号已变化，请刷新养鱼设置。",
            ));
        }
        let target = recipient(&cfg);
        let mut ledger = read(&store, &day.scope)?;
        match op {
            Operation::Preview { .. }
                if matches!(ledger.phase(&day, &target), "available" | "failed") =>
            {
                ledger.requested = day.key.clone();
                ledger.failed_key.clear();
                ledger.retry_at = 0;
                save(&store, &day.scope, &ledger)?;
            }
            Operation::Settings { enabled, .. } => {
                if enabled && target.is_none() {
                    return Err(fail(
                        409,
                        "target_not_allowed",
                        "请先绑定已获私聊授权的 QQ 主号。",
                    ));
                }
                ledger.grant = if enabled { target.clone() } else { None };
                save(&store, &day.scope, &ledger)?;
            }
            _ => (),
        }
        Ok(ledger.view(&day, &target))
    }
    fn clock() -> (u64, String, bool) {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let shifted = (now + 8 * 3600) as libc::time_t;
        let mut date = std::mem::MaybeUninit::<libc::tm>::uninit();
        // gmtime_r initializes the caller-supplied buffer on success.
        if unsafe { libc::gmtime_r(&shifted, date.as_mut_ptr()) }.is_null() {
            return (now, String::new(), false);
        }
        let t = unsafe { date.assume_init() };
        (
            now,
            format!(
                "{:04}-{:02}-{:02}",
                t.tm_year + 1900,
                t.tm_mon + 1,
                t.tm_mday
            ),
            t.tm_hour >= 21,
        )
    }
    fn compose(cfg: &Settings, day: &Edition) -> Result<String, Fault> {
        let model = bili_fish::saved_model(cfg).ok_or_else(Fault::service)?;
        let result: Value = super::super::runtime::exchange_body(
            std::path::Path::new("/var/run/elysium-bili/control.sock"),
            10005,
            "fish-relay-compose",
            json!({"model":model,"persona":cfg.persona,"question":day.question,"answer":day.answer}),
        )?;
        let text = result["text"]
            .as_str()
            .filter(|s| !s.trim().is_empty() && s.chars().count() <= 400 && !s.contains('\0'))
            .ok_or_else(Fault::service)?;
        Ok(format!("{}\n{}", text.trim(), day.links.join("\n")))
    }
    fn tick(source: RuntimeSource) -> Result<(), Fault> {
        let store = Store::open(source).map_err(storage)?;
        let (cfg, day) = current(&store)?;
        let (now, today, evening) = clock();
        if day.day != today {
            return Ok(());
        }
        let (needs_text, review) = {
            let _guard = lock()?;
            let ledger = read(&store, &day.scope)?;
            if !ledger.due(&day, &recipient(&cfg), evening, now) {
                return Ok(());
            }
            // Explicit preview never asks for the main account's message history.
            let review = cfg.rules.memory && ledger.requested != day.key;
            (ledger.draft_key != day.key && !review, review)
        };
        if needs_text {
            let result = compose(&cfg, &day);
            let _guard = lock()?;
            let (updated, latest) = current(&store)?;
            let (now, today, evening) = clock();
            if latest.key != day.key || today != day.day {
                return Ok(());
            }
            let mut ledger = read(&store, &day.scope)?;
            if !ledger.due(&latest, &recipient(&updated), evening, now) {
                return Ok(());
            }
            match result {
                Ok(text) => {
                    ledger.draft_key = day.key.clone();
                    ledger.text = text;
                    ledger.failed_key.clear();
                    ledger.requested.clear();
                }
                Err(_) => {
                    ledger.failed_key = day.key.clone();
                    ledger.retry_at = now + 600;
                    ledger.requested.clear();
                }
            }
            save(&store, &day.scope, &ledger)?;
            return Ok(());
        }
        if !evening {
            return Ok(());
        }
        // Review outside both locks. Only the public reply and its reader name cross to QQ.
        // All owner evidence stays inside the QQ worker and its chosen model.
        let session = Managed(source);
        let result = if review {
            let Some(to) = recipient(&cfg) else {
                return Ok(());
            };
            let mut request = json!({"accountId":to.account,"targetId":to.owner,"day":day.day,
                                     "answer":day.answer,"mode":cfg.persona.mode});
            if !cfg.persona.shared() {
                request["fishName"] = json!(bili_fish::question_reader(&day.question));
            }
            let reviewed: Result<Value, Fault> = session.request("fish-review", request);
            Some(reviewed.unwrap_or(Value::Null))
        } else {
            None
        };
        let Some(_grants) = TRANSACTION.poll()? else {
            return Ok(());
        };
        let _guard = lock()?;
        let (cfg, latest) = current(&store)?;
        let (now, today, evening) = clock();
        let to = recipient(&cfg);
        let mut ledger = read(&store, &day.scope)?;
        if day.key != latest.key
            || today != day.day
            || !ledger.enabled(&to)
            || !ledger.due(&latest, &to, evening, now)
            || cfg.rules.memory != review
            || !review && ledger.draft_key != day.key
            || ledger.requested == day.key
        {
            return Ok(());
        }
        let Some(to) = to else { return Ok(()) };
        let mut review_token = None;
        if let Some(result) = result {
            match review_result(&result, now) {
                Review::Send(text, token) => {
                    ledger.reviewed_text = Some(format!("{}\n{}", text, day.links.join("\n")));
                    ledger.failed_key.clear();
                    review_token = Some(token);
                }
                Review::Later(at) => {
                    ledger.review_key = day.key.clone();
                    ledger.review_after = at;
                    save(&store, &day.scope, &ledger)?;
                    return Ok(());
                }
            }
        }
        let status = session.reply_status("reply-status", json!({}))?;
        if status.qq.phase != "online" || status.qq.account_id != to.account {
            return Ok(());
        }
        dispatch(
            &mut ledger,
            &day,
            &to,
            now,
            |state| save(&store, &day.scope, state),
            |mut packet| {
                if let Some(token) = review_token {
                    packet["fishToken"] = Value::String(token);
                }
                session.call("send", packet).map(|_| ())
            },
        )
    }
    pub(super) fn start(source: RuntimeSource) -> std::io::Result<()> {
        std::thread::Builder::new()
            .name("fish-qq-relay".into())
            .spawn(move || {
                loop {
                    let _ = tick(source);
                    std::thread::sleep(Duration::from_secs(10));
                }
            })?;
        Ok(())
    }
}

#[derive(Debug, PartialEq)]
enum Review {
    Send(String, String),
    Later(u64),
}

fn review_result(value: &Value, now: u64) -> Review {
    match value["action"].as_str() {
        Some("send") => {
            if let (Some(text), Some(token)) = (value["text"].as_str(), value["token"].as_str())
                && !text.trim().is_empty()
                && text.chars().count() <= 400
                && !text.chars().any(char::is_control)
                && token.len() == 32
                && token.bytes().all(|b| b.is_ascii_hexdigit())
            {
                return Review::Send(text.to_owned(), token.to_owned());
            }
        }
        Some("skip") => return Review::Later(now + 86_400),
        Some("wait") => {
            if let Some(at) = value["at"].as_u64() {
                return Review::Later(at.clamp(now + 600, now + 86_400));
            }
        }
        _ => {}
    }
    Review::Later(now + 900)
}

fn dispatch(
    ledger: &mut Ledger,
    day: &Edition,
    to: &Recipient,
    now: u64,
    mut persist: impl FnMut(&Ledger) -> Result<(), Fault>,
    send: impl FnOnce(Value) -> Result<(), Fault>,
) -> Result<(), Fault> {
    if !day.same_author || !ledger.enabled(&Some(to.clone()))
        || (ledger.reviewed_text.is_none() && ledger.draft_key != day.key)
        || ledger.dispatch_day >= day.day
    {
        return Ok(());
    }
    ledger.dispatch_day = day.day.clone();
    ledger.dispatch_to = Some(to.clone());
    let text = if let Some(reviewed) = ledger.reviewed_text.take() {
        ledger.dispatch_text.clear();
        reviewed
    } else {
        ledger.dispatch_text = ledger.text.clone();
        ledger.text.clone()
    };
    ledger.confirmed = false;
    persist(ledger)?;
    match send(json!({"kind":"private","accountId":to.account,"targetId":to.owner,"text":text})) {
        Ok(()) => ledger.confirmed = true,
        // These two worker rejections happen before its call to QQ. The other failures can be ambiguous.
        Err(Fault::Action(_, ref reason, _))
            if reason == "target_not_allowed" || reason == "session_changed" =>
        {
            ledger.dispatch_day.clear();
            ledger.dispatch_to = None;
            ledger.dispatch_text.clear();
            ledger.failed_key = day.key.clone();
            ledger.retry_at = now + 600;
        }
        Err(_) => return Ok(()),
    }
    persist(ledger)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reviews_require_a_ticket_and_bounded_delay() {
        assert_eq!(
            review_result(&json!({"action":"send","text":"hi"}), 2),
            Review::Later(902)
        );
        assert_eq!(
            review_result(&json!({"action":"skip"}), 2),
            Review::Later(86_402)
        );
        assert_eq!(
            review_result(&json!({"action":"wait","at":1}), 2),
            Review::Later(602)
        );
        let token = "a".repeat(32);
        assert_eq!(
            review_result(&json!({"action":"send","text":"hi","token":token}), 2),
            Review::Send("hi".into(), token)
        );
    }
    #[test]
    fn private_wording_never_becomes_a_public_preview_or_survives_on_disk() {
        let cfg = config();
        let to = recipient(&cfg).unwrap();
        let day = Edition::from_public(&public(), &cfg).unwrap();
        let mut ledger = Ledger {
            grant: Some(to.clone()),
            reviewed_text: Some("PRIVATE_WORDING".into()),
            ..Default::default()
        };
        dispatch(
            &mut ledger,
            &day,
            &to,
            10,
            |s| {
                assert!(
                    !serde_json::to_string(s)
                        .unwrap()
                        .contains("PRIVATE_WORDING")
                );
                Ok(())
            },
            |packet| {
                assert_eq!(packet["text"], "PRIVATE_WORDING");
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(ledger.view(&day, &Some(to))["text"], "");
        assert!(ledger.confirmed);
    }
    fn config() -> Settings {
        let mut cfg = super::super::settings::defaults();
        cfg.contacts.account_id = "111".into();
        cfg.contacts.friends = "222\n333".into();
        cfg.rules.behavior.close_friend_account_id = "111".into();
        cfg.rules.behavior.close_friend_qq = "222".into();
        cfg
    }
    fn public() -> Value {
        json!({"status":"ready","scope":digest("444"),"date":"2026-12-01","question":"今天看到了什么？",
            "sources":[{"bvid":"BV1234567890","url":"https://www.bilibili.com/video/BV1234567890/?p=1"}],
            "reply":{"text":"我喜欢这个标签功能。","refs":["BV1234567890"]}})
    }
    #[test]
    fn a_mode_switch_cannot_relabel_an_edition_or_repeat_a_dispatch() {
        let mut cfg = config();
        let to = recipient(&cfg);
        let mut page = public();
        let old = Edition::from_public(&page, &cfg).unwrap();
        let mut ledger = Ledger {
            grant: to.clone(), draft_key: old.key.clone(), text: "朋友的转述".into(),
            ..Ledger::default()
        };
        cfg.persona.mode = super::super::settings::PersonaMode::Shared;
        let changed = Edition::from_public(&page, &cfg).unwrap();
        assert!(!ledger.due(&changed, &to, true, 1));
        assert_eq!(ledger.view(&changed, &to)["phase"], "previous");
        assert_eq!(ledger.view(&changed, &to)["text"], "");
        page["companion"] = json!(cfg.persona.name);
        let shared = Edition::from_public(&page, &cfg).unwrap();
        assert!(ledger.due(&shared, &to, true, 1));
        assert!(!ledger.due(&shared, &to, false, 1));
        assert_eq!(ledger.phase(&shared, &to), "available");
        ledger.dispatch_day = shared.day.clone();
        ledger.dispatch_to = to.clone();
        ledger.confirmed = true;
        assert!(!ledger.due(&old, &to, true, 1));
        assert_eq!(ledger.phase(&shared, &to), "sent");
    }

    #[test]
    fn bound_reading_cannot_be_shared_with_a_replacement_owner() {
        let mut cfg = config();
        cfg.persona.mode = super::super::settings::PersonaMode::Shared;
        cfg.rules.memory = true;
        let mut page = public();
        page["companion"] = json!(cfg.persona.name);
        page["op"] = json!("tick");
        super::super::reading_memory::attach(&mut page, &cfg, |_| None);
        let original = Edition::from_public(&page, &cfg).unwrap();
        assert!(original.same_author);
        let ledger = Ledger {
            draft_key: original.key, text: "上次的预览".into(), ..Ledger::default()
        };
        cfg.rules.memory = false;
        let paused = Edition::from_public(&page, &cfg).unwrap();
        assert_eq!(ledger.view(&paused, &recipient(&cfg))["text"], "");
        cfg.rules.memory = true;
        cfg.rules.behavior.close_friend_qq = "333".into();
        let changed = Edition::from_public(&page, &cfg).unwrap();
        let to = recipient(&cfg);
        let ledger = Ledger { grant: to.clone(), ..ledger };
        assert_eq!(ledger.phase(&changed, &to), "previous");
        assert!(!ledger.due(&changed, &to, true, 1));
    }

    #[test]
    fn shared_turn_and_configured_voice_determine_the_draft() {
        let mut cfg = config();
        let mut pub_day = public();
        let first = Edition::from_public(&pub_day, &cfg).unwrap();
        pub_day["privateDiary"] = json!("PRIVATE_CANARY");
        assert_eq!(Edition::from_public(&pub_day, &cfg).unwrap().key, first.key);
        cfg.persona.voice = "另一种已保存的 QQ 语气".into();
        assert_ne!(Edition::from_public(&pub_day, &cfg).unwrap().key, first.key);
        cfg.contacts.friends = "333".into();
        assert!(recipient(&cfg).is_none());
        assert!(
            serde_json::from_value::<Operation>(
                json!({"op":"preview","uid":"444","targetId":"333"})
            )
            .is_err()
        );
    }
    #[test]
    fn preview_cannot_dispatch_and_reserved_day_survives_a_lost_receipt() {
        let cfg = config();
        let to = recipient(&cfg).unwrap();
        let day = Edition::from_public(&public(), &cfg).unwrap();
        let mut ledger = Ledger {
            draft_key: day.key.clone(),
            text: "测试文案".into(),
            ..Default::default()
        };
        dispatch(
            &mut ledger,
            &day,
            &to,
            1,
            |_| panic!("disabled"),
            |_| panic!("preview sent"),
        )
        .unwrap();
        ledger.grant = Some(to.clone());
        assert!(!ledger.due(&day, &Some(to.clone()), false, 1));
        assert!(ledger.due(&day, &Some(to.clone()), true, 1));
        let mut disk = vec![];
        dispatch(
            &mut ledger,
            &day,
            &to,
            1,
            |s| {
                disk = serde_json::to_vec(s).unwrap();
                Ok(())
            },
            |p| {
                assert_eq!(
                    p,
                    json!({"kind":"private","accountId":"111","targetId":"222","text":"测试文案"})
                );
                Err(Fault::service())
            },
        )
        .unwrap();
        let mut recovered: Ledger = serde_json::from_slice(&disk).unwrap();
        assert_eq!(recovered.phase(&day, &Some(to.clone())), "unconfirmed");
        dispatch(
            &mut recovered,
            &day,
            &to,
            2,
            |_| panic!("already reserved"),
            |_| panic!("duplicate"),
        )
        .unwrap();
    }
    #[test]
    fn safe_predispatch_failure_backs_off_and_confirmed_delivery_is_final() {
        let cfg = config();
        let to = recipient(&cfg).unwrap();
        let d = Edition::from_public(&public(), &cfg).unwrap();
        let mut l = Ledger {
            grant: Some(to.clone()),
            draft_key: d.key.clone(),
            text: "草稿".into(),
            ..Default::default()
        };
        dispatch(
            &mut l,
            &d,
            &to,
            10,
            |_| Ok(()),
            |_| Err(fail(409, "session_changed", "")),
        )
        .unwrap();
        assert!(!l.due(&d, &Some(to.clone()), true, 20));
        assert!(l.due(&d, &Some(to.clone()), true, 610));
        dispatch(&mut l, &d, &to, 610, |_| Ok(()), |_| Ok(())).unwrap();
        assert_eq!(l.phase(&d, &Some(to.clone())), "sent");
        let mut changed = cfg.clone();
        changed.rules.behavior.close_friend_qq = "333".into();
        let new_day = Edition::from_public(&public(), &changed).unwrap();
        let other = recipient(&changed);
        assert_eq!(l.view(&new_day, &other)["phase"], "available");
        assert_eq!(l.view(&new_day, &other)["text"], "");
        assert!(!l.due(&new_day, &other, true, 700));
        assert!(!l.due(&d, &Some(to), true, 5000));
    }
}
pub(in crate::server) fn start(source: crate::provider::RuntimeSource) -> std::io::Result<()> {
    #[cfg(target_os = "linux")]
    if source == crate::provider::RuntimeSource::Openwrt {
        return native::start(source);
    }
    Ok(())
}
