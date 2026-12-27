//! Bounded private IPC to the OS-managed QQ process. A failed send is never replayed.
use super::media::{ImageData, MessageSegment};
use super::settings::{Contacts, ReplyPreference, Settings};
use crate::provider::RuntimeSource;
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Account {
    phase: String,
    pub account_id: String,
    account_name: String,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct ReplyIdentity {
    pub phase: String,
    pub account_id: String,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct ReplyStatus {
    pub enabled: bool,
    #[serde(default)]
    pub connected: Option<bool>,
    #[serde(default)]
    pub restore_eligible: bool,
    // Older workers do not support restoring inbox grants separately.
    pub contacts_ready: Option<bool>,
    pub qq: ReplyIdentity,
}
#[derive(Deserialize, Serialize)]
pub(super) struct Contact {
    pub id: String,
    pub kind: String,
    name: String,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Message {
    id: String,
    target_id: String,
    kind: String,
    direction: String,
    text: String,
    #[serde(
        default,
        deserialize_with = "super::media::segments",
        skip_serializing_if = "Vec::is_empty"
    )]
    segments: Vec<MessageSegment>,
    created_at: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    sender_name: Option<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Log {
    message: String,
    level: String,
    created_at: String,
}
#[derive(Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Usage {
    received: u64,
    sent: u64,
    tokens: u64,
    last_activity_epoch_seconds: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    today: Option<DailyUsage>,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct DailyUsage {
    received: u64,
    sent: u64,
    automatic: u64,
    tokens: u64,
    private_received: u64,
    group_received: u64,
    hourly: [u64; 24],
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Login {
    phase: String,
    message: Option<String>,
    qr_data_url: Option<String>,
    #[serde(skip_serializing)]
    qr_url: Option<String>,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct LibraryAsset {
    id: String,
    name: String,
    description: String,
    kind: String,
    bytes: usize,
}

#[derive(Deserialize)]
struct ExpiredGrant {
    kind: String,
    id: String,
}

#[derive(Deserialize, Serialize)]
pub(super) struct Runtime {
    #[serde(default, rename = "browserSocketPresent", skip_serializing_if = "Option::is_none")]
    browser_socket_present: Option<bool>,
    #[serde(default, rename = "expiredGrants", skip_serializing)]
    expired_grants: Vec<ExpiredGrant>,
    #[serde(default, rename = "mediaLibrary")]
    media_library: Vec<LibraryAsset>,
    #[serde(default, rename = "resumeToken", skip_serializing)]
    pub resume_token: Option<String>,
    pub online: bool,
    pub connected: bool,
    pub enabled: bool,
    #[serde(default, rename = "replyRestoreBlocked")]
    pub reply_restore_blocked: bool,
    thinking: bool,
    pub qq: Account,
    login: Option<Login>,
    pub directory: Vec<Contact>,
    messages: Vec<Message>,
    logs: Vec<Log>,
    usage: Usage,
}
impl Runtime {
    pub(super) fn offline() -> Self {
        Self {
            browser_socket_present: None,
            expired_grants: vec![],
            resume_token: None,
            media_library: vec![],
            online: false,
            connected: false,
            enabled: false,
            reply_restore_blocked: false,
            thinking: false,
            qq: Account {
                phase: "offline".into(),
                account_id: String::new(),
                account_name: String::new(),
            },
            login: None,
            directory: vec![],
            messages: vec![],
            logs: vec![],
            usage: Usage::default(),
        }
    }
    pub(super) fn preparing(&mut self, message: &str, failed: bool) {
        self.qq.phase = if failed { "offline" } else { "waiting" }.into();
        self.login = Some(Login {
            phase: if failed { "error" } else { "preparing" }.into(),
            message: Some(message.into()),
            qr_data_url: None,
            qr_url: None,
        });
    }
    pub(super) fn public(
        mut self,
        source: RuntimeSource,
        cfg: &Settings,
        hint: Option<&str>,
    ) -> Value {
        if let Some(login) = &mut self.login {
            let original = login.qr_data_url.take();
            if login.phase == "qr" {
                login.qr_data_url = login
                    .qr_url
                    .take()
                    .filter(|url| url.len() <= 2048)
                    .and_then(|url| qrcode::QrCode::new(url.as_bytes()).ok())
                    .map(|qr| {
                        let image = qr
                            .render::<qrcode::render::svg::Color>()
                            .min_dimensions(240, 240)
                            .build();
                        format!("data:image/svg+xml;base64,{}", STANDARD.encode(image))
                    })
                    .or_else(|| {
                        original.filter(|url| {
                            url.len() <= 256 * 1024
                                && (url.starts_with("data:image/png;base64,")
                                    || url.starts_with("data:image/jpeg;base64,"))
                        })
                    });
                if login.qr_data_url.is_none() {
                    login.phase = "error".into();
                    login.message = Some("无法读取 QQ 返回的二维码，请重新获取。".into());
                }
            }
        }
        let mut contacts = if self.online && self.qq.account_id == cfg.contacts.account_id {
            cfg.contacts.clone()
        } else {
            Contacts::default()
        };
        for (kind, ids) in [
            ("private", &mut contacts.friends),
            ("group", &mut contacts.groups),
        ] {
            *ids = ids
                .lines()
                .filter(|id| {
                    !self
                        .expired_grants
                        .iter()
                        .any(|grant| grant.kind == kind && grant.id == *id)
                })
                .collect::<Vec<_>>()
                .join("\n");
        }
        self.messages
            .retain(|m| contacts.contains(&m.kind, &m.target_id));
        let mut state = json!(self);
        state["replyEnabledOnRestart"] = json!(matches!(&cfg.reply_preference, ReplyPreference::Enabled { account_id } if super::settings::qq_id(account_id)));
        let mut model = json!(cfg.model);
        model["apiKeyConfigured"] = json!(!cfg.api_key.is_empty());
        model["verified"] = json!(cfg.verified);
        state.as_object_mut().unwrap().extend(json!({"schemaVersion":1,
            "source":if source==RuntimeSource::Mock {"mock"}else{"openwrt"}, "serviceStatus":if hint.is_some() {"waiting"}else{"ready"},
            "serviceMessage":hint,"model":model,"persona":cfg.persona,"rules":cfg.rules,
            "contacts":{"friends":contacts.friends,"groups":contacts.groups},
            "updatedAtEpochSeconds":SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs()}).as_object().unwrap().clone());
        state
    }
}

#[derive(Debug)]
pub(super) enum Fault {
    Absent,
    Action(u16, String, String),
}
impl Fault {
    pub(super) fn bad() -> Self {
        Self::Action(
            400,
            "invalid_chat_request".into(),
            "提交的 Chat 设置无效。".into(),
        )
    }
    pub(super) fn service() -> Self {
        Self::Action(
            503,
            "chat_service_unavailable".into(),
            "QQ 服务暂时无法响应，请检查运行状态。".into(),
        )
    }
}
pub(super) trait Session {
    fn call(&self, action: &str, data: Value) -> Result<Runtime, Fault>;
    fn reply_status(&self, _action: &str, _data: Value) -> Result<ReplyStatus, Fault> {
        Err(Fault::Absent)
    }
    fn media(&self, _scope: Value) -> Result<ImageData, Fault> {
        Err(Fault::Absent)
    }
    fn start(&self) -> Result<(), Fault>;
    fn start_login(&self) -> Result<(), Fault> {
        self.start()
    }
    fn stop(&self) -> Result<(), Fault> {
        Err(Fault::Absent)
    }
}
pub(super) struct Managed(pub RuntimeSource);
impl Managed {
    fn start_environment(&self, start: &str, restart: &str) -> Result<(), Fault> {
        if self.0 != RuntimeSource::Openwrt || !cfg!(target_os = "linux") {
            return Err(Fault::service());
        }
        // procd retains a failed instance after it exhausts its respawn limit.
        let state =
            std::fs::read_to_string("/var/run/elysium-chat-state/status").unwrap_or_default();
        let command = match state.trim() {
            "engineUnavailable" | "imageUnavailable" | "runtimeFailed" | "dataUnavailable"
            | "safeMode" | "componentMissing" | "componentInvalid" | "storageFull" => restart,
            _ => start,
        };
        service_command(command)
    }

    pub(super) fn request<T: serde::de::DeserializeOwned>(
        &self,
        action: &str,
        data: Value,
    ) -> Result<T, Fault> {
        if self.0 == RuntimeSource::Mock {
            return Err(Fault::Absent);
        }
        #[cfg(target_os = "linux")]
        {
            exchange_body(
                std::path::Path::new("/var/run/elysium-chat/control.sock"),
                10001, // The worker runs separately from the QQ process (uid 1000).
                action,
                data,
            )
        }
        #[cfg(not(target_os = "linux"))]
        {
            let _ = (action, data);
            Err(Fault::Absent)
        }
    }
}
impl Session for Managed {
    fn reply_status(&self, action: &str, data: Value) -> Result<ReplyStatus, Fault> {
        self.request(action, data)
    }
    fn start_login(&self) -> Result<(), Fault> {
        if self.0 != RuntimeSource::Openwrt || !cfg!(target_os = "linux") {
            return Err(Fault::service());
        }
        service_command("start_qr")
    }
    fn stop(&self) -> Result<(), Fault> {
        if self.0 != RuntimeSource::Openwrt || !cfg!(target_os = "linux") {
            return Err(Fault::Absent);
        }
        service_command("stop_managed")
    }
    fn call(&self, action: &str, data: Value) -> Result<Runtime, Fault> {
        self.request(action, data)
    }
    fn media(&self, scope: Value) -> Result<ImageData, Fault> {
        self.request("media", scope)
    }
    fn start(&self) -> Result<(), Fault> {
        self.start_environment("start", "restart")
    }
}
fn service_command(command: &str) -> Result<(), Fault> {
    use std::process::{Command, Stdio};
    let status = Command::new("/etc/init.d/elysium-chat")
        .arg(command)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|_| Fault::service())?;
    if status.success() {
        Ok(())
    } else {
        Err(Fault::service())
    }
}
#[cfg(all(test, target_os = "linux"))]
pub(super) fn exchange(
    path: &std::path::Path,
    expected_uid: libc::uid_t,
    action: &str,
    data: Value,
) -> Result<Runtime, Fault> {
    exchange_body(path, expected_uid, action, data)
}
#[cfg(target_os = "linux")]
pub(super) fn exchange_body<T: serde::de::DeserializeOwned>(
    path: &std::path::Path,
    expected_uid: libc::uid_t,
    action: &str,
    data: Value,
) -> Result<T, Fault> {
    use std::{
        io::{BufRead, BufReader, ErrorKind, Read, Write},
        os::{fd::AsRawFd, unix::net::UnixStream},
        time::Duration,
    };
    let mut stream = UnixStream::connect(path).map_err(|e| match e.kind() {
        ErrorKind::NotFound | ErrorKind::ConnectionRefused => Fault::Absent,
        _ => Fault::service(),
    })?;
    let mut peer = libc::ucred {
        pid: 0,
        uid: 0,
        gid: 0,
    };
    let mut len = std::mem::size_of_val(&peer) as libc::socklen_t;
    if unsafe {
        libc::getsockopt(
            stream.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut peer as *mut libc::ucred).cast(),
            &mut len,
        )
    } != 0
        || len as usize != std::mem::size_of_val(&peer)
        || peer.uid != expected_uid
    {
        return Err(Fault::service());
    }
    stream
        .set_read_timeout(Some(Duration::from_secs(if action == "fish-relay-compose" {
            255
        } else if action == "website"
            || super::bilibili::needs_content_timeout(action, &data) {
            120
        } else {
            38
        })))
        .and_then(|()| stream.set_write_timeout(Some(Duration::from_secs(4))))
        .map_err(|_| Fault::service())?;
    let mut bytes =
        serde_json::to_vec(&json!({"action":action,"data":data})).map_err(|_| Fault::bad())?;
    bytes.push(b'\n');
    stream.write_all(&bytes).map_err(|_| Fault::service())?;
    bytes.clear();
    const MAX: u64 = 8 * 1024 * 1024;
    let result = BufReader::new(stream)
        .take(MAX + 1)
        .read_until(b'\n', &mut bytes);
    if result.is_err() || bytes.len() as u64 > MAX || bytes.last() != Some(&b'\n') {
        return Err(if action == "send" {
            Fault::Action(
                502,
                "send_unconfirmed".into(),
                "尚未取得 QQ 发送回执，请核对会话后再发送。".into(),
            )
        } else {
            Fault::service()
        });
    }
    #[derive(Deserialize)]
    struct Reply {
        status: u16,
        body: Value,
    }
    let reply: Reply = serde_json::from_slice(&bytes).map_err(|_| Fault::service())?;
    if reply.status == 200 {
        return serde_json::from_value(reply.body).map_err(|_| Fault::service());
    }
    #[derive(Deserialize)]
    struct ErrorBody {
        error: String,
        message: String,
    }
    let e: ErrorBody = serde_json::from_value(reply.body).map_err(|_| Fault::service())?;
    if !(400..600).contains(&reply.status) || e.message.len() > 512 || e.error.len() > 64 {
        return Err(Fault::service());
    }
    Err(Fault::Action(reply.status, e.error, e.message))
}
