use super::{Fault, Managed, Store, fail, qq_id, storage};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Preferences {
    enabled: bool,
    interval_minutes: u16,
    interests: String,
    owner_uid: String,
    auto_comment: bool,
    auto_share: bool,
    auto_mention: bool,
}

impl Preferences {
    fn valid(&self) -> bool {
        (10..=1440).contains(&self.interval_minutes)
            && self.interests.chars().count() <= 500
            && (self.owner_uid.is_empty() || qq_id(&self.owner_uid))
            && (!self.auto_mention || !self.owner_uid.is_empty())
    }
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Entry {
    id: String,
    url: String,
    title: String,
    summary: String,
    interested: bool,
    watched_at: u64,
    comment: String,
    share: String,
    mention: String,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct State {
    settings: Preferences,
    running: bool,
    entries: Vec<Entry>,
    last_error: String,
    next_at: Option<u64>,
}

fn valid_id(s: &str) -> bool {
    s.len() == 32 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn valid_url(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 2048
        && (s.starts_with("https://") || s.starts_with("http://"))
        && !s
            .chars()
            .any(|c| c.is_whitespace() || c.is_control() || c == '\\')
}

fn valid_request(raw: &Value) -> bool {
    let Some(fields) = raw.as_object() else {
        return false;
    };
    if raw["platform"] != "bilibili" || !raw["accountId"].as_str().is_some_and(qq_id) {
        return false;
    }
    match raw["op"].as_str() {
        Some("fishStatus" | "fishDiscover") => fields.len() == 3,
        Some("fishConfigure") => {
            fields.len() == 4
                && serde_json::from_value::<Preferences>(raw["settings"].clone())
                    .is_ok_and(|p| p.valid())
        }
        Some("fishWatch") => fields.len() == 4 && raw["url"].as_str().is_some_and(valid_url),
        Some("fishComment" | "fishShare" | "fishMention") => {
            fields.len() == 4 && raw["entryId"].as_str().is_some_and(valid_id)
        }
        _ => false,
    }
}

pub(super) fn handles(body: &Value) -> bool {
    body["platform"] == "bilibili" && body["op"].as_str().is_some_and(|s| s.starts_with("fish"))
}

fn attach_model(data: &mut Value, store: &Store) -> Result<(), Fault> {
    let cfg = store.load().map_err(storage)?;
    if cfg.verified && cfg.model.valid() && !cfg.model.model.trim().is_empty() {
        let config = cfg.worker_config();
        data["model"] = config["model"].clone();
        data["persona"] = config["persona"].clone();
    }
    Ok(())
}

pub(super) fn dispatch(mut data: Value, store: &Store, session: &Managed) -> Result<Value, Fault> {
    if !valid_request(&data) {
        return Err(Fault::bad());
    }
    if matches!(data["op"].as_str(), Some("fishWatch" | "fishDiscover"))
        || (data["op"] == "fishConfigure" && data["settings"]["enabled"] == true)
    {
        attach_model(&mut data, store)?;
        if data.get("model").is_none() {
            return Err(fail(
                409,
                "model_unverified",
                "请先保存并验证用于看视频的 Chat 模型。",
            ));
        }
    }
    let public: State = session.request("fish", data)?;
    if !public.settings.valid()
        || public.entries.len() > 20
        || public.last_error.chars().count() > 360
        || public.entries.iter().any(|e| {
            !valid_id(&e.id)
                || !e.url.starts_with("https://www.bilibili.com/video/BV")
                || !valid_url(&e.url)
                || e.title.chars().count() > 240
                || e.summary.chars().count() > 800
                || [&e.comment, &e.share, &e.mention]
                    .iter()
                    .any(|s| !matches!(s.as_str(), "" | "sending" | "sent" | "unknown" | "failed"))
        })
    {
        return Err(fail(502, "bili_activity", "无法读取 B 站活动记录。"));
    }
    Ok(json!(public))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn administrative_operations_cannot_supply_models_or_issue_timer_ticks() {
        for op in ["fishStatus", "fishDiscover"] {
            let mut r = json!({"op":op,"platform":"bilibili","accountId":"1234"});
            assert!(valid_request(&r));
            r["model"] = json!({"apiKey":"client-supplied"});
            assert!(!valid_request(&r));
        }
        assert!(!valid_request(
            &json!({"op":"fishTick","platform":"bilibili","accountId":"1234"})
        ));
        let mut r = json!({"op":"fishConfigure","platform":"bilibili","accountId":"1234","settings":{
            "enabled":true,"intervalMinutes":30,"interests":"动物","ownerUid":"123","autoComment":false,"autoShare":true,"autoMention":true}});
        assert!(valid_request(&r));
        r["settings"]["ownerUid"] = json!("");
        assert!(!valid_request(&r));
    }
}
