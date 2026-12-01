// SPDX-License-Identifier: Apache-2.0
//! System One sends named questions about shared state. The provider's answer document
//! is returned intact, including probabilities, confidence, usage and extra metadata.

use super::{Endpoint, Provider, parse_json};
use crate::Result;
use serde_json::{Map, Value};
use std::collections::BTreeMap;

type Object = Map<String, Value>;

#[derive(Debug)]
enum Question<'a> {
    Noul,
    Choice(&'a Object),
    Score(usize),
    Box,
}

fn content(v: &Value) -> bool {
    matches!(v, Value::String(_) | Value::Object(_) | Value::Array(_))
}

fn nonempty_state(v: &Value) -> bool {
    match v {
        Value::String(s) => !s.trim().is_empty(),
        Value::Object(o) => !o.is_empty(),
        Value::Array(a) => !a.is_empty(),
        _ => false,
    }
}

impl<'a> Question<'a> {
    fn parse(value: &'a Value) -> Result<Self> {
        let q = value.as_object().ok_or("each question must be an object")?;
        if q.get("instructions")
            .is_some_and(|v| !v.is_null() && !content(v))
        {
            return Err("instructions must be text, an object, an array, or null".into());
        }
        match q.get("type").and_then(Value::as_str) {
            Some("noul") => {
                if let Some(v) = q.get("criteria").filter(|v| !v.is_null()) {
                    let criteria = v.as_object().ok_or("noul criteria must be an object")?;
                    if criteria.values().any(|v| !v.is_null() && !content(v)) {
                        return Err(
                            "noul criteria descriptions must be text, structured JSON, or null"
                                .into(),
                        );
                    }
                }
                Ok(Self::Noul)
            }
            Some("choice") => {
                let criteria = q
                    .get("criteria")
                    .and_then(Value::as_object)
                    .ok_or("choice requires a criteria object")?;
                if !(1..=255).contains(&criteria.len())
                    || criteria.values().any(|v| !v.is_null() && !content(v))
                {
                    return Err("choice requires 1–255 labeled descriptions (text, structured JSON, or null)".into());
                }
                Ok(Self::Choice(criteria))
            }
            Some("score") => {
                let levels = q
                    .get("criteria")
                    .and_then(Value::as_array)
                    .ok_or("score requires an ordered criteria array")?;
                if !(1..=10).contains(&levels.len()) || !levels.iter().all(content) {
                    return Err(
                        "score requires 1–10 ordered text or structured descriptions".into(),
                    );
                }
                Ok(Self::Score(levels.len()))
            }
            Some("box") => {
                if q.contains_key("criteria") {
                    return Err("box questions take no criteria".into());
                }
                Ok(Self::Box)
            }
            _ => Err("expected a System One question type of noul, choice, score, or box".into()),
        }
    }

    fn accepts(&self, answer: &Value) -> bool {
        match (self, answer.get("type").and_then(Value::as_str)) {
            (Self::Noul, Some("noul")) => probability(&answer["noul"]),
            (Self::Choice(labels), Some("choice")) => answer["choice"]
                .as_str()
                .is_some_and(|label| labels.contains_key(label)),
            (Self::Score(levels), Some("score")) => answer["score"]
                .as_f64()
                .is_some_and(|s| (0.0..=(*levels - 1) as f64).contains(&s)),
            (Self::Box, Some("box")) => {
                let bounds = &answer["box"];
                ["left", "right", "top", "bottom"]
                    .iter()
                    .all(|k| probability(&bounds[*k]))
                    && bounds["left"].as_f64() < bounds["right"].as_f64()
                    && bounds["top"].as_f64() < bounds["bottom"].as_f64()
            }
            _ => false,
        }
    }
}

fn probability(v: &Value) -> bool {
    v.as_f64().is_some_and(|p| (0.0..=1.0).contains(&p))
}

// The CLI posts JSON and never resolves paths, remote URLs or multipart part names.
fn inline_base64(data: &str) -> bool {
    let content = data.trim_end_matches('=');
    let padding = data.len() - content.len();
    !content.is_empty()
        && padding <= 2
        && content.len() % 4 != 1
        && (padding == 0 || data.len().is_multiple_of(4))
        && content
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'+' | b'/'))
}

fn venice_image(image: &Value) -> bool {
    const TYPES: [&str; 3] = ["image/png", "image/jpeg", "image/jpg"];
    if let Some(uri) = image.as_str() {
        return uri
            .strip_prefix("data:")
            .and_then(|v| v.split_once(";base64,"))
            .is_some_and(|(media, data)| TYPES.contains(&media) && inline_base64(data));
    }
    image.get("url").is_none()
        && image
            .get("content_type")
            .and_then(Value::as_str)
            .is_some_and(|t| TYPES.contains(&t))
        && image
            .get("base64")
            .and_then(Value::as_str)
            .is_some_and(inline_base64)
}

struct SystemOne<'a> {
    questions: BTreeMap<&'a str, Question<'a>>,
    image_header: bool,
}

impl<'a> SystemOne<'a> {
    fn parse(body: &'a Value, provider: Provider) -> Result<Self> {
        if !body.get("state").is_some_and(nonempty_state) {
            return Err("provide a nonempty state as text, a JSON object, or an array".into());
        }
        let native = body
            .get("questions")
            .and_then(Value::as_object)
            .filter(|o| !o.is_empty())
            .ok_or("provide at least one named System One question")?;
        let mut questions = BTreeMap::new();
        let mut has_box = false;
        for (name, value) in native {
            let q = Question::parse(value)?;
            has_box |= matches!(q, Question::Box);
            questions.insert(name.as_str(), q);
        }
        if has_box && matches!(provider, Provider::Venice) {
            return Err(
                "the Venice Jev endpoint documents noul, choice and score questions".into(),
            );
        }
        if let Some(images) = body.get("images") {
            if matches!(provider, Provider::Typesafe) {
                return Err("use named inline assets for the TypeSafe endpoint".into());
            }
            let images = images
                .as_array()
                .filter(|a| (1..=4).contains(&a.len()))
                .ok_or("images must contain 1–4 inline PNG or JPEG images")?;
            if !images.iter().all(venice_image) {
                return Err("images must be inline PNG or JPEG data, as a data URI or a content_type/base64 object".into());
            }
        }
        let images = if let Some(assets) = body.get("assets") {
            let assets = assets
                .as_object()
                .filter(|o| !o.is_empty())
                .ok_or("assets must be a nonempty object")?;
            for asset in assets.values() {
                let image = asset
                    .as_object()
                    .ok_or("each JSON asset must be an inline image")?;
                if image.contains_key("part")
                    || image.contains_key("url")
                    || image
                        .get("type")
                        .is_some_and(|v| v.as_str() != Some("image"))
                    || !matches!(
                        image.get("format").and_then(Value::as_str),
                        Some("png" | "jpg" | "jpeg")
                    )
                    || !image
                        .get("data_base64")
                        .and_then(Value::as_str)
                        .is_some_and(inline_base64)
                {
                    return Err(
                        "JSON image assets require png, jpg or jpeg format and inline data_base64"
                            .into(),
                    );
                }
            }
            true
        } else {
            false
        };
        if has_box && !images {
            return Err("box questions require an inline image in assets".into());
        }
        Ok(Self {
            questions,
            image_header: (images || body.get("images").is_some()) && provider != Provider::Venice,
        })
    }

    fn check_answers(&self, reply: &Value) -> Result<()> {
        let answers = reply
            .get("answers")
            .and_then(Value::as_object)
            .ok_or("decision endpoint returned no named answers object")?;
        if answers.len() != self.questions.len() {
            return Err("decision answer names differ from the requested questions".into());
        }
        for (name, question) in &self.questions {
            let answer = answers
                .get(*name)
                .ok_or("decision response is missing a requested answer")?;
            if !question.accepts(answer) {
                return Err("decision endpoint returned an invalid typed answer".into());
            }
            if let Some(values) = answer.get("probabilities") {
                let probabilities = values
                    .as_object()
                    .ok_or("answer probabilities must be an object")?;
                if !probabilities.values().all(probability) {
                    return Err("answer probabilities must be numbers between 0 and 1".into());
                }
                let labels_match = match question {
                    Question::Choice(labels) => {
                        probabilities.len() == labels.len()
                            && labels.keys().all(|k| probabilities.contains_key(k))
                    }
                    Question::Score(n) => {
                        probabilities.len() == *n
                            && (0..*n).all(|i| probabilities.contains_key(&i.to_string()))
                    }
                    _ => true,
                };
                if !labels_match {
                    return Err(
                        "answer probabilities differ from the requested labels or score levels"
                            .into(),
                    );
                }
            }
            if let Some(confidence) = answer.get("confidence") {
                if !(probability(confidence)
                    || matches!(question, Question::Box) && confidence.is_null())
                {
                    return Err("decision endpoint returned invalid confidence".into());
                }
            }
        }
        Ok(())
    }
}

fn select_model(body: &mut Value, selected: Option<&str>, provider: Provider) -> Result<()> {
    let object = body
        .as_object_mut()
        .ok_or("expected a decision request JSON object on stdin")?;
    let supplied = object
        .get("model")
        .map(|v| v.as_str().ok_or("model must be a string"))
        .transpose()?;
    if matches!((selected, supplied), (Some(a), Some(b)) if a != b) {
        return Err("the request model and --model disagree".into());
    }
    let default = match provider {
        Provider::Typesafe => Some("jev-1.14.0"),
        Provider::Venice => Some("jev-latest"),
        Provider::Openai => return Err("OpenAI Decisions uses a different protocol. For this command use --provider compatible with a Jev-compatible endpoint, or select typesafe or venice.".into()),
        Provider::Compatible => None,
    };
    let model = selected
        .or(supplied)
        .or(default)
        .filter(|s| !s.trim().is_empty())
        .ok_or("supply --model or a model field for this endpoint")?;
    if supplied.is_none() {
        object.insert("model".into(), Value::String(model.to_owned()));
    }
    Ok(())
}

pub(super) fn decide(endpoint: &Endpoint, model: Option<&str>, input: &[u8]) -> Result<Value> {
    let mut body = parse_json(input)?;
    let provider = endpoint.provider();
    select_model(&mut body, model, provider)?;
    let request = SystemOne::parse(&body, provider)?;
    let response = endpoint.decision(&body, request.image_header)?.success()?;
    request.check_answers(&response)?;
    Ok(response)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn request() -> Value {
        json!({
            "state": {"entries": ["Check the receipt in {scan}."]},
            "questions": {
                "signé?": {"type":"noul","criteria":{"true":["present"],"false":null}},
                "route": {"type":"choice","instructions":{"language":"en"},"criteria":{"desk":null,"archive":{"retention":7}}},
                "urgency": {"type":"score","instructions":null,"criteria":["low",["high"]]},
                "location": {"type":"box","instructions":"Locate the signature in {scan}."}
            },
            "assets":{"{scan}":{"type":"image","format":"png","data_base64":"iVBORw0KGgo="}},
            "client_extension": {"correlation":42}
        })
    }

    fn response() -> Value {
        json!({
            "model":"resolved-vision-model",
            "answers":{
                "signé?":{"type":"noul","noul":0.9},
                "route":{"type":"choice","choice":"desk","confidence":0.8,"probabilities":{"desk":0.8,"archive":0.2}},
                "urgency":{"type":"score","score":0.6,"confidence":0.6,"probabilities":{"0":0.4,"1":0.6},"legend":{"0":"low","1":["high"]}},
                "location":{"type":"box","confidence":null,"box":{"left":0,"right":0.7,"top":0.1,"bottom":1}}
            },
            "usage":{"input_tokens":37,"output_tokens":5,"cached_tokens":10},
            "provider_extension":{"request_id":"reference-123"}
        })
    }

    #[test]
    fn mixed_questions_accept_native_structured_content_and_typed_results() {
        let mut body = request();
        let original = body.clone();
        select_model(&mut body, Some("vision-revision"), Provider::Typesafe).unwrap();
        assert_eq!(body["client_extension"], original["client_extension"]);
        assert_eq!(body["questions"], original["questions"]);
        assert_eq!(body["state"], original["state"]);
        assert_eq!(body["model"], "vision-revision");
        let shape = SystemOne::parse(&body, Provider::Typesafe).unwrap();
        assert!(shape.image_header);
        let reply = response();
        shape.check_answers(&reply).unwrap();
        assert_eq!(reply["usage"]["cached_tokens"], 10);
    }

    #[test]
    fn model_precedence_preserves_named_models_and_custom_endpoints() {
        let mut body = json!({"model":"in-house:v3"});
        select_model(&mut body, None, Provider::Compatible).unwrap();
        select_model(&mut body, Some("in-house:v3"), Provider::Typesafe).unwrap();
        assert!(select_model(&mut body, Some("different"), Provider::Compatible).is_err());
        assert_eq!(body["model"], "in-house:v3");
        for (provider, expected) in [
            (Provider::Typesafe, "jev-1.14.0"),
            (Provider::Venice, "jev-latest"),
        ] {
            let mut body = json!({});
            select_model(&mut body, None, provider).unwrap();
            assert_eq!(body["model"], expected);
        }
        assert!(select_model(&mut json!({}), None, Provider::Compatible).is_err());
        assert!(select_model(&mut json!({}), Some("   "), Provider::Compatible).is_err());
        assert!(select_model(&mut json!({}), None, Provider::Openai).is_err());
        assert!(select_model(&mut json!({"model":42}), None, Provider::Typesafe).is_err());
    }

    #[test]
    fn documented_label_and_level_boundaries() {
        let labels = |n| {
            (0..n)
                .map(|i| (i.to_string(), Value::Null))
                .collect::<Object>()
        };
        for (n, valid) in [(0, false), (1, true), (255, true), (256, false)] {
            assert_eq!(
                Question::parse(&json!({"type":"choice","criteria":labels(n)})).is_ok(),
                valid
            );
        }
        for (n, valid) in [(0, false), (1, true), (10, true), (11, false)] {
            assert_eq!(
                Question::parse(&json!({"type":"score","criteria":vec!["level";n]})).is_ok(),
                valid
            );
        }
        for question in [
            json!({"type":"unknown"}),
            json!({"type":"choice","criteria":["wrong"]}),
            json!({"type":"score","criteria":[null]}),
            json!({"type":"box","criteria":{}}),
            json!({"type":"noul","instructions":1}),
            json!({"type":"noul","criteria":"maybe"}),
        ] {
            assert!(Question::parse(&question).is_err());
        }
    }

    #[test]
    fn inputs_require_shared_state_and_a_named_question_map() {
        let mut body = json!({"questions":{"flag":{"type":"noul"}}});
        for state in [
            json!(false),
            Value::Null,
            json!(0),
            json!("   "),
            json!([]),
            json!({}),
        ] {
            body["state"] = state;
            assert!(SystemOne::parse(&body, Provider::Compatible).is_err());
        }
        for state in [json!("text"), json!([3, 2, 1]), json!({"id":42})] {
            body["state"] = state;
            assert!(
                !SystemOne::parse(&body, Provider::Compatible)
                    .unwrap()
                    .image_header
            );
        }
        for q in [json!({}), json!([{"type":"noul"}]), Value::Null] {
            body["questions"] = q;
            assert!(SystemOne::parse(&body, Provider::Compatible).is_err());
        }
    }

    #[test]
    fn image_protocols_follow_provider_capabilities_and_require_inline_bytes() {
        let mut body = request();
        assert!(SystemOne::parse(&body, Provider::Venice).is_err());
        body["questions"]
            .as_object_mut()
            .unwrap()
            .remove("location");
        assert!(
            !SystemOne::parse(&body, Provider::Venice)
                .unwrap()
                .image_header
        );
        let mut venice = json!({"state":"receipt","questions":{"flag":{"type":"noul"}},"images":["data:image/png;base64,iVBORw0KGgo=",{"content_type":"image/jpeg","base64":"/9j/"}]});
        assert!(SystemOne::parse(&venice, Provider::Venice).is_ok());
        assert!(SystemOne::parse(&venice, Provider::Typesafe).is_err());
        for images in [
            json!(["https://example.invalid/image.png"]),
            json!([]),
            json!([{"content_type":"image/png","base64":"===="}]),
            json!(["data:image/gif;base64,AAAA"]),
        ] {
            venice["images"] = images;
            assert!(SystemOne::parse(&venice, Provider::Venice).is_err());
        }
        for assets in [
            json!({}),
            json!({"ref":{"part":"upload"}}),
            json!({"ref":{"url":"https://example.invalid/","format":"png","data_base64":"AAAA"}}),
        ] {
            body["assets"] = assets;
            assert!(SystemOne::parse(&body, Provider::Compatible).is_err());
        }
        let mut without_asset = request();
        without_asset.as_object_mut().unwrap().remove("assets");
        assert!(SystemOne::parse(&without_asset, Provider::Typesafe).is_err());
    }

    #[test]
    fn malformed_answer_metadata_types_ids_and_geometry_fail_closed() {
        let body = request();
        let shape = SystemOne::parse(&body, Provider::Compatible).unwrap();
        for (path, bad) in [
            ("/answers/signé?/noul", json!(1.1)),
            ("/answers/route/type", json!("noul")),
            ("/answers/route/choice", json!("nonexistent")),
            ("/answers/route/confidence", Value::Null),
            ("/answers/urgency/probabilities/0", json!(-1)),
            ("/answers/urgency/score", json!(2)),
            ("/answers/route/probabilities", json!({"other":1,"desk":0})),
            ("/answers/location/box/top", json!(1)),
            ("/answers/location/box/right", json!("0.5")),
        ] {
            let mut reply = response();
            *reply.pointer_mut(path).unwrap() = bad;
            assert!(shape.check_answers(&reply).is_err(), "{path}");
        }
        let mut reply = response();
        let answers = reply["answers"].as_object_mut().unwrap();
        let displaced = answers.remove("signé?").unwrap();
        answers.insert("unrequested".into(), displaced);
        assert!(shape.check_answers(&reply).is_err());
        reply["answers"]
            .as_object_mut()
            .unwrap()
            .remove("unrequested");
        assert!(shape.check_answers(&reply).is_err());
    }
}
