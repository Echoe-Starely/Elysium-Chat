use super::{Contacts, Fault, Managed, fail, parse, qq_id, text};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Deserialize, Serialize)]
#[serde(
    tag = "op",
    rename_all = "kebab-case",
    rename_all_fields = "camelCase",
    deny_unknown_fields
)]
enum Operation {
    Pending {
        account_id: String,
    },
    Resolve {
        account_id: String,
        id: String,
        approve: bool,
    },
    GroupCard {
        account_id: String,
        group_id: String,
    },
    Members {
        account_id: String,
        group_id: String,
        query: String,
        offset: u32,
    },
    History {
        account_id: String,
        kind: String,
        target_id: String,
        person_id: String,
        query: String,
        offset: u32,
    },
    Clear {
        account_id: String,
        confirm_account: String,
        scope: String,
        kind: Option<String>,
        target_id: Option<String>,
    },
}

impl Operation {
    fn validate(&self, grants: &Contacts) -> Result<(), Fault> {
        let allowed = |account: &str, kind: &str, target: &str| {
            if account != grants.account_id || !grants.contains(kind, target) {
                Err(fail(
                    403,
                    "target_not_allowed",
                    "请先为这个账号授权要读取的会话。",
                ))
            } else {
                Ok(())
            }
        };
        let (account, valid) = match self {
            Self::Pending { account_id } => (account_id, true),
            Self::Resolve { account_id, id, .. } => (
                account_id,
                id.len() == 32
                    && id
                        .bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
            ),
            Self::GroupCard {
                account_id,
                group_id,
            } => (account_id, qq_id(group_id)),
            Self::Members {
                account_id,
                group_id,
                query,
                offset,
            } => {
                allowed(account_id, "group", group_id)?;
                (
                    account_id,
                    qq_id(group_id) && text(query, 128) && *offset <= 10000,
                )
            }
            Self::History {
                account_id,
                kind,
                target_id,
                person_id,
                query,
                offset,
            } => {
                allowed(account_id, kind, target_id)?;
                (
                    account_id,
                    qq_id(target_id)
                        && (person_id.is_empty() || qq_id(person_id))
                        && text(query, 128)
                        && *offset <= 10000,
                )
            }
            Self::Clear {
                account_id,
                confirm_account,
                scope,
                kind,
                target_id,
            } => {
                let valid_scope = match (scope.as_str(), kind.as_deref(), target_id.as_deref()) {
                    ("account", None, None) => true,
                    ("session", Some(kind), Some(target)) => {
                        allowed(account_id, kind, target)?;
                        qq_id(target)
                    }
                    _ => false,
                };
                (account_id, account_id == confirm_account && valid_scope)
            }
        };
        if qq_id(account) && valid {
            Ok(())
        } else {
            Err(Fault::bad())
        }
    }
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Application {
    id: String,
    kind: String,
    user_id: String,
    group_id: String,
    comment: String,
    status: String,
}
#[derive(Serialize, Deserialize)]
struct Inbox {
    items: Vec<Application>,
}
#[derive(Serialize, Deserialize)]
struct Member {
    id: String,
    nickname: String,
    card: String,
    role: String,
}
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct HistoryItem {
    source_session: String,
    message_id: String,
    person_id: String,
    display_name: String,
    direction: String,
    time: i64,
    text: String,
    truncated: bool,
}
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Page<T> {
    items: Vec<T>,
    total: usize,
    offset: usize,
    next_offset: Option<usize>,
}
#[derive(Deserialize)]
struct Card {
    id: String,
    url: String,
}
#[derive(Deserialize, Serialize)]
struct Cleared {
    removed: usize,
}

pub(super) fn route(body: Value, grants: &Contacts, session: &Managed) -> Result<Value, Fault> {
    let op: Operation = parse(body)?;
    op.validate(grants)?;
    let request = json!(&op);
    Ok(match op {
        Operation::Pending { .. } | Operation::Resolve { .. } => {
            json!(session.request::<Inbox>("social", request)?)
        }
        Operation::Members { .. } => {
            #[derive(Serialize, Deserialize)]
            struct MemberPage {
                #[serde(flatten)]
                page: Page<Member>,
                partial: bool,
                version: String,
            }
            json!(session.request::<MemberPage>("social", request)?)
        }
        Operation::History { .. } => {
            json!(session.request::<Page<HistoryItem>>("social", request)?)
        }
        Operation::Clear { .. } => json!(session.request::<Cleared>("social", request)?),
        Operation::GroupCard { group_id, .. } => {
            let card = session.request::<Card>("social", request)?;
            if card.id != group_id
                || card.url.len() > 2048
                || ![
                    "https://qm.qq.com/",
                    "https://jq.qq.com/",
                    "https://qun.qq.com/",
                    "mqqapi://card/show_pslcard?",
                ]
                .iter()
                .any(|scheme| card.url.starts_with(scheme))
            {
                return Err(Fault::service());
            }
            let qr = qrcode::QrCode::new(card.url.as_bytes())
                .map_err(|_| Fault::service())?
                .render::<qrcode::render::svg::Color>()
                .min_dimensions(240, 240)
                .build();
            json!({"id":group_id,"qr":format!("data:image/svg+xml;base64,{}", STANDARD.encode(qr))})
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn valid(value: Value) -> bool {
        let grants = Contacts {
            account_id: "10000".into(),
            groups: "30000".into(),
            friends: "20000".into(),
        };
        parse::<Operation>(value)
            .and_then(|op| op.validate(&grants))
            .is_ok()
    }

    #[test]
    fn social_actions_require_matching_grants_and_typed_confirmation() {
        assert!(valid(
            json!({"op":"members","accountId":"10000","groupId":"30000","query":"","offset":0})
        ));
        assert!(!valid(
            json!({"op":"members","accountId":"10001","groupId":"30000","query":"","offset":0})
        ));
        assert!(!valid(
            json!({"op":"members","accountId":"10000","groupId":"20000","query":"","offset":0})
        ));
        assert!(!valid(
            json!({"op":"history","accountId":"10000","kind":"private","targetId":"30000","query":"","offset":0,"personId":""})
        ));
        assert!(valid(
            json!({"op":"clear","scope":"account","accountId":"10000","confirmAccount":"10000"})
        ));
        assert!(!valid(
            json!({"op":"clear","scope":"account","accountId":"10000","confirmAccount":"10001"})
        ));
        assert!(!valid(
            json!({"op":"clear","scope":"account","accountId":"10000","confirmAccount":"10000","kind":"private","targetId":"20000"})
        ));
        assert!(!valid(
            json!({"op":"resolve","accountId":"10000","id":"0".repeat(32),"approve":true,"flag":"forged"})
        ));
        assert!(valid(
            json!({"op":"group-card","accountId":"10000","groupId":"88888"})
        ));
    }

    #[test]
    fn only_public_request_fields_are_exposed() {
        let inbox: Inbox = serde_json::from_value(
            json!({"items":[{"id":"0".repeat(32),"kind":"friend","userId":"90000",
            "groupId":"","comment":"","status":"pending","flag":"opaque"}]}),
        )
        .unwrap();
        assert!(json!(inbox)["items"][0].get("flag").is_none());
    }
}
