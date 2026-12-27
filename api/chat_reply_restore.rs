use super::runtime::{Fault, Managed, Session};
use super::settings::{ReplyPreference, Settings, Store, qq_id};
use super::{TRANSACTION, storage};
use crate::provider::RuntimeSource;
use serde_json::json;
use std::io;
use std::time::Duration;

pub(super) fn ready(cfg: &Settings) -> bool {
    cfg.verified && cfg.model.valid() && !cfg.model.model.trim().is_empty()
        && cfg.rules.valid() && cfg.rules.trigger != "manual"
        && (cfg.rules.trigger != "wake-word" || cfg.rules.has_wake_word())
        && cfg.contacts.valid() && qq_id(&cfg.contacts.account_id)
        && ((cfg.rules.private_replies && !cfg.contacts.friends.trim().is_empty())
            || (cfg.rules.group_replies && !cfg.contacts.groups.trim().is_empty()))
}

pub(super) fn remember(store: &Store, cfg: &mut Settings, preference: ReplyPreference) -> Result<(), Fault> {
    if cfg.reply_preference != preference {
        store.set_reply_preference(&preference).map_err(storage)?;
        cfg.reply_preference = preference;
    }
    Ok(())
}

#[derive(Default)]
pub(super) struct Coordinator {
    sampled_legacy: bool,
}

impl Coordinator {
    pub(super) fn reconcile(&mut self, store: &Store, session: &dyn Session) -> Result<(), Fault> {
        let preference = store.reply_preference().map_err(storage);
        let mut live = match session.reply_status("reply-status", json!({"includeContactsReady":true})) {
            Err(Fault::Action(422, code, _)) if code == "unknown_action" => {
                // An upgrade can briefly pair a new gateway with a running old worker.
                // Sample that worker once for migration. Its enable action is never used.
                if matches!(preference, Ok(ReplyPreference::Enabled { .. }) | Err(_)) || self.sampled_legacy {
                    return Ok(());
                }
                let snapshot = session.reply_status("state", json!({}))?;
                self.sampled_legacy = true;
                if snapshot.connected != Some(true) {
                    return Ok(());
                }
                snapshot
            }
            result => result?,
        };
        // A durable pause must take effect even if loading the inbox settings fails.
        if matches!(preference, Ok(ReplyPreference::Paused)) && live.enabled
            && let Err(error) = session.call("pause", json!({})) {
            self.sampled_legacy = false;
            return Err(error);
        }
        // Restore the inbox without sending model credentials, enabling replies,
        // or confirming expired grants. Settings writes share the transaction gate.
        if live.contacts_ready == Some(false) && live.qq.phase == "online" && qq_id(&live.qq.account_id) {
            let contacts = store.load_settings().map_err(storage)?.contacts;
            if contacts.account_id != live.qq.account_id || !contacts.valid() {
                return Ok(());
            }
            live = session.reply_status("restore-contacts", json!({"contacts":contacts}))?;
            if live.contacts_ready != Some(true) || live.qq.account_id != contacts.account_id {
                return Ok(());
            }
        }
        let preference = preference?;
        if preference == ReplyPreference::Paused || live.qq.phase != "online" || !qq_id(&live.qq.account_id) {
            return Ok(());
        }
        let account = &live.qq.account_id;
        match &preference {
            ReplyPreference::Unset if !live.enabled => return Ok(()),
            ReplyPreference::Enabled { account_id } if account != account_id || live.enabled || !live.restore_eligible => return Ok(()),
            _ => (),
        }
        let cfg = store.load().map_err(storage)?;
        if cfg.reply_preference != preference || cfg.contacts.account_id != *account || !ready(&cfg) {
            return Ok(());
        }
        if preference == ReplyPreference::Unset {
            if let Err(error) = store.set_reply_preference(&ReplyPreference::Enabled { account_id: account.clone() }) {
                self.sampled_legacy = false;
                return Err(storage(error));
            }
        } else {
            session.reply_status("restore-enabled", json!({"accountId":account, "config":cfg.worker_config()}))?;
        }
        Ok(())
    }
}

pub(in crate::server) fn start(source: RuntimeSource) -> io::Result<()> {
    if source != RuntimeSource::Openwrt || !cfg!(target_os = "linux") {
        return Ok(());
    }
    std::thread::Builder::new().name("chat-reply-restore".into()).spawn(move || {
        let mut coordinator = Coordinator::default();
        let session = Managed(source);
        let mut delay = 2;
        loop {
            let mut exchange = || -> Result<(), Fault> {
                if !std::path::Path::new("/var/run/elysium-chat/control.sock").exists() {
                    // An intentionally stopped QQ service is normal. Keep polling at
                    // the regular interval so a later startup need not wait a minute.
                    return Ok(());
                }
                if let Some(_guard) = TRANSACTION.poll()? {
                    let store = Store::open(source).map_err(storage)?;
                    let reply_result = coordinator.reconcile(&store, &session);
                    reply_result?;
                }
                Ok(())
            };
            // Data volumes and the QQ service can arrive in either order at boot.
            // A failed restore may be retried only through the idempotent worker action.
            delay = if exchange().is_ok() { 10 } else { (delay * 2).min(60) };
            std::thread::sleep(Duration::from_secs(delay));
        }
    })?;
    Ok(())
}
