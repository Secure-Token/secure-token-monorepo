use serde_json::{json, Value};
use st_core::{Error, Usage};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Chat,
    Completion,
    Anthropic,
}

fn content(value: &Value) -> Value {
    match value.as_array() {
        Some(blocks) => Value::String(
            blocks
                .iter()
                .filter_map(|b| b["text"].as_str())
                .collect::<Vec<_>>()
                .join("\n"),
        ),
        None => value.clone(),
    }
}

pub fn normalize(mut body: Value, mode: Mode) -> Result<Value, Error> {
    let fields = body
        .as_object_mut()
        .ok_or(Error::Invalid("JSON object required"))?;
    match mode {
        Mode::Chat => {}
        Mode::Completion => {
            let prompt = fields
                .remove("prompt")
                .and_then(|v| v.as_str().map(str::to_owned))
                .ok_or(Error::Invalid("one completion prompt string required"))?;
            fields.insert("messages".into(), json!([{"role":"user","content":prompt}]));
        }
        Mode::Anthropic => {
            let supplied = fields
                .remove("messages")
                .ok_or(Error::Invalid("messages required"))?;
            let supplied = supplied
                .as_array()
                .ok_or(Error::Invalid("messages array required"))?;
            let mut messages = Vec::new();
            if let Some(system) = fields.remove("system") {
                messages.push(json!({"role":"system","content":content(&system)}));
            }
            for message in supplied {
                let role = message["role"]
                    .as_str()
                    .ok_or(Error::Invalid("message role required"))?;
                if !matches!(role, "assistant" | "user") {
                    return Err(Error::Invalid("unsupported Anthropic message role"));
                }
                let mut translated = json!({"role":role,"content":content(&message["content"])});
                if let Some(blocks) = message["content"].as_array() {
                    let mut tools = Vec::new();
                    for block in blocks {
                        match block["type"].as_str() {
                            Some("text") => {}
                            Some("tool_use") if role == "assistant" => tools.push(json!({
                                "id":block["id"],"type":"function","function":{
                                    "name":block["name"],"arguments":block["input"].to_string()
                                }})),
                            Some("tool_result") if role == "user" => messages.push(json!({
                                "role":"tool","tool_call_id":block["tool_use_id"],"content":content(&block["content"])
                            })),
                            _ => return Err(Error::Invalid("unsupported Anthropic content block")),
                        }
                    }
                    if !tools.is_empty() {
                        translated["tool_calls"] = json!(tools);
                    }
                    if role == "user" && blocks.iter().all(|b| b["type"] == "tool_result") {
                        continue;
                    }
                }
                messages.push(translated);
            }
            fields.insert("messages".into(), json!(messages));
            if let Some(tools) = fields.remove("tools") {
                let tools = tools
                    .as_array()
                    .ok_or(Error::Invalid("tools must be an array"))?;
                fields.insert("tools".into(), json!(tools.iter().map(|item| json!({
                    "type":"function","function":{"name":item["name"],"description":item["description"],"parameters":item["input_schema"]}
                })).collect::<Vec<_>>()));
            }
            if let Some(choice) = fields.remove("tool_choice") {
                let translated = match choice["type"].as_str() {
                    Some("auto") => json!("auto"),
                    Some("any") => json!("required"),
                    Some("none") => json!("none"),
                    Some("tool") => json!({"type":"function","function":{"name":choice["name"]}}),
                    _ => return Err(Error::Invalid("unsupported tool choice")),
                };
                fields.insert("tool_choice".into(), translated);
            }
            if let Some(stop) = fields.remove("stop_sequences") {
                fields.insert("stop".into(), stop);
            }
        }
    }
    if fields
        .get("messages")
        .and_then(Value::as_array)
        .is_none_or(Vec::is_empty)
    {
        return Err(Error::Invalid("a nonempty messages array is required"));
    }
    if fields.get("n").is_some_and(|n| n.as_i64() != Some(1)) {
        return Err(Error::Invalid("only single-choice requests are supported"));
    }
    Ok(body)
}

pub fn read_usage(body: &Value) -> Option<Usage> {
    let counts = &body["usage"];
    let usage = Usage {
        input: counts["prompt_tokens"]
            .as_i64()
            .or_else(|| body["prompt_eval_count"].as_i64())?,
        output: counts["completion_tokens"]
            .as_i64()
            .or_else(|| body["eval_count"].as_i64())?,
    };
    usage.total().ok().map(|_| usage)
}

pub fn estimate(value: &Value) -> i64 {
    (value.to_string().len() as i64).saturating_add(3) / 4
}

pub fn render(body: &Value, mode: Mode, alias: &str, usage: Usage) -> Value {
    let choice = &body["choices"][0];
    let message = &choice["message"];
    match mode {
        Mode::Chat => {
            let mut output = body.clone();
            output["model"] = json!(alias);
            output["usage"] = json!({"prompt_tokens":usage.input,"completion_tokens":usage.output,"total_tokens":usage.total().ok()});
            output
        }
        Mode::Completion => {
            json!({"id":body["id"],"object":"text_completion","created":body["created"],"model":alias,
            "choices":[{"index":0,"text":message["content"],"finish_reason":choice["finish_reason"],"logprobs":null}],
            "usage":{"prompt_tokens":usage.input,"completion_tokens":usage.output,"total_tokens":usage.total().ok()}})
        }
        Mode::Anthropic => {
            let mut blocks = Vec::new();
            if let Some(text) = message["content"].as_str().filter(|text| !text.is_empty()) {
                blocks.push(json!({"type":"text","text":text}));
            }
            if let Some(tools) = message["tool_calls"].as_array() {
                blocks.extend(tools.iter().map(|tool| {
                    let input = tool["function"]["arguments"].as_str().and_then(|s| serde_json::from_str::<Value>(s).ok()).unwrap_or(Value::Null);
                    json!({"type":"tool_use","id":tool["id"],"name":tool["function"]["name"],"input":input})
                }));
            }
            json!({"id":body["id"],"type":"message","role":"assistant","model":alias,"content":blocks,
                "stop_reason":stop_reason(&choice["finish_reason"]),"stop_sequence":null,
                "usage":{"input_tokens":usage.input,"output_tokens":usage.output}})
        }
    }
}

fn stop_reason(value: &Value) -> &str {
    match value.as_str() {
        Some("length") => "max_tokens",
        Some("tool_calls") => "tool_use",
        _ => "end_turn",
    }
}

pub fn reusable_request(body: &Value) -> bool {
    body["tools"].is_null()
        && body["functions"].is_null()
        && body["tool_choice"].is_null()
        && body["response_format"].is_null()
        && body["messages"].as_array().is_some_and(|messages| {
            messages.iter().all(|message| {
                message["content"].is_string()
                    && matches!(
                        message["role"].as_str(),
                        Some("user" | "assistant" | "system")
                    )
                    && message["tool_calls"].is_null()
                    && message["function_call"].is_null()
            })
        })
}

pub fn reusable_output(body: &Value) -> bool {
    let choice = &body["choices"][0];
    choice["finish_reason"] == "stop"
        && choice["message"]["tool_calls"].is_null()
        && choice["message"]["function_call"].is_null()
        && choice["message"]["content"]
            .as_str()
            .is_some_and(|text| !text.trim().is_empty() && text.len() <= 200_000)
}

pub fn sse(event: Option<&str>, body: &str) -> String {
    match event {
        Some(kind) => format!("event: {kind}\ndata: {body}\n\n"),
        None => format!("data: {body}\n\n"),
    }
}

pub struct StreamState {
    started: bool,
    text_open: Option<usize>,
    next_block: usize,
    tool_indexes: std::collections::BTreeMap<u64, usize>,
    finish: Value,
    id: String,
}

impl StreamState {
    pub fn new(id: String) -> Self {
        Self {
            started: false,
            text_open: None,
            next_block: 0,
            tool_indexes: Default::default(),
            finish: Value::Null,
            id,
        }
    }

    pub fn chunk(&mut self, mut body: Value, mode: Mode, alias: &str) -> String {
        body["model"] = json!(alias);
        if mode == Mode::Chat {
            return sse(None, &body.to_string());
        }
        if mode == Mode::Completion {
            let choice = &body["choices"][0];
            let choices = if choice.is_null() {
                json!([])
            } else {
                json!([{"index":0,"text":choice["delta"]["content"].as_str().unwrap_or_default(),
                    "finish_reason":choice["finish_reason"],"logprobs":null}])
            };
            return sse(
                None,
                &json!({"id":body["id"],"object":"text_completion","created":body["created"],
                "model":alias,"choices":choices,"usage":body["usage"]})
                .to_string(),
            );
        }
        let mut out = String::new();
        if !self.started {
            self.started = true;
            out.push_str(&self.event("message_start", json!({"message":{"id":self.id,"type":"message",
                "role":"assistant","model":alias,"content":[],"stop_reason":null,"stop_sequence":null,
                "usage":{"input_tokens":0,"output_tokens":0}}})));
        }
        let choice = &body["choices"][0];
        let delta = &choice["delta"];
        if !choice["finish_reason"].is_null() {
            self.finish = choice["finish_reason"].clone();
        }
        if let Some(text) = delta["content"].as_str().filter(|s| !s.is_empty()) {
            let index = if let Some(index) = self.text_open {
                index
            } else {
                let index = self.next_block;
                self.next_block += 1;
                self.text_open = Some(index);
                out.push_str(&self.event(
                    "content_block_start",
                    json!({"index":index,"content_block":{"type":"text","text":""}}),
                ));
                index
            };
            out.push_str(&self.event(
                "content_block_delta",
                json!({"index":index,"delta":{"type":"text_delta","text":text}}),
            ));
        }
        if let Some(tools) = delta["tool_calls"].as_array() {
            if let Some(index) = self.text_open.take() {
                out.push_str(&self.event("content_block_stop", json!({"index":index})));
            }
            for tool in tools {
                let tool_index = tool["index"].as_u64().unwrap_or(0);
                let index = if let Some(index) = self.tool_indexes.get(&tool_index).copied() {
                    index
                } else {
                    let index = self.next_block;
                    self.next_block += 1;
                    self.tool_indexes.insert(tool_index, index);
                    out.push_str(&self.event("content_block_start", json!({"index":index,"content_block":{
                        "type":"tool_use","id":tool["id"],"name":tool["function"]["name"],"input":{}
                    }})));
                    index
                };
                if let Some(args) = tool["function"]["arguments"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                {
                    out.push_str(&self.event(
                        "content_block_delta",
                        json!({"index":index,
                        "delta":{"type":"input_json_delta","partial_json":args}}),
                    ));
                }
            }
        }
        out
    }

    pub fn done(self, mode: Mode, usage: Usage) -> String {
        if mode != Mode::Anthropic {
            return sse(None, "[DONE]");
        }
        let mut closed = String::new();
        for index in self.tool_indexes.values().copied().chain(self.text_open) {
            closed.push_str(&self.event("content_block_stop", json!({"index":index})));
        }
        closed.push_str(&self.event(
            "message_delta",
            json!({"delta":{"stop_reason":stop_reason(&self.finish),"stop_sequence":null},
            "usage":{"input_tokens":usage.input,"output_tokens":usage.output}}),
        ));
        closed.push_str(&self.event("message_stop", json!({})));
        closed
    }

    fn event(&self, kind: &str, mut body: Value) -> String {
        body["type"] = json!(kind);
        sse(Some(kind), &body.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn translates_tool_calls_and_reported_usage() {
        let input = json!({"model":"auto","system":"criteria","max_tokens":32,"messages":[
            {"role":"assistant","content":[{"type":"tool_use","id":"call1","name":"f","input":{"x":1}}]},
            {"role":"user","content":[{"type":"tool_result","tool_use_id":"call1","content":"ok"}]}
        ]});
        let normalized = normalize(input, Mode::Anthropic).expect("supported input");
        assert_eq!(normalized["messages"][0]["role"], "system");
        assert_eq!(
            normalized["messages"][1]["tool_calls"][0]["function"]["arguments"],
            "{\"x\":1}"
        );
        assert_eq!(normalized["messages"][2]["tool_call_id"], "call1");
        assert!(!reusable_request(&normalized));
        assert_eq!(
            read_usage(&json!({"prompt_eval_count":3,"eval_count":1})),
            Some(Usage {
                input: 3,
                output: 1
            })
        );
        assert!(read_usage(&json!({})).is_none());
    }
}
