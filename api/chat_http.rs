//! Authenticated native Chat API. Settings live on the verified data volume and
//! all live QQ operations go through the Chat session worker.
use super::{Response, auth_response, json_response, reason};
use crate::auth::{AuthRequest, AuthenticationService, Capability};
use crate::provider::RuntimeSource;
use serde::{Deserialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::sync::{Mutex, MutexGuard, TryLockError};

#[path = "chat_bili_http.rs"]
mod bilibili;
#[path = "chat_bili_fish_http.rs"]
mod bili_fish;
#[cfg(any(target_os = "linux", test))]
#[path = "chat_reading_memory.rs"]
mod reading_memory;
#[path = "chat_fish_relay.rs"]
mod fish_relay;
pub(super) use fish_relay::start as start_fish_relay;
pub(super) use bili_fish::start_schedule as start_bili_schedule;
#[path = "chat_model_catalog.rs"]
mod catalog;
#[path = "chat_media_http.rs"]
mod media;
#[path = "chat_runtime.rs"]
mod runtime;
#[path = "chat_reply_restore.rs"]
mod reply_restore;
pub(super) use reply_restore::start as start_reply_restore;
#[path = "chat_settings.rs"]
mod settings;
#[path = "chat_social_http.rs"]
mod social;
#[path = "chat_fish_http.rs"]
mod fish;
use runtime::{Fault, Managed, Runtime, Session};
use settings::{Contacts, Model, Persona, ReplyPreference, Rules, Settings, Store, qq_id, text};

pub(super) const PREFIX: &str = "/api/v1/chat";
pub(super) const SEND_MEDIA_PATH: &str = "/api/v1/chat/actions/send-media";
pub(super) const LIBRARY_UPLOAD_PATH: &str = "/api/v1/chat/actions/library-add";
struct Transactions {
    mutation: Mutex<()>,
    grants: Mutex<()>,
}
impl Transactions {
    const fn new() -> Self {
        Self {
            mutation: Mutex::new(()),
            grants: Mutex::new(()),
        }
    }
    fn poll(&self) -> Result<Option<MutexGuard<'_, ()>>, Fault> {
        match self.grants.try_lock() {
            Ok(guard) => Ok(Some(guard)),
            Err(TryLockError::WouldBlock) => Ok(None),
            Err(TryLockError::Poisoned(_)) => Err(Fault::service()),
        }
    }
    fn change(&self) -> Result<(MutexGuard<'_, ()>, MutexGuard<'_, ()>), Fault> {
        let mutation = self.mutation.try_lock().map_err(|error| match error {
            TryLockError::WouldBlock => {
                fail(409, "chat_busy", "Chat 正在处理另一项操作，请稍后再试。")
            }
            TryLockError::Poisoned(_) => Fault::service(),
        })?;
        // An idle poll may be restoring grants to a restarted worker. Finish that
        // exchange before changing grants. A second mutation never queues a send.
        let grants = self.grants.lock().map_err(|_| Fault::service())?;
        Ok((mutation, grants))
    }
}
static TRANSACTION: Transactions = Transactions::new();

pub(super) fn handles(path: &str) -> bool {
    path == PREFIX || path.starts_with("/api/v1/chat/")
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct ModelPatch {
    model: Model,
    api_key: Option<String>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct CatalogRequest {
    provider: String,
    base_url: String,
    api_key: Option<String>,
}

fn model_key(model: &Model, submitted: Option<String>, cfg: &Settings) -> Result<String, Fault> {
    if !model.valid()
        || submitted
            .as_ref()
            .is_some_and(|key| !text(key, 2048) || key.chars().any(char::is_control))
    {
        return Err(Fault::bad());
    }
    Ok(submitted.unwrap_or_else(|| {
        if model.provider == cfg.model.provider
            && model.base_url.trim_end_matches('/') == cfg.model.base_url.trim_end_matches('/')
        {
            cfg.api_key.clone()
        } else {
            String::new()
        }
    }))
}

fn catalog_request(body: Value, cfg: &Settings) -> Result<(Model, String), Fault> {
    let patch: CatalogRequest = parse(body)?;
    let model = Model {
        provider: patch.provider,
        base_url: patch.base_url,
        model: String::new(),
    };
    let key = model_key(&model, patch.api_key, cfg)?;
    if model.provider == "deepseek" && key.trim().is_empty() {
        return Err(fail(
            422,
            "model_key_required",
            "请填写 DeepSeek API 密钥，再获取模型列表。",
        ));
    }
    Ok((model, key))
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Send {
    kind: String,
    account_id: String,
    target_id: String,
    text: String,
    attachment: Option<media::Attachment>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Notebook {
    account_id: String,
    kind: String,
    target_id: String,
    op: String,
    #[serde(default)]
    query: String,
    #[serde(default)]
    before: String,
    #[serde(default)]
    pins: bool,
    #[serde(default)]
    seq: String,
    #[serde(default)]
    version: String,
    #[serde(default)]
    text: String,
}

fn notebook_request(body: Value, cfg: &Settings) -> Result<Value, Fault> {
    let req: Notebook = parse(body)?;
    let valid_seq = |s: &str| {
        !s.is_empty() && !s.starts_with('0') && s.len() <= 18 && s.bytes().all(|b| b.is_ascii_digit())
    };
    let change = matches!(req.op.as_str(), "pin" | "unpin" | "correct" | "revert" | "forget");
    if !qq_id(&req.account_id) || !qq_id(&req.target_id)
        || !matches!(req.kind.as_str(), "private" | "group")
        || !(change || matches!(req.op.as_str(), "trace" | "memory"))
        || !text(&req.query, 80) || (!req.before.is_empty() && !valid_seq(&req.before))
        || change && (!valid_seq(&req.seq) || req.version.len()!=64 || !req.version.bytes().all(|b| b.is_ascii_hexdigit()))
        || !change && (!req.seq.is_empty() || !req.version.is_empty())
        || if req.op == "correct" { !text(&req.text,500) || req.text.trim().is_empty() } else { !req.text.is_empty() }
    {
        return Err(Fault::bad());
    }
    let policy = cfg.owner_policy();
    if cfg.contacts.account_id != req.account_id || !cfg.contacts.contains(&req.kind,&req.target_id)
        || req.op!="trace" && (req.kind!="private" || policy["target"]!=req.target_id || policy["archival"]!=true)
    {
        return Err(fail(403,"target_not_allowed","当前会话未授权或未开启长期记忆。"));
    }
    Ok(json!({"op":req.op,"accountId":req.account_id,"targetId":req.target_id,"kind":req.kind,
              "query":req.query,"before":req.before,"pins":req.pins,"seq":req.seq,"version":req.version,
              "text":req.text,"ownerPolicy":policy}))
}

#[test]
fn chat_notebook_uses_saved_grants_and_rejects_client_policy() {
    let mut cfg = settings::defaults();
    cfg.contacts.account_id = "101101".into();
    cfg.contacts.friends = "202202\n303303".into();
    cfg.rules.memory = true;
    cfg.rules.behavior.close_friend_qq = "202202".into();
    cfg.rules.behavior.close_friend_account_id = "101101".into();
    let mut req = json!({"op":"trace","kind":"private","accountId":"101101","targetId":"202202"});
    assert!(notebook_request(req.clone(),&cfg).is_ok());
    req["op"] = json!("memory");
    assert!(notebook_request(req.clone(),&cfg).is_err());
    cfg.rules.behavior.long_term_memory = true;
    assert!(notebook_request(req.clone(),&cfg).is_ok());
    req["targetId"] = json!("303303");
    assert!(notebook_request(req.clone(),&cfg).is_err());
    req["targetId"] = json!("202202");
    req["op"] = json!("forget");
    assert!(notebook_request(req.clone(),&cfg).is_err());
    req["seq"] = json!("4");
    req["version"] = json!("1".repeat(64));
    assert!(notebook_request(req.clone(),&cfg).is_ok());
    req["ownerPolicy"] = cfg.owner_policy();
    assert!(notebook_request(req,&cfg).is_err());
}

fn parse<T: DeserializeOwned>(value: Value) -> Result<T, Fault> {
    serde_json::from_value(value).map_err(|_| Fault::bad())
}
fn fail(status: u16, code: &str, message: &str) -> Fault {
    Fault::Action(status, code.into(), message.into())
}
fn storage(_: std::io::Error) -> Fault {
    fail(
        503,
        "chat_storage_unavailable",
        "无法打开 Chat 的应用数据，请检查系统数据卷。",
    )
}
fn reply_error(f: Fault) -> Response {
    let (status, code, message) = match f {
        Fault::Action(s, c, m) => (s, c, m),
        Fault::Absent => (
            503,
            "chat_service_unavailable".into(),
            "请在「账号登录」中启动 QQ 环境。".into(),
        ),
    };
    json_response(
        status,
        reason(status),
        json!({"error":code,"message":message}),
    )
}
fn offline(source: RuntimeSource, cfg: &Settings, starting: bool) -> Value {
    let mut runtime = Runtime::offline();
    if source == RuntimeSource::Mock {
        return runtime.public(
            source,
            cfg,
            Some("当前为预览环境，QQ 登录需要在 Elysium OS 上操作。"),
        );
    }
    let status = std::fs::read_to_string("/var/run/elysium-chat-state/status").unwrap_or_default();
    if status.trim() == "stopped" && !starting {
        return runtime.public(source, cfg, Some("QQ 环境已停止，可通过扫码登录重新启动。"));
    }
    let (message, failed) = match status.trim() {
        "stopped" => ("正在启动 QQ 环境。", false),
        "startingEngine" => ("正在启动系统托管的运行环境。", false),
        "pulling" => ("正在下载 QQ 运行环境，首次启动需要一些时间。", false),
        "loadingComponent" => ("正在校验并安装 QQ 组件。", false),
        "starting" | "preparing" | "running" => ("正在等待 QQ 客户端就绪。", false),
        "componentMissing" => (
            "系统未找到本版 QQ 组件。离线设备可在「系统文件」根目录上传发行时随附的 qq-linux-amd64-045cb917c7d6.tar，再回到这里重试。",
            true,
        ),
        "componentInvalid" => (
            "QQ 组件校验失败，请重新获取本版系统随附的组件并重试。",
            true,
        ),
        "storageFull" => (
            "应用数据区空间不足，请在「存储」中释放或扩展空间后重试。",
            true,
        ),
        "dataUnavailable" => ("QQ 无法访问系统数据卷，请检查存储后重试。", true),
        "safeMode" => ("设备处于安全模式，恢复正常启动后即可登录 QQ。", true),
        "engineUnavailable" => ("系统未能启动 QQ 运行环境，请重试。", true),
        "imageUnavailable" => (
            "QQ 运行环境下载失败，请检查设备网络和可用存储后重试。",
            true,
        ),
        "runtimeFailed" => ("QQ 客户端启动失败，请重新启动登录。", true),
        _ if starting => ("正在准备 QQ 环境。", false),
        _ => return runtime.public(source, cfg, Some("点击扫码登录，由系统启动 QQ 环境。")),
    };
    runtime.preparing(message, failed);
    runtime.public(source, cfg, Some(message))
}
fn observed(
    result: Result<Runtime, Fault>,
    source: RuntimeSource,
    cfg: &Settings,
    refreshing: bool,
) -> Result<Value, Fault> {
    match result {
        Ok(live) => Ok(live.public(source, cfg, None)),
        Err(Fault::Absent) if !refreshing || source == RuntimeSource::Openwrt => {
            Ok(offline(source, cfg, refreshing))
        }
        Err(f) => Err(f),
    }
}
fn poll(
    session: &dyn Session,
    source: RuntimeSource,
    store: &Store,
    action: &str,
    sync_grants: bool,
) -> Result<Value, Fault> {
    if sync_grants {
        let cfg = store.load().map_err(storage)?;
        let refreshing = action == "refresh";
        let result = session.call(action, json!({"contacts":cfg.contacts,"ownerPolicy":cfg.owner_policy()}));
        return observed(result, source, &cfg, refreshing);
    }
    // During a mutation this must be a pure snapshot. Applying an old
    // allowlist here could restore a contact the user has just removed.
    let result = session.call(action, json!({}));
    let latest = store.load().map_err(storage)?;
    observed(result, source, &latest, action == "refresh")
}
fn guard_account(live: &Runtime, account: &str) -> Result<(), Fault> {
    if !qq_id(account) || !live.online || !live.connected || live.qq.account_id != account {
        Err(fail(
            409,
            "qq_account_changed",
            "QQ 账号已变更或离线，请重新选择当前账号的会话。",
        ))
    } else {
        Ok(())
    }
}

fn update(
    endpoint: &str,
    body: Value,
    source: RuntimeSource,
    store: &Store,
    session: &dyn Session,
    mut cfg: Settings,
) -> Result<Value, Fault> {
    let previous = cfg.contacts.clone();
    match endpoint {
        "clear-key" if body == json!({}) => {
            cfg.api_key.clear();
            cfg.verified = false;
        }
        "config" => {
            let patch: ModelPatch = parse(body)?;
            if patch.model.model.trim().is_empty() {
                return Err(fail(422, "model_required", "请填写模型名称后再保存。"));
            }
            cfg.api_key = model_key(&patch.model, patch.api_key, &cfg)?;
            cfg.model = patch.model;
            cfg.verified = false;
        }
        "persona" => {
            let has_mode = body.get("mode").is_some();
            let mut v: Persona = parse(body)?;
            if !has_mode {
                // Editing the QQ profile in an older console must not change the mode.
                v.mode = cfg.persona.mode;
            }
            if v.shared() && (v.name.trim().is_empty() || v.name.chars().any(char::is_control)) {
                return Err(fail(422, "persona_invalid", "请给共同使用的人设填写单行角色名称。"));
            }
            if v.shared() {
                for field in [&mut v.summary, &mut v.voice, &mut v.boundaries] {
                    *field = field.replace("\r\n", "\n");
                    if field.chars().any(|c| c.is_control() && !matches!(c, '\n' | '\t')) {
                        return Err(fail(422, "persona_invalid", "共同人设中含有无法使用的控制字符，请检查粘贴的内容。"));
                    }
                }
            }
            if !v.valid() {
                return Err(fail(422,"persona_invalid","角色名称最多 80 字，角色简介最多 8000 字，表达方式和边界各最多 4000 字。"));
            }
            v.upgrade_factory_text();
            cfg.persona = v;
        }
        "rules" => {
            let has_behavior = body.get("behavior").is_some();
            let has_times = body["behavior"].get("closeFriendTimes").is_some();
            let has_retention = body["behavior"].get("longTermMemory").is_some();
            let has_interval = body["behavior"].get("closeFriendIntervalMinutes").is_some();
            let knows_main_contact = has_times || has_interval
                || body["behavior"].get("closeFriendQq").is_some()
                || body["behavior"].get("closeFriendAccountId").is_some();
            let mut v: Rules = parse(body)?;
            if !has_behavior {
                v.behavior = cfg.rules.behavior.clone();
            } else if !knows_main_contact {
                v.behavior.close_friend_qq.clone_from(&cfg.rules.behavior.close_friend_qq);
                v.behavior.close_friend_account_id.clone_from(&cfg.rules.behavior.close_friend_account_id);
            }
            if v.behavior.close_friend_qq == cfg.rules.behavior.close_friend_qq
                && v.behavior.close_friend_account_id == cfg.rules.behavior.close_friend_account_id
            {
                if !has_retention {
                    v.behavior.long_term_memory = cfg.rules.behavior.long_term_memory;
                }
                // Older clients may submit an empty time list without knowing about intervals.
                if !has_times && v.behavior.close_friend_interval_minutes == 0 {
                    v.behavior.close_friend_times = cfg.rules.behavior.close_friend_times.clone();
                }
                if !has_interval && v.behavior.close_friend_times.is_empty() {
                    v.behavior.close_friend_interval_minutes = cfg.rules.behavior.close_friend_interval_minutes;
                }
            }
            if !v.memory || v.behavior.close_friend_qq.is_empty() {
                v.behavior.long_term_memory = false;
            }
            if !v.behavior.valid_schedule() {
                return Err(fail(422, "main_contact_times_invalid", "请选择主账号和一种发送方式。每日可设最多三个不重复的 HH:MM 时刻，间隔可设为 1 至 10080 分钟。"));
            }
            if !v.behavior.close_friend_qq.is_empty()
                && (v.behavior.close_friend_qq != cfg.rules.behavior.close_friend_qq
                    || v.behavior.close_friend_account_id != cfg.rules.behavior.close_friend_account_id
                    || v.behavior.long_term_memory != cfg.rules.behavior.long_term_memory
                    || v.behavior.close_friend_times != cfg.rules.behavior.close_friend_times
                    || v.behavior.close_friend_interval_minutes != cfg.rules.behavior.close_friend_interval_minutes)
                && (v.behavior.close_friend_account_id != cfg.contacts.account_id
                    || !cfg.contacts.contains("private", &v.behavior.close_friend_qq))
            {
                return Err(fail(422, "main_contact_required", "请从当前 QQ 账号已授权的好友中选择主账号。"));
            }
            if v.trigger == "wake-word" && !v.has_wake_word() {
                return Err(fail(
                    422,
                    "wake_word_required",
                    "请填写至少一个唤醒词后再保存。",
                ));
            }
            if !v.valid() {
                return Err(Fault::bad());
            }
            cfg.rules = v;
        }
        "contacts" => {
            let next: Contacts = parse(body)?;
            if !next.valid() {
                return Err(Fault::bad());
            }
            let live = session.call("state", json!({"contacts":previous}))?;
            guard_account(&live, &next.account_id)?;
            if [("private", &next.friends), ("group", &next.groups)]
                .into_iter()
                .any(|(kind, ids)| {
                    ids.lines()
                        .any(|id| !live.directory.iter().any(|c| c.kind == kind && c.id == id))
                })
            {
                return Err(fail(
                    409,
                    "contacts_changed",
                    "好友或群列表已变化，请同步联系人后再保存。",
                ));
            }
            if next.account_id != cfg.rules.behavior.close_friend_account_id
                || !next.contains("private", &cfg.rules.behavior.close_friend_qq) {
                cfg.rules.behavior.long_term_memory = false;
            }
            cfg.contacts = next;
        }
        _ => return Err(Fault::bad()),
    }
    // Stop in-flight replies before publishing new instructions or grants.
    let refresh = matches!(endpoint, "rules" | "persona");
    if !refresh || !reply_restore::ready(&cfg) {
        reply_restore::remember(store, &mut cfg, ReplyPreference::Paused)?;
    }
    let resume_token = match session.call(
        "pause",
        if refresh {
            json!({"forSettings":true})
        } else {
            json!({})
        },
    ) {
        Ok(_) if endpoint == "contacts" && !previous.account_id.is_empty() => {
            // Revoke removed scopes before saving. Do not temporarily revoke the
            // owner when the operator merely changes an unrelated group.
            let retained = |kind: &str, ids: &str| -> String {
                ids.lines().filter(|id| previous.account_id == cfg.contacts.account_id
                    && cfg.contacts.contains(kind, id)).collect::<Vec<_>>().join("\n")
            };
            let contacts = Contacts {
                account_id: previous.account_id.clone(),
                friends: retained("private", &previous.friends),
                groups: retained("group", &previous.groups),
            };
            session.call("permissions", json!({"contacts":contacts}))?;
            None
        }
        Ok(paused) => paused.resume_token,
        Err(Fault::Absent) => None,
        Err(f) => return Err(f),
    };
    if endpoint == "clear-key" {
        store.forget_legacy_key().map_err(storage)?;
    }
    store.save(&cfg).map_err(storage)?;
    if let Some(token) = resume_token
        && cfg.verified
        && cfg.rules.trigger != "manual"
        && ((cfg.rules.group_replies && !cfg.contacts.groups.is_empty())
            || (cfg.rules.private_replies && !cfg.contacts.friends.is_empty()))
    {
        return observed(
            session.call(
                "apply-settings",
                json!({"resumeToken":token,"config":cfg.worker_config()}),
            ),
            source,
            &cfg,
            false,
        );
    }
    observed(
        session.call("state", json!({"contacts":cfg.contacts,"confirmedGrants":endpoint=="contacts","ownerPolicy":cfg.owner_policy()})),
        source,
        &cfg,
        false,
    )
}

fn act(
    action: &str,
    body: Value,
    source: RuntimeSource,
    store: &Store,
    session: &dyn Session,
    mut cfg: Settings,
) -> Result<Value, Fault> {
    let mut data = json!({"contacts":cfg.contacts});
    if matches!(action, "stop-environment" | "pause") {
        if body != json!({}) { return Err(Fault::bad()); }
        reply_restore::remember(store, &mut cfg, ReplyPreference::Paused)?;
    }
    if action == "stop-environment" {
        match session.call("pause", json!({})) {
            Ok(_) | Err(Fault::Absent) => (),
            Err(e) => return Err(e),
        }
        session.stop()?;
        return Ok(offline(source, &cfg, false));
    }
    let sending = matches!(action, "send" | "send-media");
    if sending {
        let send: Send = parse(body)?;
        if !qq_id(&send.target_id)
            || !qq_id(&send.account_id)
            || !matches!(send.kind.as_str(), "private" | "group")
            || !text(&send.text, 4000)
            || (action == "send-media") != send.attachment.is_some()
            || send.attachment.is_none() && send.text.trim().is_empty()
        {
            return Err(Fault::bad());
        }
        if cfg.contacts.account_id != send.account_id
            || !cfg.contacts.contains(&send.kind, &send.target_id)
        {
            return Err(fail(
                403,
                "target_not_allowed",
                "请先在当前账号中授权这个好友或群。",
            ));
        }
        data = json!({"kind":send.kind,"accountId":send.account_id,"targetId":send.target_id,"text":send.text});
        if let Some(attachment) = send.attachment {
            if !attachment.valid() {
                return Err(fail(
                    422,
                    "attachment_invalid",
                    "附件格式无效，请选择 4 MiB 以内的图片或 QQ 表情。",
                ));
            }
            data["attachment"] = json!(attachment);
        }
    } else if matches!(action, "library-add" | "library-remove") {
        let obj = body.as_object().ok_or_else(Fault::bad)?;
        let field = |key: &str| obj.get(key).and_then(Value::as_str);
        if !field("accountId").is_some_and(qq_id) {
            return Err(Fault::bad());
        }
        let valid = if action == "library-add" {
            obj.len() == 5 && field("name").is_some_and(|name| !name.trim().is_empty() && text(name, 40))
                && field("description").is_some_and(|value| text(value, 200))
                && matches!(field("kind"), Some("image" | "sticker" | "reference"))
                && field("dataUrl").is_some_and(media::valid_upload)
        } else {
            obj.len() == 2 && field("id").is_some_and(media::media_id)
        };
        if !valid {
            return Err(fail(422,"library_invalid","素材信息无效，请检查名称、说明和图片文件。"));
        }
        data = body;
    } else if body != json!({}) {
        return Err(Fault::bad());
    }
    if matches!(action, "verify" | "enable") && cfg.model.model.trim().is_empty() {
        return Err(fail(409, "model_required", "请先保存要使用的模型。"));
    }
    if action == "verify" {
        let checked = catalog::verify(&cfg.model, &cfg.api_key);
        let rejected = matches!(&checked, Err(Fault::Action(_, code, _)) if code == "model_auth" || code == "model_request");
        if (checked.is_ok() || rejected) && cfg.verified != checked.is_ok() {
            cfg.verified = checked.is_ok();
            store.save(&cfg).map_err(storage)?;
        }
        checked?;
        return observed(session.call("state", json!({})), source, &cfg, false);
    }
    if action == "enable" {
        if !cfg.verified {
            return Err(fail(409, "model_unverified", "请先验证已保存的模型。"));
        }
        if cfg.rules.trigger == "manual"
            || !(cfg.rules.group_replies || cfg.rules.private_replies)
            || cfg.rules.trigger == "wake-word" && !cfg.rules.has_wake_word()
        {
            return Err(fail(
                409,
                "rules_required",
                "请选择自动回复的触发方式和会话类型。",
            ));
        }
        data["config"] = cfg.worker_config();
    }
    let result = session.call(if sending { "send" } else { action }, data);
    match result {
        Ok(live) => {
            if action == "enable" {
                let account_id = cfg.contacts.account_id.clone();
                let saved = guard_account(&live, &account_id).and_then(|()| {
                    if !live.enabled { return Err(Fault::service()); }
                    reply_restore::remember(store, &mut cfg, ReplyPreference::Enabled { account_id })
                });
                if let Err(error) = saved {
                    session.call("pause", json!({}))?;
                    return Err(error);
                }
            }
            Ok(live.public(source, &cfg, None))
        }
        Err(Fault::Absent) if action == "login" && source == RuntimeSource::Openwrt => {
            session.start_login()?;
            Ok(offline(source, &cfg, true))
        }
        Err(Fault::Absent) if action == "pause" => Ok(offline(source, &cfg, false)),
        Err(f) => Err(f),
    }
}

pub(super) fn route(
    request: AuthRequest<'_>,
    source: RuntimeSource,
    auth: &dyn AuthenticationService,
) -> Response {
    if !auth.enabled() {
        return reply_error(fail(503, "authentication_required", "请先登录系统。"));
    }
    let path = request.path.strip_prefix(PREFIX).unwrap_or("");
    let media_path = path.strip_prefix("/media/");
    let read = media_path.is_some() || matches!(path, "" | "/" | "/state" | "/usage");
    let write = matches!(
        path,
        "/config"
            | "/notebook"
            | "/clear-key"
            | "/balance"
            | "/social"
            | "/bilibili-auth"
            | "/bilibili-fish"
            | "/bilibili-relay"
            | "/website"
            | "/models"
            | "/persona"
            | "/rules"
            | "/contacts"
            | "/actions/login"
            | "/actions/refresh-qr"
            | "/actions/stop-environment"
            | "/actions/refresh"
            | "/actions/sync"
            | "/actions/send"
            | "/actions/send-media"
            | "/actions/library-add"
            | "/actions/library-remove"
            | "/actions/verify"
            | "/actions/enable"
            | "/actions/pause"
    );
    if !read && !write {
        return reply_error(fail(404, "not_found", "找不到此 Chat 操作。"));
    }
    if request.method != if read { "GET" } else { "POST" } {
        return reply_error(fail(405, "method_not_allowed", "请求方式无效。"));
    }
    if let Err(r) = auth.authorize(
        request,
        if read {
            Capability::SystemRead
        } else {
            Capability::SystemUpdateWrite
        },
    ) {
        return auth_response(r);
    }
    if let Some(path) = media_path {
        if !request.body.is_empty() {
            return reply_error(Fault::bad());
        }
        return Store::open(source)
            .map_err(storage)
            .and_then(|store| media::read(path, &store, &Managed(source)))
            .unwrap_or_else(reply_error);
    }
    let result = (|| {
        if read && !request.body.is_empty() {
            return Err(Fault::bad());
        }
        let body = if read {
            Value::Null
        } else {
            if !request.content_type.is_some_and(|s| {
                s.split(';')
                    .next()
                    .unwrap_or("")
                    .trim()
                    .eq_ignore_ascii_case("application/json")
            }) {
                return Err(fail(415, "json_required", "需要 JSON 请求。"));
            }
            serde_json::from_slice(request.body).map_err(|_| Fault::bad())?
        };
        if path == "/bilibili-auth" {
            return bilibili::route(body, source);
        }
        if path == "/bilibili-fish" {
            return bili_fish::route(body, source);
        }
        if path == "/bilibili-relay" {
            return fish_relay::route(body, source);
        }
        if path == "/models" || path == "/balance" {
            let cfg = Store::open(source)
                .and_then(|store| store.load())
                .map_err(storage)?;
            if path == "/balance" {
                if body != json!({}) { return Err(Fault::bad()); }
                return Ok(json!(catalog::balance(&cfg.model, &cfg.api_key)?));
            }
            let (model, key) = catalog_request(body, &cfg)?;
            return Ok(json!({"models": catalog::list(&model, &key)?}));
        }
        let session = Managed(source);
        if path == "/website" {
            if fish::handles(&body) {
                let store = Store::open(source).map_err(storage)?;
                return fish::dispatch(body, &store, &session);
            }
            return Err(Fault::bad());
        }
        if path == "/social" && matches!(
            body.get("op").and_then(Value::as_str),
            Some("pending" | "members" | "history" | "group-card")
        ) {
            // Reading QQ must not occupy the mutation slot or block a concurrent revocation.
            // The worker rechecks the current account and grants before releasing results.
            let cfg = Store::open(source).and_then(|store| store.load()).map_err(storage)?;
            return social::route(body, &cfg.contacts, &session);
        }
        if read || path == "/actions/refresh" {
            if !read && body != json!({}) {
                return Err(Fault::bad());
            }
            let guard = TRANSACTION.poll()?;
            let store = Store::open(source).map_err(storage)?;
            let value = poll(
                &session,
                source,
                &store,
                if read { "state" } else { "refresh" },
                guard.is_some(),
            )?;
            if path == "/usage" {
                return Ok(
                    json!({"schemaVersion":1,"source":value["source"],"usage":value["usage"]}),
                );
            }
            return Ok(value);
        }
        // Reject retired connection fields before competing with a genuine write.
        if path == "/config" {
            parse::<ModelPatch>(body.clone())?;
        }
        let _guard = TRANSACTION.change()?;
        let store = Store::open(source).map_err(storage)?;
        let cfg = store.load().map_err(storage)?;
        if path == "/notebook" {
            return session.request("notebook", notebook_request(body, &cfg)?);
        }
        if path == "/social" {
            return social::route(body, &cfg.contacts, &session);
        }
        if let Some(action) = path.strip_prefix("/actions/") {
            act(action, body, source, &store, &session, cfg)
        } else {
            update(&path[1..], body, source, &store, &session, cfg)
        }
    })();
    match result {
        Ok(body) => json_response(200, "OK", body),
        Err(f) => reply_error(f),
    }
}

/// Admit the one larger JSON request before reserving memory or reading its body.
/// The dispatcher authorizes the session again once the upload is complete.
pub(super) fn media_upload_length(
    request: AuthRequest<'_>,
    length: Option<u64>,
    auth: &dyn AuthenticationService,
) -> Result<usize, Response> {
    if !auth.enabled() {
        return Err(reply_error(fail(
            503,
            "authentication_required",
            "请先登录系统。",
        )));
    }
    if request.method != "POST" {
        return Err(reply_error(fail(
            405,
            "method_not_allowed",
            "请求方式无效。",
        )));
    }
    auth.authorize(request, Capability::SystemUpdateWrite)
        .map_err(auth_response)?;
    if !request.content_type.is_some_and(|s| {
        s.split(';')
            .next()
            .unwrap_or("")
            .trim()
            .eq_ignore_ascii_case("application/json")
    }) {
        return Err(reply_error(fail(415, "json_required", "需要 JSON 请求。")));
    }
    let Some(length) = length else {
        return Err(reply_error(fail(
            411,
            "content_length_required",
            "缺少请求长度。",
        )));
    };
    if length > media::MAX_REQUEST as u64 {
        return Err(reply_error(fail(
            413,
            "attachment_too_large",
            "图片大小不能超过 4 MiB。",
        )));
    }
    Ok(length as usize)
}

#[cfg(test)]
#[path = "chat_http_tests.rs"]
mod tests;
