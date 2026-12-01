// SPDX-License-Identifier: Apache-2.0
use crate::Result;
use serde::{Deserialize, Deserializer, de};
use serde_json::{Map, Value};
use std::fmt;

// An ambiguous decision must not silently be collapsed to the last answer.
struct Unique(Value);

impl<'de> Deserialize<'de> for Unique {
    fn deserialize<D: Deserializer<'de>>(decoder: D) -> std::result::Result<Self, D::Error> {
        decoder.deserialize_any(Visitor).map(Unique)
    }
}

struct Visitor;

impl<'de> de::Visitor<'de> for Visitor {
    type Value = Value;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a JSON value with unique object keys")
    }

    fn visit_unit<E>(self) -> std::result::Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_bool<E>(self, value: bool) -> std::result::Result<Value, E> {
        Ok(value.into())
    }
    fn visit_i64<E>(self, value: i64) -> std::result::Result<Value, E> {
        Ok(value.into())
    }
    fn visit_u64<E>(self, value: u64) -> std::result::Result<Value, E> {
        Ok(value.into())
    }
    fn visit_f64<E>(self, value: f64) -> std::result::Result<Value, E> {
        Ok(value.into())
    }
    fn visit_str<E>(self, value: &str) -> std::result::Result<Value, E> {
        Ok(value.into())
    }
    fn visit_string<E>(self, value: String) -> std::result::Result<Value, E> {
        Ok(value.into())
    }

    fn visit_seq<S: de::SeqAccess<'de>>(self, mut seq: S) -> std::result::Result<Value, S::Error> {
        let mut result = Vec::new();
        while let Some(Unique(value)) = seq.next_element()? {
            result.push(value);
        }
        Ok(Value::Array(result))
    }

    fn visit_map<M: de::MapAccess<'de>>(
        self,
        mut entries: M,
    ) -> std::result::Result<Value, M::Error> {
        let mut result = Map::new();
        while let Some(key) = entries.next_key::<String>()? {
            if result.contains_key(&key) {
                return Err(de::Error::custom("duplicate JSON key"));
            }
            let Unique(value) = entries.next_value()?;
            result.insert(key, value);
        }
        Ok(Value::Object(result))
    }
}

pub(super) fn parse_json(input: &[u8]) -> Result<Value> {
    serde_json::from_slice::<Unique>(input)
        .map(|value| value.0)
        .map_err(|_| "expected valid JSON with unique object keys".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_primitives_and_rejects_duplicates_at_any_depth() {
        let sample = br#"[null,false,-1,18446744073709551615,0.5,"text",{"key":["nested"]}]"#;
        assert_eq!(
            parse_json(sample).unwrap(),
            serde_json::from_slice::<Value>(sample).unwrap()
        );
        assert!(parse_json(br#"{"a":[{"b":1,"b":2}]}"#).is_err());
        assert!(parse_json(b"{} []").is_err());
    }
}
