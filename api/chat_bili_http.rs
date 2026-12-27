//! Management gateway to the independent Bilibili account service.
use super::{Fault, fail, parse};
use crate::provider::RuntimeSource;
#[cfg(any(target_os = "linux", test))]
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::{Deserialize, Serialize};
use serde_json::Value;
#[cfg(any(target_os = "linux", test))]
use serde_json::json;

#[derive(Serialize, Deserialize)]
#[serde(
    tag = "op",
    rename_all = "lowercase",
    rename_all_fields = "camelCase",
    deny_unknown_fields
)]
enum Operation {
    Status {},
    Overview {},
    Start {},
    Cancel { challenge_id: String },
    Read {},
    Material { bvid: String, page: u16 },
}

pub(super) fn valid_bvid(bvid: &str) -> bool {
    bvid.len() == 12 && bvid.starts_with("BV") && bvid.bytes().all(|b| b.is_ascii_alphanumeric())
}

#[cfg(any(target_os = "linux", test))]
pub(super) fn needs_content_timeout(action: &str, data: &Value) -> bool {
    action == "bilibili-auth" && matches!(data["op"].as_str(), Some("read" | "material"))
}

pub(super) fn valid_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub(super) fn route(value: Value, source: RuntimeSource) -> Result<Value, Fault> {
    let op: Operation = parse(value)?;
    match &op {
        Operation::Cancel { challenge_id } if !valid_id(challenge_id) => return Err(Fault::bad()),
        Operation::Material { bvid, page } if !valid_bvid(bvid) || !(1..=1000).contains(page) => {
            return Err(Fault::bad());
        }
        _ => (),
    }
    if source != RuntimeSource::Openwrt {
        return Err(unavailable());
    }
    #[cfg(target_os = "linux")]
    {
        let reply = super::runtime::exchange_body(
            std::path::Path::new("/var/run/elysium-bili/control.sock"),
            10005,
            "bilibili-auth",
            json!(&op),
        )
        .map_err(|_| unavailable())?;
        project(&op, reply)
    }
    #[cfg(not(target_os = "linux"))]
    Err(unavailable())
}

pub(super) fn unavailable() -> Fault {
    fail(503, "bili_service_unavailable", "哔哩哔哩服务暂不可用。")
}

#[cfg(any(target_os = "linux", test))]
#[derive(Serialize, Deserialize)]
struct Video {
    bvid: String,
    title: String,
    author: String,
    url: String,
}

pub(super) fn valid_text(text: &str, max: usize) -> bool {
    !text.trim().is_empty() && text.chars().count() <= max && !text.chars().any(char::is_control)
}

#[cfg(any(target_os = "linux", test))]
impl Video {
    fn valid(&self) -> bool {
        valid_bvid(&self.bvid)
            && self.url == format!("https://www.bilibili.com/video/{}/", self.bvid)
            && valid_text(&self.title, 240)
            && valid_text(&self.author, 80)
    }
}

#[cfg(any(target_os = "linux", test))]
#[derive(Serialize, Deserialize)]
pub(super) struct Cue {
    at: f64,
    end: f64,
    text: String,
}

#[cfg(any(target_os = "linux", test))]
impl Cue {
    pub(super) fn valid(&self) -> bool {
        0.0 <= self.at && self.at <= self.end && valid_text(&self.text, 300)
    }
}

#[cfg(any(target_os = "linux", test))]
#[derive(Serialize, Deserialize)]
struct Material {
    uid: String,
    bvid: String,
    page: u16,
    cid: String,
    title: String,
    url: String,
    language: String,
    cues: Vec<Cue>,
}

#[cfg(any(target_os = "linux", test))]
fn project_material(value: &Value, bvid: &str, page: u16) -> Result<Value, Fault> {
    if !value["cues"]
        .as_array()
        .is_some_and(|items| items.len() <= 32)
    {
        return Err(unavailable());
    }
    let material = Material::deserialize(value).map_err(|_| unavailable())?;
    if material.bvid != bvid
        || material.page != page
        || !super::qq_id(&material.uid)
        || !super::qq_id(&material.cid)
        || !valid_text(&material.title, 240)
        || material.url != format!("https://www.bilibili.com/video/{bvid}/?p={page}")
        || !(material.language.is_empty() || valid_text(&material.language, 32))
        || material.cues.iter().any(|cue| !cue.valid())
    {
        return Err(unavailable());
    }
    let mut result = json!(material);
    result["status"] = json!("material");
    Ok(result)
}

#[cfg(any(target_os = "linux", test))]
fn project(op: &Operation, value: Value) -> Result<Value, Fault> {
    let status = value["status"].as_str().ok_or_else(unavailable)?;
    let read = matches!(op, Operation::Read {});
    if read && !matches!(status, "read" | "idle" | "error") {
        return Err(unavailable());
    }
    if let Operation::Material { bvid, page } = op {
        match status {
            "material" => return project_material(&value, bvid, *page),
            "idle" | "error" => (),
            _ => return Err(unavailable()),
        }
    }
    let uid = || {
        value["uid"]
            .as_str()
            .filter(|s| super::qq_id(s))
            .ok_or_else(unavailable)
    };
    if matches!(op, Operation::Overview {}) {
        return match status {
            "idle" | "expired" | "cancelled" | "reconnecting" | "error" | "waiting" | "scanned" => {
                Ok(json!({"status":status}))
            }
            "authorized" => {
                let mut result = json!({"status":status,"uid":uid()?});
                if let Some(name) = value["fishName"].as_str().filter(|s| valid_text(s, 40)) {
                    result["fishName"] = json!(name.trim());
                }
                if let Some(stage) = value.get("stage") {
                    let stage = stage
                        .as_str()
                        .filter(|stage| {
                            matches!(
                                *stage,
                                "discovery" | "select" | "read" | "summarize" | "draft" | "diary"
                            )
                        })
                        .ok_or_else(unavailable)?;
                    result["stage"] = json!(stage);
                }
                Ok(result)
            }
            _ => Err(unavailable()),
        };
    }
    match status {
        "idle" | "expired" | "cancelled" | "reconnecting" => Ok(json!({"status":status})),
        "authorized" => Ok(json!({"status":status,"uid":uid()?})),
        "read" if read => {
            let items = value["items"]
                .as_array()
                .filter(|v| v.len() <= 20)
                .ok_or_else(unavailable)?;
            let mut videos = Vec::with_capacity(items.len());
            for item in items {
                let video = Video::deserialize(item).map_err(|_| unavailable())?;
                if !video.valid() {
                    return Err(unavailable());
                }
                videos.push(video);
            }
            Ok(json!({"status":status, "uid":uid()?, "items":videos}))
        }
        "waiting" | "scanned" => {
            let id = value["challengeId"]
                .as_str()
                .filter(|s| valid_id(s))
                .ok_or_else(unavailable)?;
            let expires = value["expiresAt"]
                .as_u64()
                .filter(|n| (1..=4_102_444_800).contains(n))
                .ok_or_else(unavailable)?;
            let url = value["qrUrl"]
                .as_str()
                .filter(|url| {
                    url.len() <= 2048
                        && url.is_ascii()
                        && !url.bytes().any(|b| b <= b' ' || b == 127 || b == b'\\')
                        && (url.starts_with("https://passport.bilibili.com/")
                            || url.starts_with("https://account.bilibili.com/"))
                })
                .ok_or_else(unavailable)?;
            let qr = qrcode::QrCode::new(url.as_bytes())
                .map_err(|_| unavailable())?
                .render::<qrcode::render::svg::Color>()
                .min_dimensions(240, 240)
                .build();
            Ok(json!({"status":status,"challengeId":id,"expiresAt":expires,
                "qrDataUrl":format!("data:image/svg+xml;base64,{}", STANDARD.encode(qr))}))
        }
        "error" => {
            let error = match value["error"].as_str() {
                Some(
                    code @ ("bili_uid_mismatch"
                    | "bili_login_busy"
                    | "bili_login_pending"
                    | "bili_read_busy"
                    | "bili_network"
                    | "bili_material_unavailable"
                    | "bili_feed_invalid"
                    | "bili_response_invalid"
                    | "bili_storage"
                    | "bili_identity_invalid"
                    | "bili_cookie_invalid"
                    | "bili_credential_save"),
                ) => code,
                _ if matches!(op, Operation::Material { .. }) => "bili_material_unavailable",
                _ if read => "bili_read_failed",
                _ => "bili_login_failed",
            };
            Ok(json!({"status":status,"error":error}))
        }
        _ => Err(unavailable()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::auth::{
        AuthRequest, AuthenticationService, LocalAuthenticationService, PasswordCredential,
        SystemAuthClock, SystemSecureRandom,
    };

    #[test]
    fn active_challenge_projects_safe_image_and_matching_id() {
        let id = "b".repeat(32);
        let mut value = json!({"status":"waiting","challengeId":id,"expiresAt":4_100_000_000u64,
            "qrUrl":"https://account.bilibili.com/h5/account-h5/auth/scan-web?qrcode_key=secret", "cookie":"sensitive"});
        let out = project(&Operation::Status {}, value.clone()).unwrap();
        assert_eq!(out.as_object().unwrap().len(), 4);
        assert_eq!(out["challengeId"], id);
        assert!(
            out["qrDataUrl"]
                .as_str()
                .unwrap()
                .starts_with("data:image/svg+xml;base64,")
        );
        assert!(!out.to_string().contains("sensitive"));
        value["qrUrl"] = json!("https://account.bilibili.com.example/scan");
        assert!(project(&Operation::Status {}, value).is_err());
    }

    #[test]
    fn overview_projects_status_and_activity_without_challenge_or_reading_data() {
        let overview = Operation::Overview {};
        for status in [
            "idle",
            "expired",
            "cancelled",
            "reconnecting",
            "error",
            "waiting",
            "scanned",
        ] {
            let raw = json!({"status":status,"uid":"123","stage":"read","qrUrl":"secret",
                "challengeId":"secret","error":"secret","cookie":"secret","fishName":"private"});
            assert_eq!(project(&overview, raw).unwrap(), json!({"status":status}));
        }
        let authorized = json!({"status":"authorized","uid":"123"});
        assert_eq!(project(&overview, authorized.clone()).unwrap(), authorized);
        let named = json!({"status":"authorized","uid":"123","fishName":"鲸鲸"});
        assert_eq!(project(&overview, named.clone()).unwrap(), named);
        assert_eq!(project(&Operation::Status {}, named).unwrap(), authorized);
        for name in [
            json!(" "),
            json!("坏\n名"),
            json!("名".repeat(41)),
            Value::Null,
        ] {
            let raw = json!({"status":"authorized","uid":"123","fishName":name});
            assert_eq!(project(&overview, raw).unwrap(), authorized);
        }
        for stage in ["discovery", "select", "read", "summarize", "draft", "diary"] {
            let raw = json!({"status":"authorized","uid":"123","stage":stage,"records":["private"],
                "cookie":"secret","fishName":" 鲸鲸 ","profile":{"description":"private"}});
            assert_eq!(
                project(&overview, raw).unwrap(),
                json!({"status":"authorized","uid":"123","stage":stage,"fishName":"鲸鲸"})
            );
        }
        for raw in [
            json!({"status":"read","uid":"123"}),
            json!({"status":"authorized","uid":"0"}),
            json!({"status":"authorized","uid":"123","stage":"idle"}),
            json!({"status":"authorized","uid":"123","stage":null}),
        ] {
            assert!(project(&overview, raw).is_err());
        }
    }

    #[test]
    fn read_projects_only_valid_video_fields_for_verified_uid() {
        let current = Operation::Read {};
        let row = json!({"bvid":"BV1234567890","title":"示例","author":"作者",
            "url":"https://www.bilibili.com/video/BV1234567890/","cookie":"secret"});
        let mut reply = json!({"status":"read","uid":"123","items":[row], "cookie":"secret"});
        let safe = project(&current, reply.clone()).unwrap();
        assert_eq!(safe["items"][0]["title"], "示例");
        assert!(!safe.to_string().contains("secret"));
        assert!(project(&Operation::Status {}, reply.clone()).is_err());
        reply["items"][0]["url"] = json!("https://example.org/");
        assert!(project(&current, reply.clone()).is_err());
        reply["items"] = json!([]);
        assert!(project(&current, reply.clone()).is_ok());
        reply["uid"] = json!("0");
        assert!(project(&current, reply).is_err());
        assert!(project(&current, json!({"status":"authorized","uid":"123"})).is_err());
    }

    #[test]
    fn only_bilibili_content_reads_use_the_long_socket_timeout() {
        for op in ["read", "material"] {
            assert!(needs_content_timeout("bilibili-auth", &json!({"op":op})));
            assert!(!needs_content_timeout("send", &json!({"op":op})));
        }
        for op in ["status", "overview", "start", "cancel"] {
            assert!(!needs_content_timeout("bilibili-auth", &json!({"op":op})));
        }
    }

    #[test]
    fn material_projects_only_subtitles_bound_to_the_requested_part() {
        let bvid = "BV1234567890";
        let op = Operation::Material {
            bvid: bvid.into(),
            page: 2,
        };
        let url = "https://www.bilibili.com/video/BV1234567890/?p=2";
        let cue = json!({"at":0, "end":1.5, "text":"字幕", "cookie":"secret"});
        let value = json!({"status":"material","uid":"123","bvid":bvid,"page":2,"cid":"456",
                           "title":"第二部分","url":url,"language":"zh-CN","cues":[cue],"cookie":"secret"});
        let projected = project(&op, value.clone()).unwrap();
        let busy = json!({"status":"error","error":"bili_read_busy"});
        assert_eq!(project(&op, busy.clone()).unwrap(), busy);
        assert_eq!(project(&Operation::Read {}, busy.clone()).unwrap(), busy);
        assert_eq!(projected["cues"][0]["text"], "字幕");
        assert!(!projected.to_string().contains("secret"));
        assert!(project(&Operation::Read {}, value.clone()).is_err());
        for (key, wrong) in [
            ("bvid", json!("BV1234567891")),
            ("page", json!(1)),
            ("cid", json!("0")),
            ("uid", json!(123)),
            ("url", json!("https://www.bilibili.com/video/BV1234567890/")),
            ("language", json!("x".repeat(33))),
            ("cues", json!(vec![cue; 33])),
            ("cues", json!([{"at":2,"end":1,"text":"wrong"}])),
            ("cues", json!([{"at":-1,"end":1,"text":"wrong"}])),
            ("cues", json!([{"at":"1","end":2,"text":"wrong"}])),
            ("cues", json!([{"at":1,"end":2,"text":"x".repeat(301)}])),
        ] {
            let mut invalid = value.clone();
            invalid[key] = wrong;
            assert!(project(&op, invalid).is_err(), "{key}");
        }
        let mut empty = value;
        empty["cues"] = json!([]);
        empty["language"] = json!("");
        assert!(project(&op, empty).is_ok());
        assert!(project(&op, json!({"status":"idle"})).is_ok());
        assert!(project(&op, json!({"status":"authorized","uid":"123"})).is_err());
    }

    #[test]
    fn http_requires_admin_csrf_and_binds_cancel_to_a_challenge() {
        let auth = LocalAuthenticationService::new(
            PasswordCredential::create_admin(b"bili-local-test", &SystemSecureRandom).unwrap(),
            SystemAuthClock,
            SystemSecureRandom,
            false,
        );
        let mut req = AuthRequest {
            method: "POST",
            path: "/api/v1/chat/bilibili-auth",
            content_type: Some("application/json"),
            host: Some("router.test"),
            origin: Some("http://router.test"),
            cookie: None,
            csrf_token: None,
            body: br#"{"op":"overview"}"#,
        };
        let status = |request| super::super::route(request, RuntimeSource::Mock, &auth).status;
        assert_eq!(status(req), 401);
        let mut fish = AuthRequest {
            path: "/api/v1/chat/bilibili-fish",
            body: br#"{"op":"state"}"#,
            ..req
        };
        assert_eq!(status(fish), 401);
        let login = auth.handle(AuthRequest {
            path: "/api/v1/auth/login",
            body: br#"{"username":"Elysium","password":"bili-local-test"}"#,
            ..req
        });
        req.cookie = Some(login.headers[0].1.split(';').next().unwrap());
        assert_eq!(status(req), 403);
        fish.cookie = req.cookie;
        assert_eq!(status(fish), 403);
        req.csrf_token = login.body["csrfToken"].as_str();
        fish.csrf_token = req.csrf_token;
        assert_eq!(status(fish), 503);
        fish.body = br#"{"op":"state","model":{"apiKey":"injected"}}"#;
        assert_eq!(status(fish), 400);
        assert_eq!(status(req), 503);
        req.body = br#"{"op":"overview","uid":"123"}"#;
        assert_eq!(status(req), 400);
        req.body = br#"{"op":"read"}"#;
        assert_eq!(status(req), 503);
        req.body = br#"{"op":"cancel"}"#;
        assert_eq!(status(req), 400);
        req.body = br#"{"op":"cancel","challengeId":"A"}"#;
        assert_eq!(status(req), 400);
        req.body = br#"{"op":"cancel","challengeId":"0123456789abcdef0123456789abcdef"}"#;
        assert_eq!(status(req), 503);
        req.body = br#"{"op":"read","uid":"123"}"#;
        assert_eq!(status(req), 400);
        req.body = br#"{"op":"material","bvid":"BV1234567890","page":1}"#;
        assert_eq!(status(req), 503);
        for invalid in [
            br#"{"op":"material","bvid":"BV1234567890","page":0}"#.as_slice(),
            br#"{"op":"material","bvid":"BV1234567890","page":1001}"#,
            br#"{"op":"material","bvid":"BV1234567890","page":"1"}"#,
            br#"{"op":"material","bvid":"../not-video","page":1}"#,
        ] {
            req.body = invalid;
            assert_eq!(status(req), 400);
        }
    }
}
