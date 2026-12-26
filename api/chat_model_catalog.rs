use super::{Fault, Model, fail};
use serde::Deserialize;
use std::{
    collections::HashSet,
    io::{Read, Write},
    process::{Command, Stdio},
};

const BODY_LIMIT: usize = 1024 * 1024;
const STATUS_BYTES: usize = 4; // curl appends a newline and three status digits.

fn endpoint(model: &Model) -> Result<String, Fault> {
    if !model.valid() {
        return Err(Fault::bad());
    }
    let (scheme, rest) = model.base_url.split_once("://").ok_or_else(Fault::bad)?;
    let (authority, path) = rest.split_once('/').unwrap_or((rest, ""));
    let path = format!("/{}", path.trim_end_matches('/'));
    let prefix = path.strip_suffix("/chat/completions").unwrap_or(&path);
    Ok(format!(
        "{scheme}://{authority}{}/models",
        prefix.trim_end_matches('/')
    ))
}

fn provider_error(status: u16) -> Fault {
    match status {
        300..=399 => fail(
            422,
            "model_redirect",
            "模型服务要求跳转。请填写服务商提供的最终 API 地址。",
        ),
        401 | 403 => fail(
            422,
            "model_auth",
            "模型服务拒绝访问，请检查 API 密钥及其读取模型列表的权限。",
        ),
        402 => fail(422, "model_quota", "请检查模型账户的余额和可用额度。"),
        404 | 405 => fail(
            422,
            "model_catalog_unsupported",
            "服务未提供模型列表，请核对服务商的兼容 API 地址后刷新。",
        ),
        429 => fail(429, "model_rate_limited", "模型服务已限流，请稍后重试。"),
        400..=499 => fail(
            422,
            "model_catalog_refused",
            "模型服务拒绝了列表请求，请核对服务地址和账户设置。",
        ),
        _ => fail(
            502,
            "model_upstream",
            "模型服务暂时无法提供列表，请稍后重试。",
        ),
    }
}

fn transport_error(code: Option<i32>) -> Fault {
    match code {
        Some(3) => fail(422, "model_url", "请检查模型服务地址。"),
        Some(28) => fail(
            504,
            "model_timeout",
            "模型服务请求超时，请检查设备网络后重试。",
        ),
        Some(35 | 51 | 60 | 77) => fail(
            502,
            "model_tls",
            "无法建立可信的 HTTPS 连接，请检查模型服务证书和系统时间。",
        ),
        Some(63) => fail(
            502,
            "model_catalog_too_large",
            "模型服务返回的内容超过设备读取上限。",
        ),
        _ => fail(
            502,
            "model_network",
            "无法连接模型服务，请检查 API 地址和设备网络。",
        ),
    }
}

fn curl() -> Command {
    #[cfg(windows)]
    let executable = std::path::PathBuf::from(
        std::env::var_os("SystemRoot").unwrap_or_else(|| r"C:\Windows".into()),
    )
    .join("System32/curl.exe");
    #[cfg(not(windows))]
    let executable = "/usr/bin/curl";
    let mut command = Command::new(executable);
    command.env_clear();
    #[cfg(windows)]
    if let Some(root) = std::env::var_os("SystemRoot") {
        command.env("SystemRoot", root);
    }
    command
}

#[derive(Deserialize)]
struct Catalog {
    data: Vec<Entry>,
}

#[derive(Deserialize)]
struct Entry {
    id: String,
}

fn parse_body(bytes: &[u8], key: &str) -> Result<Vec<String>, Fault> {
    let catalog: Catalog = serde_json::from_slice(bytes).map_err(|_| {
        fail(
            502,
            "model_catalog_format",
            "服务返回的模型列表格式无效，请核对兼容 API 地址后刷新。",
        )
    })?;
    let mut seen = HashSet::new();
    let mut models = Vec::new();
    for entry in catalog.data {
        let id = entry.id;
        if !id.is_empty()
            && id.trim() == id
            && id.chars().count() <= 128
            && !id.chars().any(char::is_control)
            && (key.is_empty() || !id.contains(key))
            && seen.insert(id.clone())
        {
            models.push(id);
        }
    }
    if models.is_empty() {
        return Err(fail(
            422,
            "model_catalog_empty",
            "此账户没有可选择的模型，请检查密钥的模型访问权限后刷新。",
        ));
    }
    Ok(models)
}

pub(super) fn list(model: &Model, key: &str) -> Result<Vec<String>, Fault> {
    parse_body(&get(&endpoint(model)?, key)?, key)
}

#[derive(Deserialize, serde::Serialize)]
struct BalanceLine {
    currency: String,
    total_balance: String,
    granted_balance: String,
    topped_up_balance: String,
}

#[derive(Deserialize, serde::Serialize)]
pub(super) struct Balance {
    is_available: bool,
    balance_infos: Vec<BalanceLine>,
}

fn parse_balance(body: &[u8]) -> Result<Balance, Fault> {
    let invalid = || fail(502, "balance_format", "服务返回的余额格式无效。");
    let value: Balance = serde_json::from_slice(body).map_err(|_| invalid())?;
    let amount = |s: &str| {
        let n = s.strip_prefix('-').unwrap_or(s);
        let (whole, fraction) = n.split_once('.').unwrap_or((n, "0"));
        s.len() <= 32
            && !whole.is_empty()
            && !fraction.is_empty()
            && whole
                .bytes()
                .chain(fraction.bytes())
                .all(|b| b.is_ascii_digit())
    };
    if value.balance_infos.len() > 8
        || value.balance_infos.iter().any(|line| {
            !matches!(line.currency.as_str(), "CNY" | "USD")
                || ![
                    &line.total_balance,
                    &line.granted_balance,
                    &line.topped_up_balance,
                ]
                .into_iter()
                .all(|s| amount(s))
        })
    {
        return Err(invalid());
    }
    Ok(value)
}

pub(super) fn balance(model: &Model, key: &str) -> Result<Balance, Fault> {
    let url = model.base_url.trim_end_matches('/');
    if model.provider != "deepseek"
        || !["https://api.deepseek.com", "https://api.deepseek.com:443"]
            .iter()
            .any(|origin| {
                url.strip_prefix(origin).is_some_and(|path| {
                    matches!(
                        path,
                        "" | "/v1" | "/chat/completions" | "/v1/chat/completions"
                    )
                })
            })
    {
        return Err(fail(
            422,
            "balance_provider",
            "余额查询适用于 DeepSeek 官方账户。",
        ));
    }
    if key.is_empty() {
        return Err(fail(422, "model_key_required", "请先保存 API 密钥。"));
    }
    parse_balance(&get("https://api.deepseek.com/user/balance", key)?)
}

fn get(url: &str, key: &str) -> Result<Vec<u8>, Fault> {
    request(url, key, None)
}

pub(super) fn verify(model: &Model, key: &str) -> Result<(), Fault> {
    let models_url = endpoint(model)?;
    let prefix = models_url.strip_suffix("/models").ok_or_else(Fault::bad)?;
    let payload = serde_json::json!({
        "model": model.model, "messages": [{"role":"user","content":"ping"}], "stream": false
    }).to_string();
    let bytes = request(&format!("{prefix}/chat/completions"), key, Some(&payload))?;
    let reply = serde_json::from_slice::<serde_json::Value>(&bytes)
        .map_err(|_| fail(502, "model_response", "模型返回了无法读取的聊天响应。"))?;
    let message = &reply["choices"][0]["message"];
    if !message["content"].as_str().is_some_and(|s| !s.trim().is_empty())
        || message.get("tool_calls").is_some_and(|calls| !calls.is_null() && !calls.as_array().is_some_and(Vec::is_empty)) {
        return Err(fail(502, "model_response", "模型未返回可读取的对话文本。"));
    }
    Ok(())
}

fn request(url: &str, key: &str, payload: Option<&str>) -> Result<Vec<u8>, Fault> {
    if key.len() > 2048 || !key.bytes().all(|b| b.is_ascii_graphic()) {
        return Err(fail(
            422,
            "model_key_format",
            "请检查 API 密钥中是否包含空格或其他无效字符。",
        ));
    }
    let mut command = curl();
    command.args([
        "--disable",
        "--silent",
        "--globoff",
        "--proto",
        "=https,http",
        "--noproxy",
        "*",
        "--disallow-username-in-url",
        "--max-redirs",
        "0",
        "--connect-timeout",
        "4",
        "--max-time",
        if payload.is_some() { "25" } else { "12" },
        "--max-filesize",
        &BODY_LIMIT.to_string(),
        "--header",
        "Accept: application/json",
        "--header",
        "@-",
        "--write-out",
        "\n%{http_code}",
        "--url",
        url,
    ]);
    if let Some(data) = payload {
        command.args(["--header", "Content-Type: application/json", "--data-binary", data]);
    }
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| {
            fail(
                503,
                "model_transport_unavailable",
                "系统暂时无法启动模型连接，请检查系统组件后重试。",
            )
        })?;
    let mut input = child.stdin.take().expect("piped catalog request headers");
    // Curl reads private headers from this pipe. It never receives the key in argv or its environment.
    let sent = key.is_empty() || writeln!(input, "Authorization: Bearer {key}").is_ok();
    drop(input);
    let mut bytes = Vec::new();
    let output_limit = BODY_LIMIT + STATUS_BYTES;
    let read = child
        .stdout
        .take()
        .expect("piped catalog response")
        .take((output_limit + 1) as u64)
        .read_to_end(&mut bytes);
    if !sent || read.is_err() || bytes.len() > output_limit {
        let _ = child.kill();
        let _ = child.wait();
        return Err(transport_error((bytes.len() > output_limit).then_some(63)));
    }
    let result = child.wait().map_err(|_| transport_error(None))?;
    if !result.success() {
        return Err(transport_error(result.code()));
    }
    let (body, footer) = bytes.split_at(bytes.len().saturating_sub(STATUS_BYTES));
    let status = std::str::from_utf8(footer)
        .ok()
        .and_then(|s| s.strip_prefix('\n'))
        .and_then(|s| s.parse::<u16>().ok())
        .ok_or_else(|| transport_error(None))?;
    if !(200..300).contains(&status) {
        if payload.is_some() {
            return Err(match status {
                401 | 403 => fail(422, "model_auth", "模型服务拒绝访问，请检查密钥和所选模型的权限。"),
                400 | 404 | 405 | 422 => fail(422, "model_request", "对话请求未被接受，请检查兼容 API 地址和模型名称。"),
                500..=599 => fail(502, "model_upstream", "模型服务暂时无法处理对话，请稍后重试。"),
                _ => provider_error(status),
            });
        }
        return Err(provider_error(status));
    }
    let size = body.len();
    bytes.truncate(size);
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, BufReader},
        net::TcpListener,
        thread,
        time::{Duration, Instant},
    };

    fn model(url: &str) -> Model {
        Model {
            provider: "custom".into(),
            base_url: url.into(),
            model: String::new(),
        }
    }

    fn error_code(error: Fault) -> String {
        let Fault::Action(_, code, _) = error else {
            panic!("expected a model action error")
        };
        code
    }
    #[test]
    fn billing_accepts_decimal_amounts_and_never_forwards_a_custom_key() {
        let good = br#"{"is_available":true,"balance_infos":[{"currency":"CNY","total_balance":"0.07","granted_balance":"0","topped_up_balance":"0.07","debug":"private"}]}"#;
        let returned = serde_json::to_string(&parse_balance(good).unwrap()).unwrap();
        assert!(!returned.contains("private"));
        let invalid = String::from_utf8_lossy(good).replace("0.07", "untrusted");
        assert!(parse_balance(invalid.as_bytes()).is_err());
        let mut server = model("https://api.deepseek.com.example.com");
        server.provider = "deepseek".into();
        assert!(
            matches!(balance(&server, "fake"), Err(Fault::Action(422, code, _)) if code == "balance_provider")
        );
    }

    #[test]
    fn preserves_compatible_base_path_and_handles_chat_endpoint() {
        for (base, expected) in [
            (
                "https://api.deepseek.com/",
                "https://api.deepseek.com/models",
            ),
            (
                "https://example.test/teams/mine/v1",
                "https://example.test/teams/mine/v1/models",
            ),
            (
                "http://[::1]:4311/v1/chat/completions/",
                "http://[::1]:4311/v1/models",
            ),
            ("http://chat/completions", "http://chat/completions/models"),
        ] {
            assert_eq!(endpoint(&model(base)).unwrap(), expected);
        }
        for base in [
            "file:///etc/config",
            "https://user@example.test",
            "https://example.test/?key=value",
        ] {
            assert!(endpoint(&model(base)).is_err());
        }
        assert_eq!(
            error_code(list(&model("http://127.0.0.1"), "abc\r\nX-Other: leak").unwrap_err()),
            "model_key_format"
        );
    }

    #[test]
    fn returns_only_usable_unique_identifiers_in_provider_order() {
        let body = br#"{"data":[{"id":"z","meta":{"description":"TOKEN"}},{"id":"a"},{"id":"z"},{"id":""},{"id":"hidden-TOKEN"},{"id":"trailing "},{"id":"newline\n"}]}"#;
        assert_eq!(parse_body(body, "TOKEN").unwrap(), ["z", "a"]);
        assert_eq!(
            error_code(parse_body(br#"{"data":[]}"#, "").unwrap_err()),
            "model_catalog_empty"
        );
        assert_eq!(
            error_code(parse_body(br#"{"error":"TOKEN"}"#, "TOKEN").unwrap_err()),
            "model_catalog_format"
        );
    }

    fn request(response: &[u8], key: &str) -> (Result<Vec<String>, Fault>, String) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let base = format!(
            "http://{}/v1/chat/completions",
            listener.local_addr().unwrap()
        );
        let response = response.to_vec();
        let server = thread::spawn(move || {
            let start = Instant::now();
            let mut stream = loop {
                match listener.accept() {
                    Ok((stream, _)) => break stream,
                    Err(e)
                        if e.kind() == std::io::ErrorKind::WouldBlock
                            && start.elapsed() < Duration::from_secs(6) =>
                    {
                        thread::sleep(Duration::from_millis(5));
                    }
                    Err(e) => panic!("catalog test connection: {e}"),
                }
            };
            stream.set_nonblocking(false).unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(3)))
                .unwrap();
            let mut reader = BufReader::new(&stream);
            let mut headers = String::new();
            while !headers.ends_with("\r\n\r\n") {
                assert!(reader.read_line(&mut headers).unwrap() > 0);
            }
            stream.write_all(&response).unwrap();
            headers
        });
        (list(&model(&base), key), server.join().unwrap())
    }

    #[test]
    fn authenticates_get_and_accepts_a_keyless_compatible_service() {
        let response =
            b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{\"data\":[{\"id\":\"catalog-model\"}]}";
        let (models, headers) = request(response, "catalog-secret");
        assert_eq!(models.unwrap(), ["catalog-model"]);
        assert!(headers.starts_with("GET /v1/models HTTP/1.1\r\n"));
        assert!(headers.contains("\r\nAuthorization: Bearer catalog-secret\r\n"));
        let (models, headers) = request(response, "");
        assert_eq!(models.unwrap(), ["catalog-model"]);
        assert!(!headers.to_lowercase().contains("authorization:"));
    }

    #[test]
    fn redacts_provider_errors_and_refuses_redirects_and_oversized_responses() {
        for (response, expected) in [
            (
                "HTTP/1.1 401 Unauthorized\r\nConnection: close\r\n\r\ncatalog-secret",
                "model_auth",
            ),
            (
                "HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:1/stolen\r\nConnection: close\r\n\r\n",
                "model_redirect",
            ),
            (
                "HTTP/1.1 200 OK\r\nContent-Length: 2000000\r\nConnection: close\r\n\r\n",
                "model_catalog_too_large",
            ),
        ] {
            let error = request(response.as_bytes(), "catalog-secret")
                .0
                .unwrap_err();
            assert!(!format!("{error:?}").contains("catalog-secret"));
            assert_eq!(error_code(error), expected);
        }
    }
}
