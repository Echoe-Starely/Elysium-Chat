#[test]
fn model_verification_with_stopped_qq_uses_the_provider_and_preserves_settings() {
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpListener;

    struct Stopped;
    impl Session for Stopped {
        fn call(&self, action: &str, _: Value) -> Result<Runtime, Fault> {
            assert_eq!(
                action, "state",
                "verification may only read the account status"
            );
            Err(Fault::Absent)
        }
        fn start(&self) -> Result<(), Fault> {
            panic!("QQ must stay stopped")
        }
    }

    let provider = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = provider.local_addr().unwrap();
    let server = std::thread::spawn(move || {
        for response in [200, 503, 401] {
            let (mut socket, _) = provider.accept().unwrap();
            let mut reader = BufReader::new(&socket);
            let mut request = String::new();
            reader.read_line(&mut request).unwrap();
            assert_eq!(request.trim_end(), "POST /v1/chat/completions HTTP/1.1");
            let mut headers = String::new();
            loop {
                let mut line = String::new();
                reader.read_line(&mut line).unwrap();
                if line.trim().is_empty() {
                    break;
                }
                headers.push_str(&line.to_ascii_lowercase());
            }
            assert!(headers.contains("authorization: bearer test-only"));
            let size = headers
                .lines()
                .find_map(|line| line.strip_prefix("content-length: "))
                .unwrap()
                .parse()
                .unwrap();
            let mut bytes = vec![0; size];
            reader.read_exact(&mut bytes).unwrap();
            let body: Value = serde_json::from_slice(&bytes).unwrap();
            assert_eq!(body["model"], "appliance-fixture");
            assert_eq!(body["messages"], json!([{"role":"user","content":"ping"}]));
            let reply = r#"{"choices":[{"message":{"content":"pong"}}]}"#;
            write!(socket, "HTTP/1.1 {response} result\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{reply}", reply.len()).unwrap();
        }
    });
    let store = Store::Preview;
    let mut cfg = settings::defaults();
    cfg.model.provider = "custom".into();
    cfg.model.base_url = format!("http://{address}/v1");
    cfg.model.model = "appliance-fixture".into();
    cfg.api_key = "test-only".into();
    store.save(&cfg).unwrap();
    let verify = || {
        act(
            "verify",
            json!({}),
            RuntimeSource::Openwrt,
            &store,
            &Stopped,
            store.load().unwrap(),
        )
    };
    let result = verify().unwrap();
    assert_eq!(result["online"], false);
    assert!(store.load().unwrap().verified);
    assert!(matches!(verify(), Err(Fault::Action(502, _, _))));
    assert!(store.load().unwrap().verified);
    assert!(matches!(verify(), Err(Fault::Action(422, _, _))));
    assert!(!store.load().unwrap().verified);
    assert_eq!(store.load().unwrap().api_key, "test-only");
    server.join().unwrap();
}
