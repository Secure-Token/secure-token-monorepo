//! What a model did with the tools an IDE offered it. The gateway sees this itself, so it does not
//! depend on what the person or the model says afterwards.
use super::*;

const KEEP: usize = 64_000;

pub struct Watch {
    tools: Vec<String>,
    declined: bool,
    called: bool,
    text: String,
}

impl Watch {
    /// Only requests that offer tools can be judged.
    pub fn new(body: &Value) -> Option<Self> {
        let tools: Vec<String> = body["tools"]
            .as_array()?
            .iter()
            .filter_map(|tool| tool["function"]["name"].as_str().map(str::to_owned))
            .collect();
        if tools.is_empty() {
            return None;
        }
        // Cline reports a refused edit with this sentence in the message that follows it.
        let declined = body["messages"].as_array().is_some_and(|messages| {
            messages
                .iter()
                .rev()
                .take(2)
                .filter(|message| message["role"] == "tool" || message["role"] == "user")
                .any(|message| {
                    message["content"]
                        .to_string()
                        .contains("The user denied this operation")
                })
        });
        Some(Self {
            tools,
            declined,
            called: false,
            text: String::new(),
        })
    }

    /// Take a complete message or one streamed part of it.
    pub fn see(&mut self, message: &Value) {
        self.called |= message["tool_calls"]
            .as_array()
            .is_some_and(|calls| !calls.is_empty());
        if let Some(text) = message["content"].as_str() {
            if self.text.len() < KEEP {
                self.text.push_str(text);
            }
        }
    }

    fn outcome(&self) -> &'static str {
        if self.declined {
            "declined"
        } else if self.called {
            "called"
        } else if self.printed() {
            "printed"
        } else {
            "text"
        }
    }

    /// A tool call written as text, such as {"name": "editor", "arguments": {...}}. It is often invalid
    /// JSON, so the shape is matched instead of parsed.
    fn printed(&self) -> bool {
        let text: String = self.text.chars().filter(|c| !c.is_whitespace()).collect();
        (text.contains("\"arguments\":") || text.contains("\"parameters\":"))
            && self
                .tools
                .iter()
                .any(|name| text.contains(&format!("\"name\":\"{name}\"")))
    }

    /// Losing this observation only means that the refund needs a person, so it never fails a request.
    pub async fn save(&self, store: &Store, org: Uuid, request: Uuid) {
        if store
            .record_tool_outcome(org, request, self.outcome())
            .await
            .is_err()
        {
            tracing::warn!(%request, "tool outcome was not recorded");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn watch(last: &str) -> Watch {
        Watch::new(
            &json!({"tools":[{"type":"function","function":{"name":"editor"}}],
            "messages":[{"role":"user","content":last}]}),
        )
        .expect("tools offered")
    }

    #[test]
    fn a_tool_call_printed_as_text_is_recognized() {
        let mut seen = watch("Create src/hello.py");
        // Streamed in parts, with the unescaped quotes and backslashes that small models produce.
        for part in [
            "I will use the `editor` tool.\n{\"name\": \"edi",
            "tor\", \"arguments\": {\"path\": \"c:\\Users\\x\\hello.py\", \"new_text\": \"print(\"Hello\")\"}}",
        ] {
            seen.see(&json!({"content":part}));
        }
        assert_eq!(seen.outcome(), "printed");
        seen.see(&json!({"tool_calls":[{"id":"1"}]}));
        assert_eq!(seen.outcome(), "called");
    }

    #[test]
    fn plain_answers_refusals_and_missing_tools_are_kept_apart() {
        let mut seen = watch("hello");
        seen.see(&json!({"content":"{\"name\":\"other\",\"arguments\":{}}"}));
        assert_eq!(seen.outcome(), "text");
        assert_eq!(
            watch("The user denied this operation.").outcome(),
            "declined"
        );
        assert!(Watch::new(&json!({"messages":[]})).is_none());
    }
}
