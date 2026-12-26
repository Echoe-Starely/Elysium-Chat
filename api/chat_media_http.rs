//! QQ media crosses the private worker socket as bounded raster data. The browser
//! receives only account- and conversation-scoped local resources.
use super::{Contacts, Fault, Response, Session, Store, fail, qq_id, storage};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::json;

const MAX_IMAGE: usize = 4 * 1024 * 1024;
const MAX_BASE64: usize = 4 * MAX_IMAGE.div_ceil(3);
pub(super) const MAX_REQUEST: usize = MAX_BASE64 + 64 * 1024;

pub(super) fn media_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn optional_id<'de, D: Deserializer<'de>>(de: D) -> Result<Option<String>, D::Error> {
    Ok(Option::<String>::deserialize(de)?.filter(|id| media_id(id)))
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "lowercase")]
pub(super) enum MessageSegment {
    Text {
        text: String,
    },
    Face {
        id: String,
        #[serde(flatten)]
        media: MediaReference,
    },
    Image(MediaReference),
    Sticker(MediaReference),
    Video(MediaReference),
}

// Keep the stored text fallback readable when an older or newer worker has
// recorded a segment that this console does not support.
pub(super) fn segments<'de, D: Deserializer<'de>>(de: D) -> Result<Vec<MessageSegment>, D::Error> {
    let parts = Option::<Vec<serde_json::Value>>::deserialize(de)?.unwrap_or_default();
    Ok(parts
        .into_iter()
        .filter_map(|part| {
            let segment = serde_json::from_value(part).ok()?;
            if let MessageSegment::Face { id, .. } = &segment
                && (id.is_empty() || id.len() > 10 || !id.bytes().all(|b| b.is_ascii_digit()))
            {
                return None;
            }
            Some(segment)
        })
        .collect())
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct MediaReference {
    #[serde(
        default,
        deserialize_with = "optional_id",
        skip_serializing_if = "Option::is_none"
    )]
    media_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    label: Option<String>,
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "lowercase", deny_unknown_fields)]
pub(super) enum Attachment {
    Face { id: String },
    Library { id: String },
    Image(ImageSource),
    Sticker(ImageSource),
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct ImageSource {
    #[serde(skip_serializing_if = "Option::is_none")]
    media_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    data_url: Option<String>,
}

fn raster(mime: &str, encoded: &str) -> Option<Vec<u8>> {
    if encoded.len() > MAX_BASE64 {
        return None;
    }
    let bytes = STANDARD.decode(encoded).ok()?;
    if bytes.len() > MAX_IMAGE {
        return None;
    }
    let valid = match mime {
        "image/png" => {
            bytes.starts_with(b"\x89PNG\r\n\x1a\n")
                && bytes.get(12..16) == Some(b"IHDR")
                && bytes.len() >= 33
        }
        "image/gif" => {
            (bytes.starts_with(b"GIF87a") || bytes.starts_with(b"GIF89a")) && bytes.len() >= 14
        }
        "image/webp" => {
            bytes.starts_with(b"RIFF")
                && bytes.get(8..12) == Some(b"WEBP")
                && matches!(bytes.get(12..16), Some(b"VP8 " | b"VP8L" | b"VP8X"))
                && bytes.len() >= 26
        }
        "image/jpeg" => bytes.starts_with(b"\xff\xd8\xff") && bytes.len() >= 4,
        _ => false,
    };
    valid.then_some(bytes)
}

pub(super) fn valid_upload(data: &str) -> bool {
    data.strip_prefix("data:")
        .and_then(|s| s.split_once(";base64,"))
        .is_some_and(|(mime, value)| raster(mime, value).is_some())
}

impl Attachment {
    pub(super) fn valid(&self) -> bool {
        match self {
            Self::Library { id } => media_id(id),
            Self::Face { id } => {
                !id.is_empty()
                    && id.len() <= 5
                    && (id == "0" || !id.starts_with('0'))
                    && id.bytes().all(|b| b.is_ascii_digit())
            }
            Self::Image(image) | Self::Sticker(image) => match (&image.media_id, &image.data_url) {
                (Some(id), None) => media_id(id),
                (None, Some(data)) => valid_upload(data),
                _ => false,
            },
        }
    }
}

#[derive(Deserialize)]
pub(super) struct ImageData {
    mime: String,
    base64: String,
}
impl ImageData {
    fn response(self) -> Result<Response, Fault> {
        let body = raster(&self.mime, &self.base64).ok_or_else(Fault::service)?;
        Ok(Response {
            status: 200,
            reason: "OK",
            body,
            headers: vec![
                ("Content-Type".into(), self.mime),
                ("Cache-Control".into(), "private, no-store".into()),
            ],
        })
    }
}

pub(super) fn read(path: &str, store: &Store, session: &dyn Session) -> Result<Response, Fault> {
    let mut parts = path.split('/');
    let (Some(account), Some(kind), Some(target), Some(id), None) = (
        parts.next(),
        parts.next(),
        parts.next(),
        parts.next(),
        parts.next(),
    ) else {
        return Err(Fault::bad());
    };
    if !qq_id(account) || !matches!(kind, "private" | "group") || !qq_id(target) || !media_id(id) {
        return Err(Fault::bad());
    }
    let authorize = |contacts: &Contacts| {
        if account == contacts.account_id && contacts.contains(kind, target) {
            Ok(())
        } else {
            Err(fail(
                403,
                "media_forbidden",
                "当前账号或会话未授权读取此媒体。",
            ))
        }
    };
    authorize(&store.load().map_err(storage)?.contacts)?;
    // A read must never push a saved grant list back into the worker. The worker
    // checks the live QQ identity and resolves the media ID for this exact tuple.
    let image =
        session.media(json!({"accountId":account,"kind":kind,"targetId":target,"mediaId":id}))?;
    authorize(&store.load().map_err(storage)?.contacts)?;
    image.response()
}

#[cfg(test)]
mod tests {
    use super::*;

    const GIF: &str = "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
    const ID: &str = "abcdef0123456789abcdef0123456789";

    #[test]
    fn raster_payloads_match_their_declared_type_and_limit() {
        assert!(raster("image/gif", GIF).is_some());
        assert!(raster("image/png", GIF).is_none());
        assert!(raster("image/svg+xml", &STANDARD.encode("<svg/>")).is_none());
        assert!(raster("image/gif", &"!".repeat(GIF.len())).is_none());
        let mut bytes = STANDARD.decode(GIF).unwrap();
        bytes.resize(MAX_IMAGE, 0);
        assert!(raster("image/gif", &STANDARD.encode(&bytes)).is_some());
        bytes.push(0);
        assert!(raster("image/gif", &STANDARD.encode(&bytes)).is_none());
    }

    #[test]
    fn attachments_accept_exactly_one_valid_source_and_never_forward_unknown_fields() {
        let valid = |v| serde_json::from_value::<Attachment>(v).is_ok_and(|a| a.valid());
        assert!(valid(json!({"type":"sticker","mediaId":ID})));
        assert!(valid(
            json!({"type":"image","dataUrl":format!("data:image/gif;base64,{GIF}")})
        ));
        assert!(valid(json!({"type":"face","id":"0"})));
        assert!(!valid(
            json!({"type":"image","mediaId":ID,"dataUrl":format!("data:image/gif;base64,{GIF}")})
        ));
        assert!(!valid(
            json!({"type":"image","mediaId":ID,"url":"elsewhere"})
        ));
        assert!(!valid(json!({"type":"image","dataUrl":"file:///photo"})));
        assert!(!valid(json!({"type":"sticker","mediaId":"../photo"})));
        assert!(!valid(json!({"type":"face","id":"001"})));
        assert!(!valid(json!({"type":"face","id":"123456"})));
    }

    #[test]
    fn segments_expose_the_browser_contract_only() {
        #[derive(Deserialize, Serialize)]
        struct History {
            #[serde(deserialize_with = "segments")]
            parts: Vec<MessageSegment>,
        }
        let mixed: History = serde_json::from_value(json!({"parts":[{"type":"future-format"},{"type":"face","id":"invalid"},{"type":"text","text":"保留文本"}]})).unwrap();
        assert_eq!(
            json!(mixed)["parts"],
            json!([{"type":"text","text":"保留文本"}])
        );
        let part =
            json!({"type":"face","id":"14","label":"微笑","mediaId":ID,"source":"sensitive"});
        let parsed: MessageSegment = serde_json::from_value(part).unwrap();
        assert_eq!(
            json!(parsed),
            json!({"type":"face","id":"14","label":"微笑","mediaId":ID})
        );
        let parsed: MessageSegment = serde_json::from_value(
            json!({"type":"image","label":"照片","mediaId":"https://example.invalid"}),
        )
        .unwrap();
        assert_eq!(json!(parsed), json!({"type":"image","label":"照片"}));
    }
}
