//! Route two bounded projections between the isolated workers. Neither worker
//! needs access to the other one's database, credentials or control socket.
use super::{
    Settings,
    bili_fish::valid_date,
    bilibili::{valid_bvid, valid_id, valid_text},
    qq_id,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Owner {
    account_id: String,
    target_id: String,
    name: String,
}

impl Owner {
    fn from_settings(cfg: &Settings) -> Option<Self> {
        let account = &cfg.contacts.account_id;
        let rules = &cfg.rules.behavior;
        let target = &rules.close_friend_qq;
        (cfg.persona.shared()
            && cfg.rules.memory
            && qq_id(account)
            && qq_id(target)
            && account != target
            && account == &rules.close_friend_account_id
            && cfg.contacts.contains("private", target))
        .then(|| Self {
            account_id: account.clone(),
            target_id: target.clone(),
            name: cfg.persona.name.trim().to_owned(),
        })
    }

    fn scope(&self) -> String {
        let mut hash = Sha256::new();
        hash.update(format!(
            "reading/v1/{}/{}/{}",
            self.account_id, self.target_id, self.name
        ));
        format!("{:x}", hash.finalize())
    }
}

pub(super) fn matches_owner(cfg: &Settings, scope: &str) -> bool {
    Owner::from_settings(cfg).is_some_and(|owner| owner.scope() == scope)
}

fn valid_topic(s: &str) -> bool {
    valid_text(s, 16)
        && s.trim() == s
        && s.chars().all(|c| {
            c.is_ascii_alphanumeric()
                || matches!(c, '\u{3400}'..='\u{9fff}' | ' ' | '+' | '#' | '-')
        })
}

pub(super) fn attach(
    request: &mut Value,
    cfg: &Settings,
    topics: impl FnOnce(Value) -> Option<Vec<String>>,
) {
    if !matches!(request["op"].as_str(), Some("run" | "tick")) {
        return;
    }
    let Some(owner) = Owner::from_settings(cfg) else {
        return;
    };
    request["readingScope"] = json!(owner.scope());
    if request.get("bvid").is_none()
        && let Some(words) = topics(json!(owner))
        && (1..=6).contains(&words.len())
        && words.iter().all(|s| valid_topic(s))
    {
        request["ownerTopics"] = json!(words);
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Reading {
    bvid: String,
    title: String,
    detail: String,
    at: u64,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Today {
    date: String,
    videos: Vec<Reading>,
}

impl Today {
    fn checked(self) -> Option<Self> {
        (valid_date(&self.date)
            && self.videos.len() <= 36
            && self.videos.iter().all(|v| {
                valid_bvid(&v.bvid)
                    && valid_text(&v.title, 240)
                    && valid_text(&v.detail, 300)
                    && v.at > 0
            }))
        .then_some(self)
    }
}

#[cfg(target_os = "linux")]
pub(super) fn start(source: crate::provider::RuntimeSource) -> std::io::Result<()> {
    use super::{Managed, Store, runtime::exchange_body};
    use std::time::Duration;

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Request {
        token: String,
        owner: Owner,
    }

    // Wait on the QQ socket, without holding a transaction or delaying the
    // scheduler. No QQ text or arbitrary operation is forwarded to Bilibili.
    std::thread::Builder::new()
        .name("chat-reading-recall".into())
        .spawn(move || {
            let session = Managed(source);
            loop {
                let request = session.request::<Option<Request>>("reading-wait", json!({}));
                let request = match request {
                    Ok(Some(r)) if valid_id(&r.token) => r,
                    Ok(None) => continue,
                    _ => {
                        std::thread::sleep(Duration::from_secs(2));
                        continue;
                    }
                };
                let current = || {
                    Store::open(source)
                        .and_then(|s| s.load_settings())
                        .ok()
                        .and_then(|cfg| Owner::from_settings(&cfg))
                };
                let reading = (|| {
                    if current()? != request.owner {
                        return None;
                    }
                    let today: Today = exchange_body(
                        std::path::Path::new("/var/run/elysium-bili/control.sock"),
                        10005,
                        "bilibili-fish",
                        json!({"op":"recall","scope":request.owner.scope()}),
                    )
                    .ok()?;
                    if current()? != request.owner {
                        return None;
                    }
                    today.checked()
                })();
                let _ = session.request::<Value>(
                    "reading-result",
                    json!({
                        "token":request.token, "reading":reading
                    }),
                );
            }
        })?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn owner_topics_are_scoped_to_the_bound_main_account_and_only_automatic_choices() {
        let mut cfg = super::super::settings::defaults();
        cfg.contacts.account_id = "101101".into();
        cfg.contacts.friends = "202202".into();
        cfg.rules.behavior.close_friend_qq = "202202".into();
        cfg.rules.behavior.close_friend_account_id = "101101".into();
        cfg.rules.memory = true;
        let mut task = json!({"op":"tick"});
        attach(&mut task, &cfg, |_| panic!("separate"));
        assert_eq!(task, json!({"op":"tick"}));
        cfg.persona.mode = super::super::settings::PersonaMode::Shared;
        attach(&mut task, &cfg, |p| {
            assert_eq!(p["targetId"], "202202");
            Some(vec!["黑洞".into()])
        });
        assert_eq!(task["ownerTopics"], json!(["黑洞"]));
        let scope = task["readingScope"].as_str().unwrap();
        assert_eq!(scope.len(), 64);
        assert!(task.get("targetId").is_none());
        let mut fixed = json!({"op":"run","bvid":"BV1234567890"});
        attach(&mut fixed, &cfg, |_| panic!("fixed"));
        assert_eq!(fixed["readingScope"], scope);
        let mut invalid = json!({"op":"run"});
        attach(&mut invalid, &cfg, |_| Some(vec!["http://test".into()]));
        assert!(invalid.get("ownerTopics").is_none());
        cfg.rules.memory = false;
        assert!(Owner::from_settings(&cfg).is_none());
        cfg.rules.memory = true;
        cfg.contacts.friends.clear();
        assert!(Owner::from_settings(&cfg).is_none());
        cfg.contacts.friends = "303303".into();
        cfg.rules.behavior.close_friend_qq = "303303".into();
        assert_ne!(Owner::from_settings(&cfg).unwrap().scope(), scope);
        cfg.rules.behavior.close_friend_account_id = "999999".into();
        assert!(Owner::from_settings(&cfg).is_none());
    }

    #[test]
    fn recall_accepts_only_a_date_and_verified_video_fields() {
        let mut v = json!({"date":"2026-12-27","videos":[{
            "bvid":"BV0000000001","title":"天文","detail":"黑洞","at":1798376812
        }]});
        assert!(
            serde_json::from_value::<Today>(v.clone())
                .unwrap()
                .checked()
                .is_some()
        );
        v["videos"][0]["thought"] = json!("private");
        assert!(serde_json::from_value::<Today>(v.clone()).is_err());
        v["videos"][0].as_object_mut().unwrap().remove("thought");
        v["videos"][0]["bvid"] = json!("bad");
        assert!(
            serde_json::from_value::<Today>(v)
                .unwrap()
                .checked()
                .is_none()
        );
    }
}
