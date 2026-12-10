//! AskQuestion payloads from tool-call JSON.

use serde_json::{Map, Value};

use super::{CursorQuestion, QuestionOption};

fn py_str(v: &Value) -> String {
    match v {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        other => other.to_string(),
    }
}

fn obj_field<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<&'a Value> {
    obj.get(key)
}

fn py_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(_) => true,
    }
}

fn truthy_label(v: Option<&Value>) -> String {
    match v {
        Some(val) if py_truthy(val) => py_str(val).trim().to_string(),
        _ => String::new(),
    }
}

fn pick_inner(root: &Map<String, Value>) -> Option<&Map<String, Value>> {
    for key in ["arguments", "input"] {
        let Some(val) = obj_field(root, key) else {
            continue;
        };
        if !py_truthy(val) {
            continue;
        }
        return match val {
            Value::Object(map) => Some(map),
            _ => None,
        };
    }
    Some(root)
}

fn option_label(opt: &Value) -> String {
    match opt {
        Value::Object(map) => {
            let label = truthy_label(obj_field(map, "label"));
            if !label.is_empty() {
                return label;
            }
            truthy_label(obj_field(map, "id"))
        }
        Value::Null => String::new(),
        other => py_str(other).trim().to_string(),
    }
}

fn push_options(out: &mut Vec<QuestionOption>, raw: Option<&Value>) {
    let Some(Value::Array(items)) = raw else {
        return;
    };
    for opt in items {
        let label = option_label(opt);
        if !label.is_empty() {
            out.push(QuestionOption {
                selected: false,
                label,
                focused: false,
            });
        }
    }
}

fn prompt_field(map: &Map<String, Value>) -> String {
    let prompt = truthy_label(obj_field(map, "prompt"));
    if prompt.is_empty() {
        truthy_label(obj_field(map, "question"))
    } else {
        prompt
    }
}

pub fn parse_askquestion_tool_input(payload: &Value) -> Option<CursorQuestion> {
    let Value::Object(root) = payload else {
        return None;
    };
    let mut tool = truthy_label(obj_field(root, "toolName"));
    if tool.is_empty() {
        tool = truthy_label(obj_field(root, "tool_name"));
    }
    let inner = if tool.eq_ignore_ascii_case("askquestion") {
        pick_inner(root)?
    } else {
        root
    };
    let title = truthy_label(obj_field(inner, "title"));
    let mut options = Vec::new();
    let mut prompt_parts = Vec::new();
    match obj_field(inner, "questions") {
        Some(Value::Array(questions)) if !questions.is_empty() => {
            for q in questions {
                let Value::Object(qmap) = q else { continue };
                let qp = prompt_field(qmap);
                if !qp.is_empty() {
                    prompt_parts.push(qp);
                }
                push_options(&mut options, obj_field(qmap, "options"));
            }
        }
        _ => {
            push_options(&mut options, obj_field(inner, "options"));
            let qp = prompt_field(inner);
            if !qp.is_empty() {
                prompt_parts.push(qp);
            }
        }
    }
    if options.is_empty() {
        return None;
    }
    Some(CursorQuestion {
        title: if title.is_empty() {
            "Question".to_string()
        } else {
            title
        },
        prompt: prompt_parts.join(" ").trim().to_string(),
        options,
        live_form: None,
        question_index: None,
        question_count: None,
    })
}

pub fn askquestion_payload_from_tool_block(block: &Value) -> Option<CursorQuestion> {
    let Value::Object(map) = block else {
        return None;
    };
    let name = truthy_label(obj_field(map, "name"));
    let input = match obj_field(map, "input") {
        Some(v @ Value::Object(_)) => v.clone(),
        _ => Value::Object(Map::new()),
    };
    if name == "AskQuestion" {
        return parse_askquestion_tool_input(&input);
    }
    if name == "CallDynamicTool" {
        if let Value::Object(imap) = &input {
            let mut tool = truthy_label(obj_field(imap, "toolName"));
            if tool.is_empty() {
                tool = truthy_label(obj_field(imap, "tool_name"));
            }
            if tool.eq_ignore_ascii_case("askquestion") {
                return parse_askquestion_tool_input(&input);
            }
        }
    }
    None
}
