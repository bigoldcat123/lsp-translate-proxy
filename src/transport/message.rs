use serde_json::Value;

/// JSON-RPC / LSP 请求 ID。
#[derive(Clone, Debug, Eq, Hash, PartialEq)]
pub enum Id {
    Number(i64),
    String(String),
}

impl Id {
    pub fn from_value(value: &Value) -> Option<Self> {
        match value {
            Value::Number(number) => number.as_i64().map(Self::Number),
            Value::String(text) => Some(Self::String(text.clone())),
            _ => None,
        }
    }
}
