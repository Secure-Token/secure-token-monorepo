use super::*;
use std::process::Stdio;
use tokio::{io::AsyncWriteExt, process::Command, sync::Semaphore};

static SLOTS: Semaphore = Semaphore::const_new(4);

fn filter(command: &str) -> Option<&'static str> {
    let mut words = command.split_whitespace();
    let first = words.next()?;
    let program = if matches!(first, "npx" | "uvx" | "bunx") {
        words.next()?
    } else {
        first
    };
    let sub = words.next().unwrap_or_default();
    Some(match (program.rsplit('/').next()?, sub) {
        ("cargo", "test") => "cargo-test",
        ("git", "diff") => "git-diff",
        ("git", "status") => "git-status",
        ("git", "log") => "git-log",
        ("go", "test") => "go-test",
        ("go", "build") => "go-build",
        ("ruff", "check") if command.contains("json") => "ruff-check",
        ("ruff", "format") => "ruff-format",
        ("sqlfluff", "lint") if command.contains("json") => "sqlfluff-lint",
        ("rg" | "grep", _) => "grep",
        ("fd" | "find", _) => "find",
        ("docker" | "kubectl", "logs") | ("tail", _) => "log",
        (p, _) => [
            "pytest", "vitest", "ctest", "tsc", "mypy", "prettier", "phpunit", "pest", "paratest",
            "ecs", "phpstan", "pint",
        ]
        .into_iter()
        .find(|s| *s == p)?,
    })
}

// Only the fixed pipe subcommand and static filter names reach the process.
async fn pipe(input: &str, name: Option<&str>) -> Option<String> {
    let _permit = SLOTS.try_acquire().ok()?;
    let path = std::env::current_exe()
        .ok()?
        .with_file_name(if cfg!(windows) {
            "rtk-oss.exe"
        } else {
            "rtk-oss"
        });
    let mut cmd = Command::new(path);
    cmd.env_clear()
        .arg("pipe")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true);
    #[cfg(windows)]
    {
        cmd.creation_flags(0x08000000);
        if let Some(root) = std::env::var_os("SystemRoot") {
            cmd.env("SystemRoot", root);
        }
    }
    if let Some(n) = name {
        cmd.args(["-f", n]);
    }
    let mut child = cmd.spawn().ok()?;
    let mut stdin = child.stdin.take()?;
    let (_, out) = tokio::try_join!(
        async {
            let result = stdin.write_all(input.as_bytes()).await;
            drop(stdin);
            result
        },
        child.wait_with_output()
    )
    .ok()?;
    if !out.status.success() {
        return None;
    }
    String::from_utf8(out.stdout).ok()
}

fn collapse(input: &str) -> String {
    let mut out = String::new();
    let mut lines = input.split_inclusive('\n').peekable();
    while let Some(line) = lines.next() {
        out.push_str(line);
        let mut count = 0;
        while lines.peek() == Some(&line) {
            lines.next();
            count += 1;
        }
        if count > 0 {
            let marker = format!("[repeated {count} more times]\n");
            if marker.len() < line.len() * count {
                out.push_str(&marker)
            } else {
                for _ in 0..count {
                    out.push_str(line)
                }
            }
        }
    }
    out
}

async fn compact(value: &mut Value, name: Option<&str>) {
    let Some(raw) = value.as_str().filter(|s| s.len() >= 256) else {
        return;
    };
    if raw.trim_start().starts_with(['{', '[']) && serde_json::from_str::<Value>(raw).is_ok() {
        return;
    }
    let mut best = collapse(raw);
    // Preserve failures and the aggregate result even when the external helper is cold.
    if name == Some("cargo-test") && raw.lines().any(|s| s.starts_with("test result:")) {
        let filtered = raw
            .lines()
            .filter(|s| !(s.starts_with("test ") && s.ends_with(" ... ok")))
            .collect::<Vec<_>>()
            .join("\n");
        if filtered.len() < best.len() {
            best = filtered;
        }
    }
    // Commit substantial in-process savings before spending the shared deadline on a subprocess.
    if best.len() > raw.len() / 2 {
        if let Some(output) = pipe(raw, name).await {
            let output = output.trim_end();
            if !output.is_empty() && output.len() < best.len() {
                best = output.into();
            }
        }
    }
    if best.len() < raw.len() {
        let candidate = json!(format!("[compressed tool output]\n{best}"));
        if estimate(&candidate) < estimate(value) {
            *value = candidate;
        }
    }
}

pub async fn apply(body: &mut Value) {
    let Some(messages) = body["messages"].as_array_mut() else {
        return;
    };
    let mut calls = BTreeMap::new();
    for m in messages {
        if m["role"] == "assistant" {
            if let Some(list) = m["tool_calls"].as_array() {
                for c in list {
                    if let Some(id) = c["id"].as_str() {
                        let f = &c["function"];
                        let args = serde_json::from_str::<Value>(
                            f["arguments"].as_str().unwrap_or_default(),
                        )
                        .unwrap_or_default();
                        let command = args["command"]
                            .as_str()
                            .or_else(|| args["cmd"].as_str())
                            .unwrap_or_default();
                        calls.insert(
                            id.to_owned(),
                            filter(command).or_else(|| filter(f["name"].as_str()?)),
                        );
                    }
                }
            }
        } else if matches!(m["role"].as_str(), Some("tool" | "function")) {
            let name = m["tool_call_id"]
                .as_str()
                .and_then(|id| calls.remove(id))
                .flatten();
            if let Some(parts) = m["content"].as_array_mut() {
                for part in parts {
                    if part["type"] == "text" && part["text"].is_string() {
                        compact(&mut part["text"], name).await;
                    }
                }
            } else if m["content"].is_string() {
                compact(&mut m["content"], name).await;
            }
        }
    }
}

pub fn report(mut response: Response, saved: i64) -> Response {
    response
        .headers_mut()
        .insert("x-estimated-input-tokens-saved", HeaderValue::from(saved));
    response
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn shared_across_models() {
        let log = "waiting for compiler to finish\n".repeat(100) + "error: missing file";
        for model in ["auto", "custom"] {
            let mut body = json!({"model":model,"messages":[{"role":"user","content":log},{"role":"tool","tool_call_id":"x","content":log}]});
            let before = estimate(&body);
            apply(&mut body).await;
            assert!(estimate(&body) < before);
            assert_eq!(body["messages"][0]["content"], log);
            assert_eq!(body["messages"][1]["tool_call_id"], "x");
            assert!(body["messages"][1]["content"]
                .as_str()
                .unwrap()
                .contains("missing file"));
        }
    }
    #[test]
    fn command_is_data() {
        assert_eq!(filter("git diff --stat"), Some("git-diff"));
        assert_eq!(filter("npx vitest run"), Some("vitest"));
        assert_eq!(filter("unknown --flag"), None);
    }
}
