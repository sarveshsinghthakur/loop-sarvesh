use super::*;
use loop_providers::ProviderConfig;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

struct Reply {
    body: String,
    sse: bool,
}

async fn serve(replies: Vec<Reply>) -> (String, tokio::task::JoinHandle<Vec<String>>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let handle = tokio::spawn(async move {
        let mut seen = Vec::new();
        for reply in replies {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut buf = Vec::new();
            let mut chunk = [0u8; 4096];
            loop {
                let read = socket.read(&mut chunk).await.unwrap();
                if read == 0 {
                    break;
                }
                buf.extend_from_slice(&chunk[..read]);
                if buf.windows(4).any(|w| w == b"\r\n\r\n") {
                    break;
                }
            }
            seen.push(String::from_utf8_lossy(&buf).to_string());
            let content_type = if reply.sse {
                "text/event-stream"
            } else {
                "application/json"
            };
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                reply.body.len()
            );
            socket.write_all(head.as_bytes()).await.unwrap();
            socket.write_all(reply.body.as_bytes()).await.unwrap();
            socket.flush().await.unwrap();
            let _ = socket.shutdown().await;
        }
        seen
    });
    (format!("http://{addr}"), handle)
}

fn chat_answer(text: &str) -> Reply {
    Reply {
        body: format!(
            r#"{{"choices":[{{"message":{{"role":"assistant","content":"{text}"}},"finish_reason":"stop"}}]}}"#
        ),
        sse: false,
    }
}

fn stream_answer(text: &str) -> Reply {
    Reply {
        body: format!(
            "data: {{\"choices\":[{{\"delta\":{{\"content\":\"{text}\"}},\"finish_reason\":\"stop\"}}]}}\n\ndata: [DONE]\n\n"
        ),
        sse: true,
    }
}

fn engine(base: &str) -> Engine {
    let mut cfg = ProviderConfig::new("openai", base);
    cfg.default_model = "test-model".into();
    let worker = Client::new(cfg.clone(), "sk-test-123456").unwrap();
    let judge = Client::new(cfg, "sk-test-123456").unwrap();
    Engine::new(worker, judge, Config::default())
}

#[test]
fn verdict_reads_done_and_continue() {
    assert_eq!(parse_verdict("DONE"), Verdict::Done);
    assert_eq!(parse_verdict("done.\n"), Verdict::Done);
    assert_eq!(
        parse_verdict("CONTINUE: the test has not run yet"),
        Verdict::Continue("the test has not run yet".into())
    );
    // A judge that says something else is not proof of completion.
    assert_eq!(
        parse_verdict("Looks finished to me"),
        Verdict::Continue("Looks finished to me".into())
    );
}

#[tokio::test]
async fn loops_until_the_judge_says_done() {
    let (base, server) = serve(vec![
        stream_answer("I will write the file."),
        chat_answer("CONTINUE: the file was not written"),
        stream_answer("The file is written and the test passed."),
        chat_answer("DONE"),
    ])
    .await;

    let mut rounds = 0;
    let report = engine(&base)
        .run("write the file and test it", |_| {}, |_| rounds += 1)
        .await
        .unwrap();

    assert_eq!(rounds, 2);
    assert_eq!(report.rounds, 2);
    assert!(report.is_done(), "{report:?}");
    assert_eq!(report.answer, "The file is written and the test passed.");
    assert_eq!(
        report.log[0].verdict,
        Verdict::Continue("the file was not written".into())
    );
    assert_eq!(server.await.unwrap().len(), 4);
}

#[tokio::test]
async fn stops_when_the_round_budget_is_used_up() {
    let (base, server) = serve(vec![
        stream_answer("still working"),
        chat_answer("CONTINUE: not done"),
        stream_answer("still working"),
        chat_answer("CONTINUE: not done"),
    ])
    .await;

    let cfg = Config {
        max_rounds: 2,
        ..Config::default()
    };
    let provider = {
        let mut c = ProviderConfig::new("openai", &base);
        c.default_model = "test-model".into();
        c
    };
    let worker = Client::new(provider.clone(), "sk-test-123456").unwrap();
    let judge = Client::new(provider, "sk-test-123456").unwrap();
    let report = Engine::new(worker, judge, cfg)
        .run("do something", |_| {}, |_| {})
        .await
        .unwrap();

    assert_eq!(report.status, VerificationStatus::BudgetExhausted);
    assert!(!report.is_done());
    assert_eq!(report.remaining.as_deref(), Some("not done"));
    assert_eq!(server.await.unwrap().len(), 4);
}

#[tokio::test]
async fn refuses_an_empty_task() {
    let cfg = ProviderConfig::new("openai", "http://127.0.0.1:1");
    let worker = Client::new(cfg.clone(), "k").unwrap();
    let judge = Client::new(cfg, "k").unwrap();
    let error = Engine::new(worker, judge, Config::default())
        .run("   ", |_| {}, |_| {})
        .await
        .unwrap_err()
        .to_string();
    assert!(error.contains("task is empty"), "{error}");
}

fn tool_call_reply(call_id: &str, name: &str, args: serde_json::Value) -> Reply {
    let payload = serde_json::json!({
        "choices": [{
            "delta": {
                "tool_calls": [{
                    "index": 0,
                    "id": call_id,
                    "function": { "name": name, "arguments": args.to_string() },
                }]
            },
            "finish_reason": "tool_calls",
        }]
    });
    Reply {
        body: format!("data: {payload}\n\ndata: [DONE]\n\n"),
        sse: true,
    }
}

#[tokio::test]
async fn the_worker_can_call_a_tool_and_read_the_result() {
    let dir = std::env::temp_dir().join(format!("loop-agent-tool-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("notes.txt"), "hello\n").unwrap();

    let (base, server) = serve(vec![
        tool_call_reply("call_1", "list_dir", serde_json::json!({ "path": "." })),
        stream_answer("I listed the folder."),
        chat_answer("DONE"),
    ])
    .await;

    let report = engine(&base)
        .with_tools(loop_tools::Tools::unguarded(dir.clone()))
        .run("list the folder", |_| {}, |_| {})
        .await
        .unwrap();

    assert!(report.is_done(), "{report:?}");
    assert_eq!(report.log[0].tools, vec!["list_dir".to_string()]);
    let seen = server.await.unwrap();
    assert_eq!(seen.len(), 3);
    // The request after the tool call carries the tool result.
    assert!(seen[1].contains("tool_call_id"));
    assert!(seen[1].contains("notes.txt"));
    let _ = std::fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn a_denied_tool_comes_back_as_an_error() {
    let dir = std::env::temp_dir().join(format!("loop-agent-deny-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();

    let (base, server) = serve(vec![
        tool_call_reply(
            "call_1",
            "write_file",
            serde_json::json!({ "path": "a.txt", "content": "x" }),
        ),
        stream_answer("I could not write the file."),
        chat_answer("DONE"),
    ])
    .await;

    let report = engine(&base)
        // The default policy denies every sensitive tool.
        .with_tools(loop_tools::Tools::guarded(dir.clone()))
        .run("write a file", |_| {}, |_| {})
        .await
        .unwrap();

    assert!(report.is_done());
    let seen = server.await.unwrap();
    assert!(seen[1].contains("approval denied"), "{}", seen[1]);
    assert!(!dir.join("a.txt").exists());
    let _ = std::fs::remove_dir_all(&dir);
}
