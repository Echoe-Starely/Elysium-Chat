//! Private native Chat preferences. Runtime state always comes from the active QQ session.
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::io;
use std::sync::{Mutex, OnceLock};

use crate::provider::RuntimeSource;

#[derive(Clone, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Model {
    pub provider: String,
    pub base_url: String,
    pub model: String,
}

#[derive(Clone, Copy, Default, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub(super) enum PersonaMode {
    #[default]
    Separate,
    Shared,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Persona {
    #[serde(default)]
    pub mode: PersonaMode,
    pub name: String,
    pub summary: String,
    pub voice: String,
    pub boundaries: String,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Rules {
    #[serde(default)]
    pub behavior: Behavior,
    pub trigger: String,
    pub wake_words: String,
    #[serde(default)]
    pub instructions: String,
    pub group_replies: bool,
    pub private_replies: bool,
    pub memory: bool,
    #[serde(default)]
    pub vision: bool,
    #[serde(default)]
    pub send_images: bool,
    #[serde(default)]
    pub read_videos: bool,
    #[serde(default)]
    pub web_search: bool,
    #[serde(default)]
    pub read_web_pages: bool,
    pub split_replies: bool,
    pub quiet_hours: bool,
    pub quiet_start: String,
    pub quiet_end: String,
    pub daily_limit: u64,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(default, rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Behavior {
    pub smart_group: bool,
    pub continuous_reply: bool,
    pub follow_up: bool,
    pub proactive_groups: bool,
    pub proactive_friends: bool,
    pub close_friend_qq: String,
    pub close_friend_account_id: String,
    pub close_friend_times: Vec<String>,
    pub close_friend_interval_minutes: u16,
    pub long_term_memory: bool,
    pub bot_name: String,
    pub topic_message_count: u16,
    pub proactive_minutes: u16,
    pub interject_chance: u16,
    pub interject_interval: u16,
    pub cooldown_seconds: u16,
    pub reply_delay_seconds: u16,
    pub reply_chars: u16,
    pub split_mode: String,
    pub part_chars: u16,
    pub max_parts: u16,
    pub part_interval_ms: u16,
    pub reasoning: String,
}

impl Default for Behavior {
    fn default() -> Self {
        Self {
            smart_group: false, continuous_reply: false, follow_up: false,
            proactive_groups: false, proactive_friends: false,
            close_friend_qq: String::new(), close_friend_account_id: String::new(),
            long_term_memory: false,
            close_friend_times: Vec::new(), close_friend_interval_minutes: 0, bot_name: String::new(),
            topic_message_count: 20, proactive_minutes: 30,
            interject_chance: 10, interject_interval: 180, cooldown_seconds: 0, reply_delay_seconds: 0,
            reply_chars: 4000, split_mode: "lines".into(), part_chars: 40, max_parts: 4,
            part_interval_ms: 1200, reasoning: "provider".into(),
        }
    }
}

impl Behavior {
    pub fn valid_schedule(&self) -> bool {
        let times = &self.close_friend_times;
        let minutes = self.close_friend_interval_minutes;
        ((times.is_empty() && minutes == 0) || !self.close_friend_qq.is_empty())
            && minutes <= 10_080 && (minutes == 0 || times.is_empty())
            && times.len() <= 3
            && times.iter().enumerate().all(|(i, slot)| clock(slot) && !times[..i].contains(slot))
    }

    fn valid(&self) -> bool {
        (self.close_friend_qq.is_empty() && self.close_friend_account_id.is_empty()
          || (qq_id(&self.close_friend_qq) && qq_id(&self.close_friend_account_id)))
        && text(&self.bot_name, 30)
        && self.valid_schedule()
        && (1..=100).contains(&self.topic_message_count) && (5..=1440).contains(&self.proactive_minutes)
        && self.interject_chance <= 25 && (60..=3600).contains(&self.interject_interval)
        && self.cooldown_seconds <= 3600 && self.reply_delay_seconds <= 30
        && (50..=4000).contains(&self.reply_chars) && matches!(self.split_mode.as_str(), "lines"|"strict"|"sentence")
        && (10..=200).contains(&self.part_chars) && (1..=8).contains(&self.max_parts)
        && (200..=10000).contains(&self.part_interval_ms) && matches!(self.reasoning.as_str(), "provider"|"quick"|"auto"|"deep")
    }
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Contacts {
    pub groups: String,
    pub friends: String,
    pub account_id: String,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Settings {
    #[serde(skip)]
    pub reply_preference: ReplyPreference,
    #[serde(default)]
    pub semicolon_wake_words: bool,
    pub model: Model,
    pub persona: Persona,
    pub rules: Rules,
    pub contacts: Contacts,
    #[serde(default)]
    pub api_key: String,
    #[serde(default)]
    pub verified: bool,
}

#[derive(Clone, Default, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(tag = "mode", rename_all = "camelCase", deny_unknown_fields)]
pub(super) enum ReplyPreference {
    #[default]
    Unset,
    Paused,
    Enabled { #[serde(rename = "accountId")] account_id: String },
}

pub(super) fn defaults() -> Settings {
    serde_json::from_str(include_str!("chat_defaults.json")).expect("valid native chat defaults")
}

pub(super) fn text(value: &str, limit: usize) -> bool {
    !value.contains('\0') && value.chars().count() <= limit
}

pub(super) fn qq_id(value: &str) -> bool {
    (1..=20).contains(&value.len())
        && !value.starts_with('0')
        && value.bytes().all(|b| b.is_ascii_digit())
}

pub(super) fn clock(value: &str) -> bool {
    value.len() == 5
        && value.as_bytes()[2] == b':'
        && value
            .bytes()
            .enumerate()
            .all(|(i, c)| i == 2 || c.is_ascii_digit())
        && &value[..2] < "24"
        && &value[3..] < "60"
}

impl Model {
    pub fn valid(&self) -> bool {
        let authority = self
            .base_url
            .strip_prefix("https://")
            .or_else(|| self.base_url.strip_prefix("http://"))
            .unwrap_or("")
            .split('/')
            .next()
            .unwrap_or("");
        matches!(self.provider.as_str(), "deepseek" | "custom")
            && !authority.is_empty()
            && !authority.contains('@')
            && !self.base_url.contains(['?', '#', '\\'])
            && !self
                .base_url
                .chars()
                .any(|c| c.is_control() || c.is_whitespace())
            && text(&self.base_url, 512)
            && text(&self.model, 128)
    }
}
impl Persona {
    pub fn shared(&self) -> bool {
        self.mode == PersonaMode::Shared
    }

    // Only migrate complete factory fields. Users may have written these names in their own text.
    pub fn upgrade_factory_text(&mut self) {
        if self.summary == "你是爱莉希雅，在 QQ 上和朋友聊生活，也爱听蓝色大肥鱼讲她逛到的新鲜事。" {
            self.summary = if self.shared() {
                "你平时在 QQ 上和朋友聊生活，也爱逛 B 站，把看视频时发现的趣事分享给朋友。".into()
            } else {
                defaults().persona.summary
            };
        }
        if self.boundaries == "分清自己亲历的事和朋友告诉你的事。只转述大肥鱼愿意分享的话，尊重她的私人日记。" {
            self.boundaries = if self.shared() {
                "只分享自己确实看到的内容，分清事实和感想，保留私人日记里的想法。".into()
            } else {
                defaults().persona.boundaries
            };
        }
    }

    pub fn valid(&self) -> bool {
        text(&self.name, 80)
            && (!self.shared() || (!self.name.trim().is_empty()
                && !self.name.chars().any(char::is_control)))
            && text(&self.summary, 8000)
            && [&self.voice, &self.boundaries]
                .iter()
                .all(|s| text(s, 4000))
    }
}
impl Rules {
    pub fn has_wake_word(&self) -> bool {
        self.wake_words
            .split([';', '；'])
            .any(|word| !word.trim().is_empty())
    }

    pub fn valid(&self) -> bool {
        matches!(
            self.trigger.as_str(),
            "manual" | "mention" | "wake-word" | "mention-or-wake-word" | "always"
        ) && self.behavior.valid() && text(&self.wake_words, 900)
            && text(&self.instructions, 4000)
            && self.daily_limit <= 10000
            && [&self.quiet_start, &self.quiet_end]
                .iter()
                .all(|v| clock(v) || (v.is_empty() && !self.quiet_hours))
    }
}
impl Contacts {
    pub fn valid(&self) -> bool {
        qq_id(&self.account_id)
            && [&self.groups, &self.friends]
                .iter()
                .all(|v| text(v, 16000) && v.lines().all(qq_id))
    }
    pub fn contains(&self, kind: &str, id: &str) -> bool {
        let list = match kind {
            "private" => &self.friends,
            "group" => &self.groups,
            _ => return false,
        };
        list.lines().any(|line| line == id)
    }
}
impl Settings {
    #[cfg(any(target_os = "linux", test))]
    fn upgrade_settings(mut self) -> Self {
        let words = &mut self.rules.wake_words;
        if !self.semicolon_wake_words && !words.contains([';', '；']) {
            let mut old = Vec::new();
            for line in words.lines().map(str::trim).filter(|line| !line.is_empty()) {
                if line.chars().all(|ch| matches!(ch, ',' | '，' | '、')) {
                    old.push(line);
                } else {
                    old.extend(
                        line.split([',', '，', '、'])
                            .map(str::trim)
                            .filter(|word| !word.is_empty()),
                    );
                }
            }
            if !old.is_empty() {
                *words = old.join("；");
            }
        }
        if [&self.persona.name, &self.persona.summary, &self.persona.voice, &self.persona.boundaries].iter().all(|s| s.trim().is_empty()) {
            self.persona = defaults().persona;
        }
        self.persona.upgrade_factory_text();
        self.semicolon_wake_words = true;
        self
    }
    pub fn owner_policy(&self) -> Value {
        let b = &self.rules.behavior;
        let authorized = self.rules.memory && self.contacts.account_id == b.close_friend_account_id
            && self.contacts.contains("private", &b.close_friend_qq);
        json!({"accountId":self.contacts.account_id,
               "target":if authorized { b.close_friend_qq.as_str() } else { "" },
               "archival":authorized && b.long_term_memory})
    }
    pub fn worker_config(&self) -> Value {
        let mut model = json!(self.model);
        model["apiKey"] = json!(self.api_key);
        json!({"model":model,"rules":self.rules,"persona":self.persona,"contacts":self.contacts})
    }
}

#[cfg(any(target_os = "linux", test))]
pub(super) fn migrate(mut old: Value, key: String) -> io::Result<Settings> {
    // Earlier versions accepted online/verified and contact identity from the client.
    // Keep authored content; new authority must come from an observed QQ account.
    let mut settings = defaults();
    if let Some(model) = old["model"].as_object_mut() {
        model.retain(|key, _| matches!(key.as_str(), "provider" | "baseUrl" | "model"));
        settings.model = serde_json::from_value(json!(model))?;
    }
    if !old["persona"].is_null() {
        settings.persona = serde_json::from_value(old["persona"].take())?;
    }
    if let Some(rules) = old["rules"].as_object_mut() {
        for name in ["proactive", "continuous"] {
            rules.remove(name);
        }
        settings.rules = serde_json::from_value(json!(rules))?;
    }
    settings.api_key = key;
    settings.semicolon_wake_words = false;
    Ok(settings.upgrade_settings())
}

static PREVIEW: OnceLock<Mutex<Settings>> = OnceLock::new();
static PREVIEW_REPLY: Mutex<ReplyPreference> = Mutex::new(ReplyPreference::Unset);

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_names_are_removed_only_from_untouched_factory_fields() {
        let mut cfg = defaults();
        cfg.persona.name = "小葵".into();
        cfg.persona.summary = "你是爱莉希雅，在 QQ 上和朋友聊生活，也爱听蓝色大肥鱼讲她逛到的新鲜事。".into();
        cfg.persona.boundaries = "分清自己亲历的事和朋友告诉你的事。只转述大肥鱼愿意分享的话，尊重她的私人日记。".into();
        let mut custom = cfg.clone();
        custom.persona.summary.push_str("这是我写的设定。");
        let summary = custom.persona.summary.clone();
        let updated = custom.upgrade_settings();
        assert_eq!(updated.persona.summary, summary);
        assert_eq!(updated.persona.boundaries, defaults().persona.boundaries);
        for mode in [PersonaMode::Separate, PersonaMode::Shared] {
            cfg.persona.mode = mode;
            let migrated = cfg.clone().upgrade_settings();
            let profile = &migrated.worker_config()["persona"];
            assert_eq!(profile["name"], "小葵");
            assert!(!profile.to_string().contains("大肥鱼"));
            assert!(!profile.to_string().contains("爱莉"));
            assert_eq!(profile["summary"].as_str().unwrap().contains("养鱼伙伴"), mode == PersonaMode::Separate);
        }
    }

    #[test]
    fn long_term_storage_requires_an_authorized_pair_and_explicit_consent() {
        let mut cfg = defaults();
        assert!(!cfg.rules.behavior.long_term_memory);
        cfg.rules.memory = true;
        cfg.rules.behavior.close_friend_qq = "202202".into();
        cfg.rules.behavior.close_friend_account_id = "101101".into();
        cfg.contacts.account_id = "101101".into();
        cfg.contacts.friends = "202202".into();
        assert_eq!(cfg.owner_policy()["archival"], false);
        cfg.rules.behavior.long_term_memory = true;
        let saved: Settings = serde_json::from_slice(&serde_json::to_vec(&cfg).unwrap()).unwrap();
        assert_eq!(saved.worker_config()["rules"]["behavior"]["longTermMemory"], true);
        assert_eq!(saved.owner_policy()["archival"], true);
        cfg.contacts.friends.clear();
        assert_eq!(cfg.owner_policy()["target"], "");
        assert_eq!(cfg.owner_policy()["archival"], false);
        cfg.contacts.friends = "202202".into();
        cfg.contacts.account_id = "303303".into();
        assert_eq!(cfg.owner_policy()["archival"], false);
    }

    #[test]
    fn upgrading_rules_keeps_existing_choices_and_leaves_new_participation_opt_in() {
        let mut raw = serde_json::to_value(defaults().rules).unwrap();
        raw.as_object_mut().unwrap().remove("behavior");
        raw["splitReplies"] = true.into();
        let rules: Rules = serde_json::from_value(raw.clone()).unwrap();
        assert!(rules.valid() && rules.split_replies);
        assert!(rules.behavior.close_friend_times.is_empty());
        assert_eq!(rules.behavior.close_friend_interval_minutes, 0);
        assert!(!rules.behavior.proactive_friends && !rules.behavior.proactive_groups);
        assert_eq!(rules.behavior.split_mode, "lines");
        raw["behavior"] = serde_json::json!({"continuousReply":true,"closeFriendQq":"123456"});
        let mut rules: Rules = serde_json::from_value(raw).unwrap();
        assert!(rules.behavior.continuous_reply);
        assert!(!rules.valid());
        rules.behavior.close_friend_account_id = "654321".into();
        assert!(rules.valid());
        rules.behavior.interject_chance = 26;
        assert!(!rules.valid());
    }

    #[test]
    fn main_contact_schedule_validates_and_survives_settings_round_trip() {
        let mut cfg = defaults();
        cfg.rules.behavior.close_friend_times = vec!["00:00".into(), "09:31".into(), "23:59".into()];
        assert!(!cfg.rules.valid());
        cfg.rules.behavior.close_friend_qq = "202202".into();
        cfg.rules.behavior.close_friend_account_id = "101101".into();
        assert!(cfg.rules.valid());
        let saved = serde_json::to_vec(&cfg).unwrap();
        let reopened: Settings = serde_json::from_slice(&saved).unwrap();
        assert_eq!(reopened.worker_config()["rules"]["behavior"]["closeFriendTimes"], json!(["00:00","09:31","23:59"]));
        for invalid in [
            vec!["9:00"], vec!["24:00"], vec!["09:60"], vec!["08:30", "08:30"],
            vec!["00:00", "06:00", "12:00", "18:00"],
        ] {
            cfg.rules.behavior.close_friend_times = invalid.into_iter().map(str::to_owned).collect();
            assert!(!cfg.rules.valid());
        }
    }

    #[test]
    fn main_contact_interval_is_exclusive_bounded_and_bound_to_a_recipient() {
        let mut cfg = defaults();
        cfg.rules.behavior.close_friend_interval_minutes = 1;
        assert!(!cfg.rules.valid());
        cfg.rules.behavior.close_friend_qq = "202202".into();
        cfg.rules.behavior.close_friend_account_id = "101101".into();
        for minutes in [0, 1, 180, 10_080] {
            cfg.rules.behavior.close_friend_interval_minutes = minutes;
            assert!(cfg.rules.valid());
            let reopened: Settings = serde_json::from_slice(&serde_json::to_vec(&cfg).unwrap()).unwrap();
            assert_eq!(reopened.worker_config()["rules"]["behavior"]["closeFriendIntervalMinutes"], minutes);
        }
        cfg.rules.behavior.close_friend_times = vec!["12:34".into()];
        assert!(!cfg.rules.valid());
        cfg.rules.behavior.close_friend_times.clear();
        cfg.rules.behavior.close_friend_interval_minutes = 10_081;
        assert!(!cfg.rules.valid());
        let mut raw = json!(cfg.rules);
        for invalid in [json!(-1), json!(0.5), json!("60"), Value::Null, json!(65536)] {
            raw["behavior"]["closeFriendIntervalMinutes"] = invalid;
            assert!(serde_json::from_value::<Rules>(raw.clone()).is_err());
        }
    }

    #[test]
    fn old_word_lists_are_upgraded_once_and_literal_commas_survive() {
        for (old, expected) in [
            ("爱莉,爱莉希雅", "爱莉；爱莉希雅"),
            ("，，", "，，"),
            ("爱莉；,,", "爱莉；,,"),
            ("one\ntwo", "one；two"),
            ("爱莉\n，，", "爱莉；，，"),
        ] {
            let mut cfg = defaults();
            cfg.semicolon_wake_words = false;
            cfg.rules.wake_words = old.to_owned();
            let mut saved = cfg.upgrade_settings();
            assert_eq!(saved.rules.wake_words, expected);
            saved.rules.wake_words = "literal,comma".into();
            assert_eq!(saved.upgrade_settings().rules.wake_words, "literal,comma");
        }
    }
}

pub(super) enum Store {
    Preview,
    #[cfg(target_os = "linux")]
    Disk(std::fs::File),
}
impl Store {
    pub fn open(source: RuntimeSource) -> io::Result<Self> {
        if source == RuntimeSource::Mock {
            return Ok(Self::Preview);
        }
        #[cfg(target_os = "linux")]
        {
            crate::system_update_install::chat_data_directory().map(Self::Disk)
        }
        #[cfg(not(target_os = "linux"))]
        {
            Err(io::Error::other("native storage requires Linux"))
        }
    }
    pub fn load(&self) -> io::Result<Settings> {
        let mut cfg = self.load_settings()?;
        cfg.reply_preference = self.reply_preference()?;
        Ok(cfg)
    }
    pub(super) fn load_settings(&self) -> io::Result<Settings> {
        match self {
            Self::Preview => Ok(PREVIEW
                .get_or_init(|| Mutex::new(defaults()))
                .lock()
                .map_err(|_| io::Error::other("preview storage unavailable"))?
                .clone()),
            #[cfg(target_os = "linux")]
            Self::Disk(dir) => {
                use crate::system_update_install::read_app_record;
                if let Some(bytes) = read_app_record(dir, c"settings.json", 192 * 1024)? {
                    return Ok(serde_json::from_slice::<Settings>(&bytes)?.upgrade_settings());
                }
                let old = read_app_record(dir, c"chat-state.json", 2 * 1024 * 1024)?;
                let key = String::from_utf8(
                    read_app_record(dir, c"model-api-key", 4096)?.unwrap_or_default(),
                )
                .map_err(io::Error::other)?;
                migrate(
                    serde_json::from_slice(old.as_deref().unwrap_or(b"{}"))?,
                    key,
                )
            }
        }
    }
    pub fn reply_preference(&self) -> io::Result<ReplyPreference> {
        match self {
            Self::Preview => Ok(PREVIEW_REPLY.lock().map_err(|_| io::Error::other("preview preference unavailable"))?.clone()),
            #[cfg(target_os = "linux")]
            Self::Disk(dir) => match crate::system_update_install::read_app_record(dir, c"reply-preference.json", 256)? {
                None => Ok(ReplyPreference::Unset),
                Some(raw) => Ok(serde_json::from_slice(&raw)?),
            },
        }
    }
    pub fn set_reply_preference(&self, preference: &ReplyPreference) -> io::Result<()> {
        match self {
            Self::Preview => {
                *PREVIEW_REPLY.lock().map_err(|_| io::Error::other("preview preference unavailable"))? = preference.clone();
                Ok(())
            }
            #[cfg(target_os = "linux")]
            Self::Disk(dir) => crate::system_update_install::replace_app_record(
                dir, c"reply-preference.json", c".reply-preference.incoming", &serde_json::to_vec(preference)?),
        }
    }
    pub fn forget_legacy_key(&self) -> io::Result<()> {
        #[cfg(target_os = "linux")]
        if let Self::Disk(dir) = self {
            use std::os::fd::AsRawFd;
            if unsafe { libc::unlinkat(dir.as_raw_fd(), c"model-api-key".as_ptr(), 0) } < 0 {
                let e = io::Error::last_os_error();
                if e.kind() != io::ErrorKind::NotFound { return Err(e); }
            } else {
                dir.sync_all()?;
            }
        }
        Ok(())
    }
    pub fn save(&self, settings: &Settings) -> io::Result<()> {
        match self {
            Self::Preview => {
                *PREVIEW
                    .get_or_init(|| Mutex::new(defaults()))
                    .lock()
                    .map_err(|_| io::Error::other("preview storage unavailable"))? =
                    settings.clone();
                Ok(())
            }
            #[cfg(target_os = "linux")]
            Self::Disk(dir) => crate::system_update_install::replace_app_record(
                dir,
                c"settings.json",
                c".settings.incoming",
                &serde_json::to_vec(settings)?,
            ),
        }
    }
}
