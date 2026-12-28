//! Authenticated access to the independent Bilibili reading worker.
use super::bilibili::{unavailable, valid_bvid, valid_id, valid_text};
use super::{Fault, parse, qq_id};
use crate::provider::RuntimeSource;
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Preferences {
    interests: Vec<String>,
    exclude: Vec<String>,
    thoughts: bool,
}

impl Preferences {
    fn valid(&self) -> bool {
        [&self.interests, &self.exclude]
            .into_iter()
            .all(|labels| labels.len() <= 12 && labels.iter().all(|label| valid_text(label, 80)))
    }
}

#[derive(Clone, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Profile {
    name: String,
    description: String,
    style: String,
    boundaries: String,
}

impl Profile {
    fn valid(&self) -> bool {
        valid_text(&self.name, 40)
            && [&self.description, &self.style, &self.boundaries]
                .into_iter()
                .all(|text| {
                    !text.trim().is_empty()
                        && text.chars().count() <= 1200
                        && text
                            .chars()
                            .all(|ch| !ch.is_control() || matches!(ch, '\n' | '\t'))
                })
    }

    #[cfg(any(target_os = "linux", test))]
    fn trim(&mut self) {
        for field in [
            &mut self.name,
            &mut self.description,
            &mut self.style,
            &mut self.boundaries,
        ] {
            *field = field.trim().to_owned();
        }
    }
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Actions {
    comment: bool,
    share: bool,
    mention: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    publish_comment: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    publish_danmaku: Option<bool>,
    owner_uid: String,
    owner_name: String,
}

fn valid_owner(uid: &str, name: &str) -> bool {
    (uid.is_empty() && name.is_empty()) || (qq_id(uid) && valid_text(name, 40))
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Schedule {
    enabled: bool,
    windows: Vec<Window>,
    daily_limit: u8,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Window {
    start: String,
    end: String,
    wakes: u8,
}

fn minutes(time: &str) -> Option<usize> {
    if !super::settings::clock(time) {
        return None;
    }
    Some(time[..2].parse::<usize>().ok()? * 60 + time[3..].parse::<usize>().ok()?)
}

impl Schedule {
    pub(super) fn valid(&self) -> bool {
        if !(1..=12).contains(&self.daily_limit)
            || self.windows.len() > 6
            || (self.enabled && self.windows.is_empty())
        {
            return false;
        }
        let mut occupied = [false; 1440];
        for window in &self.windows {
            let Some(start) = minutes(&window.start) else {
                return false;
            };
            let Some(end) = (if window.end == "24:00" {
                Some(1440)
            } else {
                minutes(&window.end)
            }) else {
                return false;
            };
            let length = if end < start {
                end + 1440 - start
            } else {
                end - start
            };
            if !(1..=12).contains(&window.wakes) || usize::from(window.wakes) > length {
                return false;
            }
            for offset in 0..length {
                if std::mem::replace(&mut occupied[(start + offset) % 1440], true) {
                    return false;
                }
            }
        }
        true
    }
}

#[derive(Deserialize, Serialize)]
#[serde(
    tag = "op",
    rename_all = "lowercase",
    rename_all_fields = "camelCase",
    deny_unknown_fields
)]
enum Operation {
    State {},
    Diaryclock {
        #[serde(
            default,
            deserialize_with = "optional_field",
            skip_serializing_if = "Option::is_none"
        )]
        time: Option<String>,
    },
    Persona {
        #[serde(
            default,
            deserialize_with = "optional_field",
            skip_serializing_if = "Option::is_none"
        )]
        profile: Option<Profile>,
    },
    Diary {
        uid: String,
        #[serde(
            default,
            deserialize_with = "optional_field",
            skip_serializing_if = "Option::is_none"
        )]
        date: Option<String>,
    },
    Diaryrun {
        uid: String,
        #[serde(
            default,
            deserialize_with = "optional_field",
            skip_serializing_if = "Option::is_none"
        )]
        date: Option<String>,
        request_id: String,
    },
    Actions {
        uid: String,
        actions: Actions,
    },
    Draft {
        uid: String,
        bvid: String,
        request_id: String,
    },
    Settings {
        uid: String,
        settings: Preferences,
    },
    Run {
        uid: String,
        request_id: String,
        #[serde(
            default,
            deserialize_with = "optional_field",
            skip_serializing_if = "Option::is_none"
        )]
        bvid: Option<String>,
    },
    Feedback {
        uid: String,
        bvid: String,
        value: FeedbackChoice,
    },
    Schedule {
        uid: String,
        schedule: Schedule,
    },
}

fn optional_field<'de, D, T>(input: D) -> Result<Option<T>, D::Error>
where
    D: serde::Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(input).map(Some)
}

pub(super) fn valid_date(value: &str) -> bool {
    let date = value.as_bytes();
    if date.len() != 10
        || date[4] != b'-'
        || date[7] != b'-'
        || !date
            .iter()
            .enumerate()
            .all(|(i, ch)| matches!(i, 4 | 7) || ch.is_ascii_digit())
    {
        return false;
    }
    let year = value[..4].parse::<u16>().unwrap_or(0);
    let month = value[5..7].parse::<u8>().unwrap_or(0);
    let day = value[8..].parse::<u8>().unwrap_or(0);
    let days = match month {
        2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        _ => 0,
    };
    year > 0 && (1..=days).contains(&day)
}

#[cfg(any(target_os = "linux", test))]
#[derive(Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum DiaryStatus {
    Collecting,
    WaitingForReading,
    Ready,
}

#[cfg(any(target_os = "linux", test))]
impl DiaryStatus {
    pub(super) fn from_reply(value: &Value) -> Result<Option<Self>, Fault> {
        value
            .get("diaryStatus")
            .map(|field| Self::deserialize(field).map_err(|_| unavailable()))
            .transpose()
    }
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum FeedbackChoice {
    More,
    Less,
    None,
}

impl Operation {
    fn valid(&self) -> bool {
        match self {
            Self::State {} => true,
            Self::Diaryclock { time } => time.as_deref().is_none_or(super::settings::clock),
            Self::Persona { profile } => profile.as_ref().is_none_or(Profile::valid),
            Self::Diary { uid, date } => qq_id(uid) && date.as_deref().is_none_or(valid_date),
            Self::Diaryrun {
                uid,
                date,
                request_id,
            } => qq_id(uid) && date.as_deref().is_none_or(valid_date) && valid_id(request_id),
            Self::Actions { uid, actions } => {
                qq_id(uid) && valid_owner(&actions.owner_uid, &actions.owner_name)
            }
            Self::Draft {
                uid,
                bvid,
                request_id,
            } => qq_id(uid) && valid_bvid(bvid) && valid_id(request_id),
            Self::Settings { uid, settings } => qq_id(uid) && settings.valid(),
            Self::Run {
                uid,
                request_id,
                bvid,
            } => qq_id(uid) && valid_id(request_id) && bvid.as_deref().is_none_or(valid_bvid),
            Self::Feedback { uid, bvid, .. } => qq_id(uid) && valid_bvid(bvid),
            Self::Schedule { uid, schedule } => qq_id(uid) && schedule.valid(),
        }
    }

    #[cfg(any(target_os = "linux", test))]
    fn uid(&self) -> Option<&str> {
        match self {
            Self::State {} | Self::Persona { .. } | Self::Diaryclock { .. } => None,
            Self::Settings { uid, .. }
            | Self::Diary { uid, .. }
            | Self::Diaryrun { uid, .. }
            | Self::Actions { uid, .. }
            | Self::Draft { uid, .. }
            | Self::Run { uid, .. }
            | Self::Feedback { uid, .. }
            | Self::Schedule { uid, .. } => Some(uid),
        }
    }
}

pub(super) fn route(value: Value, source: RuntimeSource) -> Result<Value, Fault> {
    let op: Operation = parse(value)?;
    if !op.valid() {
        return Err(Fault::bad());
    }
    if source != RuntimeSource::Openwrt {
        return Err(unavailable());
    }
    #[cfg(target_os = "linux")]
    {
        use serde_json::json;
        let mut request = json!(&op);
        if matches!(op, Operation::Run { .. } | Operation::Draft { .. } | Operation::Diaryrun { .. }) {
            apply_reading_config(&mut request, &reading_config(source)?);
            // Empty and already-written days can be handled without a model.
            if request["model"].is_null() && !matches!(op, Operation::Diaryrun { .. }) {
                return Ok(json!({"status":"error","error":"model_required"}));
            }
        }
        projection::reply(&op, exchange(request)?)
    }
    #[cfg(not(target_os = "linux"))]
    Err(unavailable())
}

#[cfg(target_os = "linux")]
fn reading_config(source: RuntimeSource) -> Result<super::Settings, Fault> {
    super::Store::open(source)
        .and_then(|store| store.load_settings())
        .map_err(super::storage)
}

// Bind both to the same settings snapshot, after parsing the untrusted operation.
// Never send contacts, QQ rules or conversation history to the reading daemon.
#[cfg(any(target_os = "linux", test))]
fn apply_reading_config(request: &mut Value, cfg: &super::Settings) {
    request["model"] = serde_json::json!(saved_model(cfg));
    if cfg.persona.shared() {
        request["companion"] = serde_json::json!(cfg.persona);
        super::reading_memory::attach(request, cfg, |owner| {
            super::Managed(RuntimeSource::Openwrt).request("reading-topics", owner).ok()
        });
    } else if matches!(request["op"].as_str(), Some("tick" | "diaryrun"))
        && valid_text(&cfg.persona.name, 80)
    {
        // A separate diary needs only the questioner's display name, never the QQ profile.
        request["questioner"] = serde_json::json!(cfg.persona.name.trim());
    }
}

#[cfg(target_os = "linux")]
fn exchange(request: Value) -> Result<Value, Fault> {
    // The kernel peer UID is checked before writing any saved model credentials.
    let dated_read = matches!(request["op"].as_str(), Some("diary" | "diaryrun"))
        && request.get("date").is_some();
    super::runtime::exchange_body(
        std::path::Path::new("/var/run/elysium-bili/control.sock"),
        10005,
        "bilibili-fish",
        request,
    )
    .map_err(|error| match error {
        // The worker is authoritative about the current Beijing day.
        Fault::Action(400, code, _) if dated_read && code == "bili_request_invalid" => Fault::bad(),
        _ => unavailable(),
    })
}

#[cfg(target_os = "linux")]
pub(super) fn public_today() -> Result<Value, Fault> {
    let reply = super::runtime::exchange_body(
        std::path::Path::new("/var/run/elysium-bili/control.sock"),
        10005,
        "bilibili-fish-public",
        serde_json::json!({"op":"today"}),
    )
    .map_err(|_| unavailable())?;
    projection::public_reply(reply)
}

pub(in crate::server) fn start_schedule(source: RuntimeSource) -> std::io::Result<()> {
    if source != RuntimeSource::Openwrt {
        return Ok(());
    }
    #[cfg(target_os = "linux")]
    super::reading_memory::start(source)?;
    #[cfg(target_os = "linux")]
    std::thread::Builder::new()
        .name("bilibili-schedule".into())
        .spawn(move || {
            loop {
                let _ = schedule_tick(exchange, || reading_config(source));
                std::thread::sleep(std::time::Duration::from_secs(15));
            }
        })?;
    Ok(())
}

#[cfg(any(target_os = "linux", test))]
fn schedule_tick(
    mut send: impl FnMut(Value) -> Result<Value, Fault>,
    config: impl FnOnce() -> Result<super::Settings, Fault>,
) -> Result<(), Fault> {
    #[derive(Deserialize)]
    #[serde(
        tag = "status",
        rename_all = "lowercase",
        rename_all_fields = "camelCase",
        deny_unknown_fields
    )]
    enum Wakeup {
        Idle {},
        Due { uid: String, request_id: String },
    }
    let reply = send(serde_json::json!({"op":"due"}))?;
    let due: Wakeup = serde_json::from_value(reply).map_err(|_| unavailable())?;
    if let Wakeup::Due { uid, request_id } = due {
        if !qq_id(&uid) || !valid_id(&request_id) {
            return Err(unavailable());
        }
        let mut request = serde_json::json!({"op":"tick", "uid":uid, "requestId":request_id});
        apply_reading_config(&mut request, &config()?);
        send(request)?;
    }
    Ok(())
}

#[cfg(any(target_os = "linux", test))]
pub(super) fn saved_model(cfg: &super::Settings) -> Option<Value> {
    let model = &cfg.model;
    let key = &cfg.api_key;
    if !model.valid()
        || !valid_text(&model.model, 128)
        || key.len() > 2048
        || !key.bytes().all(|ch| ch.is_ascii_graphic())
        || (model.provider == "deepseek" && key.is_empty())
    {
        return None;
    }
    Some(serde_json::json!({"baseUrl":model.base_url, "model":model.model, "apiKey":key}))
}

// The only variable part of a separate diary greeting is the saved reader name.
#[cfg(any(target_os = "linux", test))]
pub(super) fn question_reader(question: &str) -> Option<&str> {
    question
        .strip_suffix("，今天在 B 站看到了什么？挑一件你最想和我聊的事吧。")
        .filter(|name| *name == name.trim() && valid_text(name, 40))
}

#[cfg(any(target_os = "linux", test))]
mod projection {
    use super::super::bilibili::Cue;
    use super::*;
    use serde_json::json;

    fn safe_error(value: &str) -> &str {
        match value {
            "bili_uid_mismatch"
            | "bili_storage"
            | "bili_login_pending"
            | "bili_fish_busy"
            | "bili_read_busy"
            | "bili_network"
            | "bili_material_unavailable"
            | "bili_feed_invalid"
            | "bili_response_invalid"
            | "bili_identity_invalid"
            | "bili_cookie_invalid"
            | "bili_fish_interrupted"
            | "bili_feedback_record"
            | "bili_daily_limit"
            | "bili_draft_record"
            | "bili_draft_disabled"
            | "model_required"
            | "model_auth"
            | "model_quota"
            | "model_rate_limited"
            | "model_timeout"
            | "model_unavailable"
            | "model_vision_unavailable"
            | "model_response" => value,
            _ => "bili_fish_failed",
        }
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "camelCase", deny_unknown_fields)]
    struct RecallDiagnostic {
        stage: String,
        phase: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        http_status: Option<u16>,
        #[serde(skip_serializing_if = "Option::is_none")]
        reason: Option<String>,
    }

    impl RecallDiagnostic {
        fn valid(&self) -> bool {
            matches!(self.stage.as_str(), "discovery" | "select" | "read" | "summarize" |
                "image" | "reflection" | "audit" | "draft" | "diary" | "unknown")
                && self.reason.as_deref().is_none_or(|reason| {
                    self.phase == "unknown" && matches!(self.stage.as_str(), "image" | "reflection" | "audit")
                        && matches!(reason, "invalid_response" | "output_limit" | "unfinished_or_refused"
                            | "missing_fields" | "reference_count" | "reference_shape" | "reference_id"
                            | "reference_time" | "reference_description" | "reflection_shape"
                            | "reflection_text" | "audit_shape" | "audit_ungrounded")
                })
                && match self.phase.as_str() {
                    "http" => self.http_status.is_some_and(|code| (100..=599).contains(&code)),
                    "connect" | "send" | "receive" | "unknown" => self.http_status.is_none(),
                    _ => false,
                }
        }
    }

    #[derive(Deserialize, Serialize)]
    #[serde(deny_unknown_fields)]
    struct ReadingFailure {
        attempt: u8,
        step: String,
        error: String,
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "camelCase", deny_unknown_fields)]
    struct ReadingReport {
        date: String,
        retries: u8,
        retry_at: u64,
        failures: Vec<ReadingFailure>,
    }

    impl ReadingReport {
        fn valid(&self, job: &Job) -> bool {
            matches!(job.trigger.as_deref(), Some("manual" | "scheduled"))
                && valid_date(&self.date)
                && self.retries <= 4
                && (self.retry_at == 0
                    || (job.status == "interrupted" && self.retries < 4 && self.retry_at <= 253402300799))
                && self.failures.len() <= 7
                && self.failures.iter().all(|f| {
                    f.attempt <= job.attempted
                        && matches!(f.step.as_str(),
                            "discovery" | "select" | "detail" | "subtitle" | "frames"
                            | "summarize" | "validation" | "account" | "draft" | "storage")
                        && safe_error(&f.error) == f.error
                })
        }
    }

    #[derive(Deserialize, Serialize)]
    #[serde(deny_unknown_fields)]
    struct Selection {
        offered: u8,
        excluded: u8,
        seen: u8,
        feedback: u8,
        eligible: u8,
        picked: u8,
        page: u8,
    }

    impl Selection {
        fn valid(&self) -> bool {
            (1..=3).contains(&self.page) && self.offered <= 20 && self.picked <= self.eligible.min(3)
                && u16::from(self.offered) == [self.excluded, self.seen, self.feedback, self.eligible]
                    .into_iter().map(u16::from).sum::<u16>()
        }
    }

    #[test]
    fn chat_selection_is_bounded_and_exposes_counts_only() {
        let mut counts = Selection { offered:20, excluded:1, seen:12, feedback:3, eligible:4, picked:2, page:3 };
        assert!(counts.valid());
        counts.seen = 11;
        assert!(!counts.valid());
        counts.seen = 255;
        assert!(!counts.valid());
        let mut value = serde_json::to_value(counts).unwrap();
        value["question"] = serde_json::json!("private");
        assert!(serde_json::from_value::<Selection>(value).is_err());
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "camelCase")]
    struct Job {
        status: String,
        stage: String,
        attempted: u8,
        error: String,
        request_id: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        trigger: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        diagnostic: Option<RecallDiagnostic>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        reading: Option<ReadingReport>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        selection: Option<Selection>,
    }

    impl Job {
        fn validate(&mut self) -> bool {
            if let Some(trigger) = &self.trigger {
                if (self.status == "idle" && !trigger.is_empty())
                    || (self.status != "idle"
                        && !matches!(
                            trigger.as_str(),
                            "manual" | "scheduled" | "preview" | "diary"
                        ))
                    || (trigger == "preview" && !matches!(self.stage.as_str(), "draft" | "idle"))
                    || (trigger == "diary" && !matches!(self.stage.as_str(), "diary" | "idle"))
                {
                    return false;
                }
            }
            if self.selection.as_ref().is_some_and(|s| {
                !s.valid() || !matches!(self.trigger.as_deref(), Some("scheduled" | "manual"))
            }) || self.attempted > 3
                || !matches!(
                    self.stage.as_str(),
                    "idle" | "discovery" | "select" | "read" | "summarize" | "draft" | "diary"
                )
            {
                return false;
            }
            if self.status == "idle" {
                return self.stage == "idle"
                    && self.attempted == 0
                    && self.error.is_empty()
                    && self.request_id.is_empty();
            }
            if !valid_id(&self.request_id) {
                return false;
            }
            match self.status.as_str() {
                "running" | "done" | "no_match" => self.error.is_empty(),
                "error" | "interrupted" if !self.error.is_empty() => {
                    self.error = safe_error(&self.error).to_owned();
                    true
                }
                _ => false,
            }
        }
    }

    #[derive(Deserialize, Serialize)]
    struct Quota {
        date: String,
        used: u8,
    }

    impl Quota {
        fn valid(&self) -> bool {
            self.used <= 12 && valid_date(&self.date)
        }
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "camelCase")]
    struct Record {
        bvid: String,
        page: u16,
        cid: String,
        title: String,
        url: String,
        created_at: u64,
        status: String,
        summary: String,
        thought: String,
        evidence: Vec<Cue>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        frames: Vec<Frame>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        drafts: Vec<Draft>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        skipped_drafts: Vec<Draft>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        publications: Option<Publications>,
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "lowercase")]
    enum PublicationStatus { Chosen, Skipped, Sent, Unknown, Failed }

    #[derive(Deserialize, Serialize)]
    #[serde(deny_unknown_fields)]
    struct Publications {
        #[serde(skip_serializing_if = "Option::is_none")]
        comment: Option<PublicationStatus>,
        #[serde(skip_serializing_if = "Option::is_none")]
        danmaku: Option<PublicationStatus>,
    }

    #[derive(Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
    #[serde(rename_all = "lowercase")]
    enum DraftKind {
        Comment,
        Share,
        Mention,
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "camelCase")]
    struct Draft {
        kind: DraftKind,
        text: String,
        refs: Vec<usize>,
        owner_uid: String,
        owner_name: String,
    }

    impl Draft {
        fn valid(&self, source_count: usize, skipped: bool) -> bool {
            let owner_ok = if self.kind == DraftKind::Mention {
                valid_owner(&self.owner_uid, &self.owner_name)
            } else {
                self.owner_uid.is_empty() && self.owner_name.is_empty()
            };
            owner_ok
                && prose(&self.text, if skipped { 120 } else { 300 })
                && self.refs.len() <= 3
                && (skipped || !self.refs.is_empty())
                && self
                    .refs
                    .iter()
                    .enumerate()
                    .all(|(i, index)| *index < source_count && !self.refs[..i].contains(index))
        }
    }

    #[derive(Deserialize, Serialize)]
    struct Frame {
        at: f64,
        sha256: String,
        description: String,
    }

    impl Frame {
        fn valid(&self) -> bool {
            valid_frame_digest(self.at, &self.sha256) && prose(&self.description, 180)
        }
    }

    fn valid_frame_digest(at: f64, sha: &str) -> bool {
        (0.0..=604800.0).contains(&at) && sha.len() == 64
            && sha.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    }

    fn prose(value: &str, limit: usize) -> bool {
        !value.trim().is_empty()
            && value.chars().count() <= limit
            && !value
                .chars()
                .any(|ch| ch.is_control() && !matches!(ch, '\n' | '\r' | '\t'))
    }

    impl Record {
        fn valid_drafts(&self) -> bool {
            if self.drafts.len() + self.skipped_drafts.len() > 3 {
                return false;
            }
            let source_count = self.evidence.len() + self.frames.len();
            let mut kinds = Vec::new();
            for (skipped, drafts) in [(false, &self.drafts), (true, &self.skipped_drafts)] {
                for draft in drafts {
                    if kinds.contains(&draft.kind) || !draft.valid(source_count, skipped) {
                        return false;
                    }
                    kinds.push(draft.kind);
                }
            }
            true
        }

        fn valid(&self) -> bool {
            if !valid_bvid(&self.bvid)
                || self.page != 1
                || !qq_id(&self.cid)
                || !valid_text(&self.title, 240)
                || self.url != format!("https://www.bilibili.com/video/{}/?p=1", self.bvid)
                || !self.valid_drafts()
            {
                return false;
            }
            match self.status.as_str() {
                "summarized" => {
                    self.frames.is_empty()
                        && prose(&self.summary, 1200)
                        && (self.thought.is_empty() || prose(&self.thought, 400))
                        && (1..=5).contains(&self.evidence.len())
                        && self.evidence.iter().all(Cue::valid)
                }
                "no_evidence" => {
                    self.frames.is_empty()
                        && self.summary.is_empty()
                        && self.thought.is_empty()
                        && self.evidence.is_empty()
                }
                "visual_summary" => {
                    prose(&self.summary, 1200)
                        && (self.thought.is_empty() || prose(&self.thought, 400))
                        && self.evidence.is_empty()
                        && (1..=3).contains(&self.frames.len())
                        && self.frames.iter().all(Frame::valid)
                        && self.frames.windows(2).all(|pair| pair[0].at < pair[1].at)
                }
                _ => false,
            }
        }
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "camelCase")]
    struct Ready {
        uid: String,
        settings: Preferences,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        actions: Option<Actions>,
        job: Job,
        records: Vec<Record>,
        #[serde(default)]
        feedback: std::collections::BTreeMap<String, FeedbackChoice>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        schedule: Option<Schedule>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        quota: Option<Quota>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        next_at: Option<u64>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        schedule_error: Option<String>,
    }

    impl Ready {
        fn valid_schedule(&self) -> bool {
            match (
                &self.schedule,
                &self.quota,
                self.next_at,
                &self.schedule_error,
            ) {
                (Some(schedule), Some(quota), Some(next), Some(error)) => {
                    schedule.valid()
                        && quota.valid()
                        && next <= 253_402_300_799
                        && (schedule.enabled || next == 0
                            || (self.job.trigger.as_deref() == Some("manual")
                                && self.job.status == "interrupted"))
                        && matches!(error.as_str(), "" | "model_required")
                        && self.job.trigger.is_some()
                }
                // A gateway can be updated before its companion worker.
                (None, None, None, None) => true,
                _ => false,
            }
        }
    }

    const SHARED_QUESTION: &str = "今天在 B 站看到了什么，最想和我分享哪件事？";
    const MAX_DAILY_SOURCES: usize = 36;

    #[derive(Deserialize, Serialize)]
    struct Source {
        bvid: String,
        page: u8,
        title: String,
        url: String,
    }

    #[derive(Deserialize, Serialize)]
    struct Passage {
        text: String,
        refs: Vec<String>,
    }

    impl Passage {
        fn valid(&self, sources: &[Source], limit: usize) -> bool {
            prose(&self.text, limit)
                && (1..=8).contains(&self.refs.len())
                && self.refs.iter().enumerate().all(|(i, bv)| {
                    !self.refs[..i].contains(bv) && sources.iter().any(|s| &s.bvid == bv)
                })
        }
    }

    #[derive(Deserialize, Serialize)]
    #[serde(rename_all = "camelCase")]
    struct Day {
        date: String,
        count: usize,
        sources: Vec<Source>,
        summary: Option<Passage>,
        public_diary: Option<Passage>,
        reply: Option<Passage>,
        question: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        companion: Option<String>,
    }

    impl Day {
        fn valid(&self) -> bool {
            valid_date(&self.date)
                && match &self.companion {
                    Some(name) => self.question == SHARED_QUESTION && valid_text(name, 80),
                    None => question_reader(&self.question).is_some(),
                }
                && self.count <= MAX_DAILY_SOURCES
                && self.sources.len() == self.count
                && self.sources.iter().enumerate().all(|(i, s)| {
                    valid_bvid(&s.bvid)
                        && s.page == 1
                        && valid_text(&s.title, 240)
                        && s.url == format!("https://www.bilibili.com/video/{}/?p=1", s.bvid)
                        && self.sources[..i]
                            .iter()
                            .all(|previous| previous.bvid != s.bvid)
                })
                && [
                    (&self.summary, 800),
                    (&self.public_diary, 1200),
                    (&self.reply, 500),
                ]
                .into_iter()
                .all(|(entry, limit)| entry.as_ref().is_none_or(|p| p.valid(&self.sources, limit)))
        }
    }

    fn read_day(value: &Value) -> Result<Day, Fault> {
        if !["summary", "publicDiary", "reply"]
            .iter()
            .all(|field| value.get(field).is_some())
            || !value["sources"]
                .as_array()
                .is_some_and(|sources| sources.len() <= MAX_DAILY_SOURCES)
        {
            return Err(unavailable());
        }
        let day = Day::deserialize(value).map_err(|_| unavailable())?;
        if !day.valid() {
            return Err(unavailable());
        }
        Ok(day)
    }

    pub(super) fn public_reply(value: Value) -> Result<Value, Fault> {
        if value["status"] == "idle" {
            return Ok(json!({"status":"idle"}));
        }
        let scope = |key: &str| {
            value[key].as_str().filter(|s| {
                s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            }).ok_or_else(unavailable)
        };
        if value["status"] != "ready" {
            return Err(unavailable());
        }
        let mut reply = json!(read_day(&value)?);
        reply["scope"] = json!(scope("scope")?);
        // This binding is only for the internal relay, never the console diary.
        if value.get("readingScope").is_some() {
            if reply.get("companion").is_none() {
                return Err(unavailable());
            }
            reply["readingScope"] = json!(scope("readingScope")?);
        }
        reply["status"] = json!("ready");
        Ok(reply)
    }

    pub(super) fn reply(op: &Operation, value: Value) -> Result<Value, Fault> {
        match value["status"].as_str() {
            Some("idle") if !matches!(op, Operation::Persona { .. } | Operation::Diaryclock { .. }) => {
                Ok(json!({"status":"idle"}))
            }
            Some("error") => {
                let error = value["error"].as_str().ok_or_else(unavailable)?;
                Ok(json!({"status":"error", "error":safe_error(error)}))
            }
            Some("persona") => {
                let Operation::Persona { profile } = op else {
                    return Err(unavailable());
                };
                let returned =
                    Profile::deserialize(&value["profile"]).map_err(|_| unavailable())?;
                if !returned.valid()
                    || profile.as_ref().is_some_and(|requested| {
                        let mut expected = requested.clone();
                        expected.trim();
                        returned != expected
                    })
                {
                    return Err(unavailable());
                }
                Ok(json!({"status":"persona", "profile":returned}))
            }
            Some("diaryclock") => {
                let Operation::Diaryclock { time } = op else {
                    return Err(unavailable());
                };
                let returned = value["time"].as_str().filter(|time| super::super::settings::clock(time))
                    .ok_or_else(unavailable)?;
                if time.as_deref().is_some_and(|requested| requested != returned) {
                    return Err(unavailable());
                }
                Ok(json!({"status":"diaryclock", "time":returned}))
            }
            Some("diary") => {
                let Operation::Diary { uid, date } = op else {
                    return Err(unavailable());
                };
                if value["uid"].as_str() != Some(uid) || value.get("privateDiary").is_none() {
                    return Err(unavailable());
                }
                let day = read_day(&value)?;
                let enabled = value["privateEnabled"].as_bool().ok_or_else(unavailable)?;
                let pending = value["pending"].as_bool().ok_or_else(unavailable)?;
                let diary_status = DiaryStatus::from_reply(&value)?;
                let private: Option<Passage> =
                    serde_json::from_value(value["privateDiary"].clone())
                        .map_err(|_| unavailable())?;
                if date
                    .as_ref()
                    .is_some_and(|requested| requested != &day.date)
                    || private
                        .as_ref()
                        .is_some_and(|p| !enabled || !p.valid(&day.sources, 1200))
                {
                    return Err(unavailable());
                }
                if diary_status.is_some_and(|status| status != DiaryStatus::Ready)
                    && (day.summary.is_some()
                        || day.public_diary.is_some()
                        || day.reply.is_some()
                        || private.is_some())
                {
                    return Err(unavailable());
                }
                let mut reply = json!(day);
                reply["status"] = json!("diary");
                reply["uid"] = json!(uid);
                reply["privateEnabled"] = json!(enabled);
                reply["privateDiary"] = json!(private);
                reply["pending"] = json!(pending);
                if let Some(status) = diary_status {
                    reply["diaryStatus"] = json!(status);
                }
                Ok(reply)
            }
            Some("ready") if !matches!(op, Operation::Diary { .. } | Operation::Persona { .. } | Operation::Diaryclock { .. }) => {
                if !value["records"]
                    .as_array()
                    .is_some_and(|list| list.len() <= 20)
                {
                    return Err(unavailable());
                }
                let mut ready: Ready = serde_json::from_value(value).map_err(|_| unavailable())?;
                if !qq_id(&ready.uid)
                    || ready.job.reading.as_ref().is_some_and(|r| {
                        !matches!(op, Operation::State {}) || !r.valid(&ready.job)
                    })
                    || ready.job.diagnostic.as_ref().is_some_and(|d| !matches!(op, Operation::State {})
                        || ready.job.status != "error" || ready.job.trigger.as_deref() != Some("manual") || !d.valid()
                        || (d.reason.is_some() && ready.job.error != "model_response"))
                    || op.uid().is_some_and(|uid| uid != ready.uid)
                    || !ready.settings.valid()
                    || ready.actions.as_ref().is_some_and(|actions| {
                        !valid_owner(&actions.owner_uid, &actions.owner_name)
                    })
                    || !ready.job.validate()
                    || !ready.valid_schedule()
                    || !ready.records.iter().all(Record::valid)
                    || ready.feedback.len() > 20
                    || !ready.feedback.iter().all(|(bvid, value)| {
                        !matches!(value, FeedbackChoice::None)
                            && ready.records.iter().any(|record| record.bvid == *bvid)
                    })
                {
                    return Err(unavailable());
                }
                if !ready.settings.thoughts {
                    for record in &mut ready.records {
                        record.thought.clear();
                    }
                }
                let mut projected = json!(ready);
                projected["status"] = json!("ready");
                Ok(projected)
            }
            _ => Err(unavailable()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const ID: &str = "0123456789abcdef0123456789abcdef";

    #[test]
    fn reading_accepts_only_plain_or_video_requests() {
        let run = json!({"op":"run","uid":"12","requestId":ID});
        assert!(operation(run.clone()));
        let mut video = run.clone();
        video["bvid"] = json!("BV1234567890");
        assert!(operation(video));
        for op in ["verify_recall", "inspect_recall_failure"] {
            assert!(!operation(json!({"op":op,"uid":"12","requestId":ID})));
        }
        let mut legacy = run;
        legacy["recallQuestion"] = json!(true);
        assert!(!operation(legacy));
    }

    fn operation(body: Value) -> bool {
        serde_json::from_value::<Operation>(body).is_ok_and(|op| op.valid())
    }

    #[test]
    fn diary_clock_accepts_a_local_time_without_account_data() {
        assert!(operation(json!({"op":"diaryclock"})));
        for time in ["00:00", "22:45", "23:59"] {
            let request = json!({"op":"diaryclock","time":time});
            assert!(operation(request.clone()));
            let op = serde_json::from_value::<Operation>(request).unwrap();
            assert_eq!(
                projection::reply(&op, json!({"status":"diaryclock","time":time})).unwrap()["time"],
                time
            );
        }
        for time in [json!("24:00"), json!("8:30"), json!("13:60"), Value::Null] {
            assert!(!operation(json!({"op":"diaryclock","time":time})));
        }
        assert!(!operation(json!({"op":"diaryclock","uid":"12"})));
    }

    #[test]
    fn persona_requests_and_results_are_independent_and_strictly_projected() {
        let read = json!({"op":"persona"});
        let read_op = serde_json::from_value::<Operation>(read.clone()).unwrap();
        assert!(operation(read));
        assert_eq!(read_op.uid(), None);
        let profile = json!({"name":"蓝色大肥鱼","description":"爱莉的朋友。",
            "style":"先说细节。\n再说感受。","boundaries":"有材料再写。"});
        let mut requested = profile.clone();
        requested["name"] = json!(" 蓝色大肥鱼 ");
        let save = json!({"op":"persona","profile":requested});
        let save_op = serde_json::from_value::<Operation>(save.clone()).unwrap();
        assert!(operation(save));
        assert_eq!(save_op.uid(), None);
        let mut response = json!({"status":"persona","profile":profile,"privateDiary":"hidden"});
        let expected = json!({"status":"persona","profile":profile});
        assert_eq!(
            projection::reply(&save_op, response.clone()).ok(),
            Some(expected.clone())
        );
        assert_eq!(
            projection::reply(&read_op, response.clone()).ok(),
            Some(expected)
        );
        let state = serde_json::from_value::<Operation>(json!({"op":"state"})).unwrap();
        assert!(projection::reply(&state, response.clone()).is_err());
        response["profile"]["name"] = json!("回执不匹配");
        assert!(projection::reply(&save_op, response).is_err());
        for bad in [
            json!({"op":"persona","uid":"1"}),
            json!({"op":"persona","profile":null}),
            json!({"op":"persona","profile":{}}),
        ] {
            assert!(!operation(bad));
        }
        for (field, bad) in [
            ("name", "有\n换行".to_owned()),
            ("style", "有\0控制符".to_owned()),
            ("style", "长".repeat(1201)),
            ("boundaries", "  ".to_owned()),
        ] {
            let mut invalid = profile.clone();
            invalid[field] = json!(bad);
            assert!(!operation(json!({"op":"persona","profile":invalid})));
        }
    }

    #[test]
    fn diary_operations_bind_the_date_account_and_saved_model() {
        for name in ["diary", "diaryrun"] {
            let mut op = json!({"op":name,"uid":"123"});
            if name == "diaryrun" {
                op["requestId"] = json!(ID);
            }
            assert!(operation(op.clone()));
            op["date"] = json!("2024-02-29");
            assert!(operation(op.clone()));
            for field in ["model", "prompt", "reply", "privateEnabled", "targetId"] {
                let mut injected = op.clone();
                injected[field] = json!("injected");
                assert!(!operation(injected));
            }
            for date in [
                Value::Null,
                json!("2026-02-29"),
                json!("0000-09-10"),
                json!(20261201),
            ] {
                op["date"] = date;
                assert!(!operation(op.clone()));
            }
        }
        assert!(!operation(json!({"op":"today"})));
    }

    #[test]
    fn diary_projections_enforce_source_references_and_private_boundary() {
        let bv = "BV1234567890";
        let op = Operation::Diary {
            uid: "123".into(),
            date: Some("2026-12-01".into()),
        };
        let passage = json!({"text":"公开感想","refs":[bv],"raw":"hidden"});
        let mut sample = json!({"status":"diary","uid":"123","date":"2026-12-01","count":1,
            "sources":[{"bvid":bv,"page":1,"title":"片名","url":format!("https://www.bilibili.com/video/{bv}/?p=1"),"cookie":"hidden"}],
            "question":"大肥鱼，今天在 B 站看到了什么？挑一件你最想和我聊的事吧。",
            "summary":passage,"publicDiary":passage,"reply":null,"privateEnabled":true,"pending":false,
            "privateDiary":{"text":"仅自己可见","refs":[bv]}});
        let admin = projection::reply(&op, sample.clone()).unwrap();
        assert_eq!(admin["privateDiary"]["text"], "仅自己可见");
        let mut renamed = sample.clone();
        renamed["question"] = json!("鲸鲸，今天在 B 站看到了什么？挑一件你最想和我聊的事吧。");
        assert_eq!(projection::reply(&op, renamed.clone()).unwrap()["question"], renamed["question"]);
        for invalid in ["", " ", "aa\nbb", &"鲸".repeat(41)] {
            renamed["question"] = json!(format!("{invalid}，今天在 B 站看到了什么？挑一件你最想和我聊的事吧。"));
            assert!(projection::reply(&op, renamed.clone()).is_err());
        }
        let mut daytime = sample.clone();
        daytime["diaryStatus"] = json!("collecting");
        assert!(projection::reply(&op, daytime.clone()).is_err());
        for field in ["summary", "publicDiary", "privateDiary"] {
            daytime[field] = Value::Null;
        }
        let projected = projection::reply(&op, daytime).unwrap();
        assert_eq!(projected["diaryStatus"], "collecting");
        assert_eq!(projected["sources"][0]["bvid"], bv);
        sample["recalled"] = json!([{"postId": "19", "question": "hidden"}]);
        let linked = projection::reply(&op, sample.clone()).unwrap();
        assert!(linked.get("recalled").is_none());
        assert!(!linked.to_string().contains("hidden"));
        assert!(!admin.to_string().contains("hidden"));
        for (field, bad) in [
            ("uid", json!("12")),
            ("date", json!("2026-12-02")),
            ("count", json!(0)),
            ("privateEnabled", json!(false)),
            ("question", json!("替换问题")),
            ("summary", json!({"text":"x","refs":["BV1234567891"]})),
            ("publicDiary", json!({"text":"x","refs":[bv,bv]})),
        ] {
            let mut invalid = sample.clone();
            invalid[field] = bad;
            assert!(projection::reply(&op, invalid).is_err(), "{field}");
        }
        sample["status"] = json!("ready");
        sample["scope"] = json!("a".repeat(64));
        let public = projection::public_reply(sample.clone()).unwrap();
        assert_eq!(public["summary"], admin["summary"]);
        for private in ["privateDiary", "privateEnabled", "pending", "uid", "recalled"] {
            assert!(public.get(private).is_none());
        }
        assert!(!public.to_string().contains("仅自己可见"));
        assert!(!public.to_string().contains("hidden"));
        let mut bound = sample.clone();
        bound["readingScope"] = json!("c".repeat(64));
        assert!(projection::public_reply(bound.clone()).is_err());
        bound["companion"] = json!("小禾");
        bound["question"] = json!("今天在 B 站看到了什么，最想和我分享哪件事？");
        assert_eq!(projection::public_reply(bound.clone()).unwrap()["readingScope"], bound["readingScope"]);
        bound["readingScope"] = json!("bad");
        assert!(projection::public_reply(bound).is_err());
        let mut full = sample.clone();
        for entries in [36, 37] {
            full["sources"] = json!((0..entries).map(|i| {
                let id = format!("BV{i:010}");
                json!({"bvid":id,"page":1,"title":"fixture","url": format!("https://www.bilibili.com/video/{id}/?p=1")})
            }).collect::<Vec<_>>());
            full["count"] = json!(entries);
            full["summary"] = Value::Null;
            full["publicDiary"] = Value::Null;
            assert_eq!(
                projection::public_reply(full.clone()).is_ok(),
                entries == 36
            );
        }
        sample["scope"] = json!("X".repeat(64));
        assert!(projection::public_reply(sample).is_err());
        assert!(
            projection::public_reply(json!({"status":"error","error":"bili_storage"})).is_err()
        );
    }

    #[test]
    fn accepts_local_drafts_and_settings_without_authorizing_platform_writes() {
        let mut settings = json!({"op":"actions","uid":"123","actions":{
            "comment":true,"share":true,"mention":true,"ownerUid":"","ownerName":""}});
        assert!(operation(settings.clone()));
        for (uid, name, valid) in [
            ("123", "自己", true),
            ("", "代号", false),
            ("123", "", false),
            ("012", "代号", false),
            ("123", "断\n行", false),
            ("123", &"字".repeat(41), false),
        ] {
            settings["actions"]["ownerUid"] = json!(uid);
            settings["actions"]["ownerName"] = json!(name);
            assert_eq!(operation(settings.clone()), valid);
        }
        let draft = json!({"op":"draft","uid":"123","bvid":"BV1234567890","requestId":ID});
        assert!(operation(draft.clone()));
        for field in [
            "model", "apiKey", "prompt", "text", "url", "publish", "thought", "ownerUid",
        ] {
            let mut extra = draft.clone();
            extra[field] = json!("client supplied");
            assert!(!operation(extra));
        }
        for op in ["publish", "send", "comment", "share", "mention"] {
            let mut write = draft.clone();
            write["op"] = json!(op);
            assert!(!operation(write));
        }
        for (field, value) in [("uid", "0"), ("bvid", "BV1"), ("requestId", "BAD")] {
            let mut wrong = draft.clone();
            wrong[field] = json!(value);
            assert!(!operation(wrong));
        }
    }

    #[test]
    fn projects_only_source_bound_draft_previews_for_the_requested_account() {
        let bvid = "BV1234567890";
        let op = Operation::Draft {
            uid: "123".into(),
            bvid: bvid.into(),
            request_id: ID.into(),
        };
        let draft = json!({"kind":"comment","text":"关于来源的评论","refs":[0],"ownerUid":"","ownerName":"",
                           "messages":["private-model-input"],"privateThought":"private-thought"});
        let skip =
            json!({"kind":"mention","text":"未选择目标","refs":[],"ownerUid":"","ownerName":""});
        let record = json!({"bvid":bvid,"page":1,"cid":"456","title":"片段","createdAt":1,"status":"visual_summary",
                    "url":format!("https://www.bilibili.com/video/{bvid}/?p=1"),"summary":"图像说明","thought":"private-stored-before-disable",
                    "evidence":[],"frames":[{"at":0.5,"sha256":"a".repeat(64),"description":"可见的画面"}],
                    "drafts":[draft],"skippedDrafts":[skip]});
        let state = json!({"status":"ready","uid":"123","settings":{"interests":[],"exclude":[],"thoughts":false},
                     "actions":{"comment":true,"share":false,"mention":true,"ownerUid":"123","ownerName":"自己"},
                     "job":{"status":"running","stage":"draft","trigger":"preview","attempted":1,"error":"","requestId":ID},
                     "records":[record]});
        let projected = projection::reply(&op, state.clone()).unwrap();
        assert!(!projected.to_string().contains("private-"));
        assert_eq!(projected["records"][0]["skippedDrafts"][0], skip);
        assert_eq!(projected["records"][0]["drafts"][0]["refs"], json!([0]));
        let mut old = state.clone();
        old.as_object_mut().unwrap().remove("actions");
        for field in ["drafts", "skippedDrafts"] {
            old["records"][0].as_object_mut().unwrap().remove(field);
        }
        assert!(projection::reply(&Operation::State {}, old).is_ok());
        let mut wrong_account = state.clone();
        wrong_account["uid"] = json!("321");
        assert!(projection::reply(&op, wrong_account).is_err());
        for (array, field, value) in [
            ("drafts", "ownerUid", json!("123")),
            ("drafts", "refs", json!([])),
            ("drafts", "refs", json!([0, 0])),
            ("drafts", "refs", json!([1])),
            ("drafts", "refs", json!([0.5])),
            ("drafts", "kind", json!("publish")),
            ("drafts", "text", json!("字".repeat(301))),
            ("skippedDrafts", "kind", json!("comment")),
            ("skippedDrafts", "text", json!("字".repeat(121))),
            ("skippedDrafts", "ownerName", json!("孤立昵称")),
        ] {
            let mut wrong = state.clone();
            wrong["records"][0][array][0][field] = value;
            assert!(projection::reply(&op, wrong).is_err(), "{array}/{field}");
        }
        for code in ["bili_draft_disabled", "bili_draft_record"] {
            let err = json!({"status":"error","error":code});
            assert_eq!(projection::reply(&op, err.clone()).unwrap(), err);
        }
    }

    #[test]
    fn client_cannot_supply_model_or_prompt_and_commands_bind_to_an_account() {
        let run = json!({"op":"run","uid":"12","requestId":ID});
        assert!(operation(run.clone()));
        let mut target = run.clone();
        target["bvid"] = json!("BV1234567890");
        assert!(operation(target.clone()));
        for bad in [
            Value::Null,
            json!("bv1234567890"),
            json!(1),
            json!("BV1234567890?p=2"),
        ] {
            target["bvid"] = bad;
            assert!(!operation(target.clone()));
        }
        for field in ["model", "baseUrl", "apiKey", "prompt", "messages"] {
            let mut invalid = run.clone();
            invalid[field] = json!("client");
            assert!(!operation(invalid));
        }
        for wrong in [json!("012"), json!(""), json!(12)] {
            let mut invalid = run.clone();
            invalid["uid"] = wrong;
            assert!(!operation(invalid));
        }
        let mut prefs = json!({"op":"settings","uid":"12","settings":{"interests":["星空"],"exclude":[],"thoughts":true}});
        assert!(operation(prefs.clone()));
        for wrong in [
            json!("stars"),
            json!(["\n"]),
            json!(["x".repeat(81)]),
            json!(vec!["x"; 13]),
        ] {
            prefs["settings"]["interests"] = wrong;
            assert!(!operation(prefs.clone()));
        }
        assert!(!operation(json!({"op":"run","uid":"12","requestId":"bad"})));
    }

    #[test]
    fn current_saved_custom_model_can_run_without_qq_verification_or_key() {
        let mut cfg = super::super::settings::defaults();
        assert!(saved_model(&cfg).is_none());
        cfg.model.provider = "custom".into();
        cfg.model.model = "deepseek-r1:32b".into();
        cfg.model.base_url = "http://10.0.78.2:11434/v1".into();
        cfg.verified = false;
        assert_eq!(
            saved_model(&cfg).unwrap(),
            json!({"model":"deepseek-r1:32b","baseUrl":cfg.model.base_url,"apiKey":""})
        );
        cfg.model.provider = "deepseek".into();
        assert!(saved_model(&cfg).is_none());
        cfg.api_key = "private".into();
        assert_eq!(saved_model(&cfg).unwrap()["apiKey"], "private");
        cfg.api_key = "bad\nheader".into();
        assert!(saved_model(&cfg).is_none());
    }

    #[test]
    fn the_scheduler_and_manual_runs_take_the_shared_persona_only_from_settings() {
        let mut cfg = super::super::settings::defaults();
        assert!(!cfg.persona.shared());
        cfg.model.model = "fixture".into();
        cfg.api_key = "fixture-key".into();
        cfg.contacts.friends = "202202".into();
        cfg.rules.instructions = "QQ_ONLY".into();
        cfg.persona.name = " 小葵 ".into();
        cfg.persona.summary = "QQ_ONLY".into();
        let mut diary = json!({"op":"diaryrun","uid":"12","requestId":ID});
        apply_reading_config(&mut diary, &cfg);
        assert_eq!(diary["questioner"], "小葵");
        assert!(!diary.to_string().contains("QQ_ONLY"));
        assert!(diary.get("companion").is_none());
        assert!(!operation(json!({"op":"diaryrun","uid":"12","requestId":ID,"questioner":"名字"})));
        cfg.persona.mode = super::super::settings::PersonaMode::Shared;
        cfg.persona.name = "小禾".into();
        cfg.persona.summary = "树".repeat(8000);
        assert!(cfg.persona.valid());
        let saved = serde_json::to_vec(&cfg).unwrap();
        let reopened: super::super::Settings = serde_json::from_slice(&saved).unwrap();
        let mut run = json!({"op":"run","uid":"12","requestId":ID});
        apply_reading_config(&mut run, &reopened);
        assert_eq!(run["companion"], reopened.worker_config()["persona"]);
        assert!(!run.to_string().contains("QQ_ONLY"));
        assert!(!run.to_string().contains("202202"));
        let injected = json!({"op":"run","uid":"12","requestId":ID,"companion":run["companion"]});
        assert!(!operation(injected));
        schedule_tick(
            |request| {
                if request["op"] == "due" {
                    return Ok(json!({"status":"due","uid":"12","requestId":ID}));
                }
                assert_eq!(request["companion"], run["companion"]);
                assert!(request.get("questioner").is_none());
                Ok(json!({"status":"started"}))
            },
            || Ok(reopened),
        ).unwrap();
        assert!(serde_json::from_value::<super::super::Persona>(json!({
            "mode":"other","name":"x","summary":"","voice":"","boundaries":""
        })).is_err());
    }

    #[test]
    fn the_console_cannot_request_private_recall_or_supply_owner_topics() {
        assert!(!operation(json!({"op":"recall","scope":"a".repeat(64)})));
        let run = json!({"op":"run","uid":"12","requestId":ID});
        assert!(operation(run.clone()));
        for (field, value) in [("readingScope", json!("a".repeat(64))), ("ownerTopics", json!(["天文"]))] {
            let mut injected = run.clone();
            injected[field] = value;
            assert!(!operation(injected));
        }
    }

    #[test]
    fn only_the_background_clock_can_request_a_due_slot_or_supply_a_model() {
        for op in ["due", "tick"] {
            assert!(!operation(json!({"op":op})));
        }
        let mut sent = vec![];
        let due = json!({"status":"due","uid":"12","requestId":ID});
        let mut cfg = super::super::settings::defaults();
        cfg.model.model = "fixture".into();
        cfg.api_key = "example".into();
        cfg.persona.name = "小葵".into();
        let model = saved_model(&cfg).unwrap();
        schedule_tick(
            |request| {
                sent.push(request);
                Ok(if sent.len() == 1 {
                    due.clone()
                } else {
                    json!({"status":"started"})
                })
            },
            || Ok(cfg),
        )
        .unwrap();
        assert_eq!(
            sent,
            [
                json!({"op":"due"}),
                json!({"op":"tick","uid":"12","requestId":ID,"model":model,"questioner":"小葵"})
            ]
        );
        for (reply, valid) in [
            (json!({"status":"idle"}), true),
            (json!({"status":"due","uid":"0","requestId":ID}), false),
            (json!({"status":"due","uid":"12","requestId":"bad"}), false),
            (json!({"status":"idle","uid":"12"}), false),
        ] {
            assert_eq!(
                schedule_tick(|_| Ok(reply.clone()), || panic!("unexpected model read")).is_ok(),
                valid
            );
        }
        let mut count = 0;
        schedule_tick(
            |request| {
                count += 1;
                if count == 1 {
                    return Ok(due.clone());
                }
                assert_eq!(request.get("model"), Some(&Value::Null));
                Ok(json!({"status":"model_required"}))
            },
            || Ok(super::super::settings::defaults()),
        )
        .unwrap();
        assert_eq!(count, 2);
    }

    #[test]
    fn schedule_allows_overnight_and_adjacent_windows_and_bounds_each_wake() {
        let window =
            |start: &str, end: &str, wakes: u8| json!({"start":start,"end":end,"wakes":wakes});
        let schedules = |enabled, windows: Vec<Value>, limit| {
            operation(json!({"op":"schedule","uid":"12","schedule":{
                "enabled":enabled,"windows":windows,"dailyLimit":limit}}))
        };
        assert!(schedules(
            true,
            vec![window("23:58", "00:02", 4), window("00:02", "02:00", 3)],
            12
        ));
        assert!(schedules(true, vec![window("00:00", "24:00", 12)], 1));
        assert!(schedules(false, vec![], 3));
        assert!(!schedules(true, vec![], 3));
        for invalid in [
            window("24:00", "00:01", 1),
            window("00:00", "24:01", 1),
            window("12:00", "12:00", 1),
            window("14:00", "14:03", 4),
            window("00:00", "24:00", 0),
        ] {
            assert!(!schedules(true, vec![invalid], 3));
        }
        assert!(!schedules(
            true,
            vec![window("23:00", "01:00", 1), window("00:59", "02:00", 1)],
            3
        ));
        assert!(!schedules(true, vec![window("00:00", "01:00", 1)], 13));
        assert!(!schedules(false, vec![], 0));
        for value in ["more", "less", "none"] {
            assert!(operation(
                json!({"op":"feedback","uid":"12","bvid":"BV1234567890","value":value})
            ));
        }
        assert!(!operation(
            json!({"op":"feedback","uid":"12","bvid":"BV1234567890","value":"custom"})
        ));
        assert!(!operation(
            json!({"op":"feedback","uid":"12","bvid":"BV1234567890","value":"less","prompt":"x"})
        ));
    }

    #[test]
    fn projection_omits_worker_secrets_and_requires_bv_part_cid_and_evidence() {
        let op = Operation::Run {
            uid: "12".into(),
            request_id: ID.into(),
            bvid: None,
        };
        let row = json!({"bvid":"BV1234567890","cid":"1","page":1,"title":"星空","createdAt":123,
                         "url":"https://www.bilibili.com/video/BV1234567890/?p=1","status":"summarized",
                         "summary":"观星","thought":"还想再看","evidence":[{"at":1,"end":2,"text":"流星雨","hidden":"private"}]});
        let mut state = json!({"status":"ready","uid":"12","settings":{"interests":[],"exclude":[],"thoughts":true},
                         "job":{"status":"done","stage":"idle","attempted":1,"error":"","requestId":ID,"apiKey":"private"},
                         "records":[row],"model":{"apiKey":"private"}});
        let projected = projection::reply(&op, state.clone()).unwrap();
        assert!(!projected.to_string().contains("private"));
        assert_eq!(projected["records"][0]["evidence"][0]["text"], "流星雨");
        let mut visual = state.clone();
        let video = &mut visual["records"][0];
        video["status"] = json!("visual_summary");
        video["evidence"] = json!([]);
        let frame = json!({"at":0.125,"sha256":"a".repeat(64),"description":"山顶观测站","image":"private-pixels"});
        video["frames"] = json!([frame]);
        let result = projection::reply(&op, visual.clone()).unwrap();
        assert_eq!(result["records"][0]["frames"][0]["at"], 0.125);
        assert!(!result.to_string().contains("private"));
        for (key, value) in [
            ("sha256", json!("F".repeat(64))),
            ("at", json!(-1.0)),
            ("at", json!(604801)),
            ("description", json!("x".repeat(181))),
        ] {
            let mut wrong = visual.clone();
            wrong["records"][0]["frames"][0][key] = value;
            assert!(projection::reply(&op, wrong).is_err());
        }
        for frames in [
            json!([]),
            json!([frame.clone(), frame.clone()]),
            json!([frame.clone(), frame.clone(), frame.clone(), frame.clone()]),
        ] {
            let mut wrong = visual.clone();
            wrong["records"][0]["frames"] = frames;
            assert!(projection::reply(&op, wrong).is_err());
        }
        visual["records"][0]["evidence"] = state["records"][0]["evidence"].clone();
        assert!(projection::reply(&op, visual).is_err());
        state["feedback"] = json!({"BV1234567890":"more"});
        state["schedule"] = json!({"enabled":false,"windows":[],"dailyLimit":3});
        state["quota"] = json!({"date":"2024-02-29","used":3});
        state["nextAt"] = json!(0);
        state["scheduleError"] = json!("");
        state["job"]["trigger"] = json!("manual");
        let mut reading = state.clone();
        let receipt = json!({"date":"2024-02-29","retries":1,"retryAt":0,
            "failures":[{"attempt":1,"step":"subtitle","error":"bili_material_unavailable"}]});
        reading["job"]["reading"] = receipt.clone();
        assert_eq!(projection::reply(&Operation::State {}, reading.clone()).unwrap()["job"]["reading"], receipt);
        assert!(projection::reply(&op, reading.clone()).is_err());
        let mut pending = reading.clone();
        pending["job"]["status"] = json!("interrupted");
        pending["job"]["error"] = json!("bili_network");
        pending["job"]["reading"]["retryAt"] = json!(1234);
        pending["nextAt"] = json!(1234);
        assert!(projection::reply(&Operation::State {}, pending.clone()).is_ok());
        pending["job"]["trigger"] = json!("scheduled");
        assert!(projection::reply(&Operation::State {}, pending).is_err());
        for (key, value) in [("retries", json!(5)), ("retryAt", json!(1)), ("url", json!("private"))] {
            let mut bad = reading.clone();
            bad["job"]["reading"][key] = value;
            assert!(projection::reply(&Operation::State {}, bad).is_err());
        }
        for (key, value) in [("attempt", json!(2)), ("step", json!("url")), ("error", json!("private"))] {
            let mut bad = reading.clone();
            bad["job"]["reading"]["failures"][0][key] = value;
            assert!(projection::reply(&Operation::State {}, bad).is_err());
        }
        let mut failure = state.clone();
        let diagnostic = json!({"stage":"image","phase":"http","httpStatus":503});
        failure["job"]["status"] = json!("error");
        failure["job"]["error"] = json!("model_unavailable");
        failure["job"]["diagnostic"] = diagnostic.clone();
        assert_eq!(projection::reply(&Operation::State {}, failure.clone()).unwrap()["job"]["diagnostic"], diagnostic);
        assert!(projection::reply(&op, failure.clone()).is_err());
        failure["job"]["diagnostic"]["phase"] = json!("send");
        assert!(projection::reply(&Operation::State {}, failure.clone()).is_err());
        failure["job"]["diagnostic"] = json!({"stage":"image","phase":"connect","prompt":"private"});
        assert!(projection::reply(&Operation::State {}, failure).is_err());
        assert_eq!(
            projection::reply(&op, state.clone()).unwrap()["feedback"],
            state["feedback"]
        );
        for (field, value) in [
            ("feedback", json!({"BV1234567890":"none"})),
            ("feedback", json!({"BV9999999999":"less"})),
            ("nextAt", json!(1)),
            ("quota", json!({"date":"2023-02-29","used":1})),
            ("quota", json!({"date":"2024-12-01","used":13})),
            ("scheduleError", json!("secret")),
        ] {
            let mut invalid = state.clone();
            invalid[field] = value;
            assert!(projection::reply(&op, invalid).is_err());
        }
        for (field, wrong) in [
            ("page", json!(2)),
            ("cid", json!("0")),
            ("url", json!("https://elsewhere.invalid/")),
            ("evidence", json!([])),
            ("evidence", json!([{"at":2,"end":1,"text":"bad"}])),
        ] {
            let mut invalid = state.clone();
            invalid["records"][0][field] = wrong;
            assert!(projection::reply(&op, invalid).is_err());
        }
        state["records"][0]["status"] = json!("no_evidence");
        assert!(projection::reply(&op, state.clone()).is_err());
        state["records"][0]["summary"] = json!("");
        state["records"][0]["thought"] = json!("");
        state["records"][0]["evidence"] = json!([]);
        assert!(projection::reply(&op, state.clone()).is_ok());
        state["uid"] = json!("13");
        assert!(projection::reply(&op, state).is_err());
        assert_eq!(
            projection::reply(&op, json!({"status":"error","error":"raw provider body"})).unwrap()
                ["error"],
            "bili_fish_failed"
        );
    }
}
