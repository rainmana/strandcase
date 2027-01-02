// SPDX-License-Identifier: Apache-2.0
//! A bounded load fits one atomic CREATE. Rebuild its expected graph on every
//! read so changing either the retained input or its projections fails closed.
use super::{Batch, FORMAT, MAX_INPUT, RangePin, Result, sha256};
use db::{HelixDB, cypher::Request};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

struct Node {
    label: String,
    fields: Value,
}

struct Edge {
    from: usize,
    kind: String,
    to: usize,
    fields: Value,
}

pub(super) struct Graph<'a> {
    load: &'a str,
    digest: String,
    nodes: Vec<Node>,
    edges: Vec<Edge>,
    row_pins: Vec<RangePin>,
    fact_pins: Vec<RangePin>,
}

fn key(value: &str) -> Result<()> {
    if value.is_empty()
        || value.len() > 256
        || value.trim() != value
        || value.contains(char::is_control)
    {
        return Err("invalid or oversized identifier or entity name".into());
    }
    Ok(())
}

// Only these names enter the query grammar. All values use bound parameters.
// Reserve protocol and projection fields even if no current graph uses them.
fn identifier(value: &str) -> Result<()> {
    let lower = value.to_ascii_lowercase();
    if !value.starts_with(|c: char| c.is_ascii_alphabetic())
        || value.len() > 64
        || !value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_')
        || lower.starts_with("foundry")
        || lower.starts_with("strandcase")
        || matches!(lower.as_str(), "name" | "norm_name" | "entity_key")
    {
        return Err("invalid or reserved graph identifier".into());
    }
    Ok(())
}

impl<'a> Graph<'a> {
    fn node(&mut self, label: &str, mut fields: Value) -> usize {
        let slot = self.nodes.len();
        fields["foundry_load"] = json!(self.load);
        fields["strandcase_slot"] = json!(slot);
        self.nodes.push(Node {
            label: label.to_owned(),
            fields,
        });
        slot
    }

    fn edge(&mut self, from: usize, kind: &str, to: usize, mut fields: Value) {
        fields["foundry_load"] = json!(self.load);
        self.edges.push(Edge {
            from,
            kind: kind.to_owned(),
            to,
            fields,
        });
    }

    pub(super) fn build(batch: &'a Batch) -> Result<Self> {
        key(&batch.load)?;
        key(&batch.ontology_version)?;
        if batch.sources.len() > 64
            || batch.entities.len() > 128
            || !(1..=128).contains(&(batch.rows.len() + batch.facts.len()))
        {
            return Err("expected up to 64 sources, 128 entities and 1–128 citations".into());
        }
        let original = serde_json::to_string(batch)?;
        if original.len() > MAX_INPUT {
            return Err("canonical batch exceeds 1 MiB".into());
        }
        let digest = sha256(&serde_json::to_vec(&(FORMAT, batch))?);
        let mut graph = Self {
            load: &batch.load,
            digest,
            nodes: vec![],
            edges: vec![],
            row_pins: vec![],
            fact_pins: vec![],
        };
        let marker = graph.node("FoundryLoad", json!({
            "ontology_version":batch.ontology_version, "deleting":false,
            "strandcase_format":FORMAT, "strandcase_batch":original, "strandcase_sha256":graph.digest,
        }));
        let mut sources = BTreeMap::new();
        for source in &batch.sources {
            key(&source.id)?;
            let entry = (source, sha256(source.text.as_bytes()));
            if sources.insert(&source.id, entry).is_some() {
                return Err("duplicate source ID".into());
            }
        }
        let mut entities = BTreeMap::new();
        let mut names = BTreeSet::new();
        for entity in &batch.entities {
            key(&entity.id)?;
            key(&entity.name)?;
            identifier(&entity.kind)?;
            let norm = entity.name.to_lowercase();
            let id = format!("{}\u{1f}{}", entity.kind, norm);
            let slot = graph.node(&entity.kind, json!({"name":entity.name, "norm_name":norm}));
            if !names.insert(id.clone()) || entities.insert(&entity.id, (slot, id)).is_some() {
                return Err("duplicate entity ID or ambiguous name within a type".into());
            }
        }
        let mut keys = BTreeMap::new();
        let mut mappings = BTreeMap::new();
        for row in &batch.rows {
            identifier(&row.property)?;
            key(&row.mapping)?;
            key(&row.mapping_version)?;
            if mappings
                .insert(&row.mapping, (&row.mapping_version, &row.citation.source))
                .is_some_and(|old| old != (&row.mapping_version, &row.citation.source))
            {
                return Err("one mapping refers to different versions or sources".into());
            }
            key(&row.row_key)?;
            let (entity, id) = entities.get(&row.entity).ok_or("unknown row entity")?;
            let value = &mut graph.nodes[*entity].fields;
            if value.get(&row.property).is_some() || !(0.0..=1.0).contains(&row.confidence) {
                return Err("duplicate property or invalid row confidence".into());
            }
            value[&row.property] = json!(row.value);
            let c = &row.citation;
            let (source, digest) = sources.get(&c.source).ok_or("unknown row source")?;
            let pin = c.pin(source, digest)?;
            let mut evidence = serde_json::to_value(&pin)?;
            graph.row_pins.push(pin);
            let position = (c.start, c.end);
            let locator = (&c.source, &row.mapping, &row.row_key);
            if keys
                .insert(locator, position)
                .is_some_and(|old| old != position)
            {
                return Err("one row key refers to multiple byte ranges".into());
            }
            evidence["row_hash"] = evidence["range_sha256"].clone();
            evidence["row_entity"] = json!(id);
            evidence["source"] = json!(c.source);
            evidence["mapping"] = json!(row.mapping);
            evidence["mapping_version"] = json!(row.mapping_version);
            evidence["snapshot"] = json!(format!("sha256:{digest}"));
            evidence["row_key"] = json!(row.row_key);
            evidence["props"] = json!([row.property]);
            evidence["confidence"] = json!(row.confidence);
            let slot = graph.node("FoundryEvidence", evidence);
            graph.edge(slot, "FOUNDRY_ABOUT", *entity, json!({}));
        }
        let mut sections = BTreeMap::new();
        let mut links = BTreeSet::new();
        for fact in &batch.facts {
            identifier(&fact.link)?;
            let (subject, from) = entities.get(&fact.subject).ok_or("unknown subject")?;
            let (object, to) = entities.get(&fact.object).ok_or("unknown object")?;
            if !(0.0..=1.0).contains(&fact.confidence) {
                return Err("invalid fact confidence".into());
            }
            let c = &fact.citation;
            let (source, digest) = sources.get(&c.source).ok_or("unknown document")?;
            let pin = c.pin(source, digest)?;
            let mut evidence = serde_json::to_value(&pin)?;
            graph.fact_pins.push(pin);
            let section = *sections.entry(&c.source).or_insert_with(|| {
                let doc = graph.node(
                    "FoundryDocument",
                    json!({"doc_id":source.id, "content_hash":digest}),
                );
                let slot = graph.node(
                    "FoundrySection",
                    json!({
                        "doc_id":source.id, "ordinal":0, "text":source.text,
                        "start":0, "end":source.text.len(),
                    }),
                );
                graph.edge(slot, "FOUNDRY_IN_DOCUMENT", doc, json!({}));
                slot
            });
            let fact_key = sha256(&serde_json::to_vec(&(
                "strandcase.fact.v1",
                graph.load,
                from,
                &fact.link,
                to,
            ))?);
            if links.insert(fact_key.clone()) {
                graph.edge(*subject, &fact.link, *object, json!({"fact_key":fact_key}));
            }
            evidence["fact_key"] = json!(fact_key);
            evidence["link"] = json!(fact.link);
            evidence["doc_id"] = json!(c.source);
            evidence["start"] = json!(c.start);
            evidence["end"] = json!(c.end);
            evidence["quote"] = json!(c.quote);
            evidence["confidence"] = json!(fact.confidence);
            // Contract 4.35 requires these columns, even for caller-supplied facts.
            for field in ["model", "verifier", "prompt_version"] {
                evidence[field] = json!("");
            }
            let slot = graph.node("FoundryEvidence", evidence);
            graph.edge(slot, "FOUNDRY_FROM_SECTION", section, json!({}));
        }
        let labels: BTreeSet<_> = graph.nodes.iter().map(|n| &n.label).collect();
        let edges: BTreeSet<_> = graph.edges.iter().map(|e| &e.kind).collect();
        graph.nodes[marker].fields["node_labels"] = json!(labels);
        graph.nodes[marker].fields["edge_labels"] = json!(edges);
        Ok(graph)
    }

    fn create(&self) -> Result<Request> {
        let mut parameters = serde_json::Map::new();
        let mut properties = |fields: &Value| {
            let mut fields_sql = Vec::new();
            for (name, value) in fields.as_object().expect("internal property map") {
                let param = format!("p{}", parameters.len());
                fields_sql.push(format!("`{name}`:${param}"));
                parameters.insert(param, value.clone());
            }
            fields_sql.join(",")
        };
        let mut patterns = Vec::new();
        for (i, n) in self.nodes.iter().enumerate() {
            patterns.push(format!(
                "(n{i}:`{}` {{{}}})",
                n.label,
                properties(&n.fields)
            ));
        }
        for e in &self.edges {
            patterns.push(format!(
                "(n{})-[:`{}` {{{}}}]->(n{})",
                e.from,
                e.kind,
                properties(&e.fields),
                e.to
            ));
        }
        Ok(serde_json::from_value(json!({
            "query": format!("CREATE {}", patterns.join(",")), "parameters": parameters,
        }))?)
    }

    pub(super) async fn commit(&self, db: &HelixDB) -> Result<Value> {
        let stored = nodes(db, self.load).await?;
        let created = stored.is_empty();
        if created {
            if !edges(db, self.load).await?.is_empty() {
                return Err("cannot create a load over orphaned edges".into());
            }
            db.cypher(self.create()?).await?;
        } else {
            self.verify(db, &stored).await?;
        }
        Ok(json!({"created":created, "load":self.load, "sha256":self.digest}))
    }

    // Helix node IDs are engine-local. Use the stable slot only after verifying
    // its unique membership, label and exact properties in the requested load.
    async fn verify(&self, db: &HelixDB, rows: &[Vec<Value>]) -> Result<()> {
        let mut ids = BTreeMap::new();
        let mut seen = BTreeSet::new();
        for row in rows {
            let node = &row[0];
            let props = &node["properties"];
            let slot = props["strandcase_slot"]
                .as_u64()
                .ok_or("missing node slot")? as usize;
            let expected = self.nodes.get(slot).ok_or("unexpected graph node")?;
            let id = node["id"].as_str().ok_or("missing graph ID")?;
            if !seen.insert(slot)
                || ids.insert(id, slot).is_some()
                || node["labels"] != json!([expected.label])
                || *props != expected.fields
            {
                return Err(
                    "load conflicts with stored evidence or graph integrity check failed".into(),
                );
            }
        }
        if seen.len() != self.nodes.len() {
            return Err("missing evidence nodes".into());
        }
        let mut expected: BTreeMap<_, _> = self
            .edges
            .iter()
            .map(|e| ((e.from, e.kind.as_str(), e.to), &e.fields))
            .collect();
        let edges = edges(db, self.load).await?;
        for row in &edges {
            let edge = &row[0];
            let endpoint = |key: &str| {
                edge[key]
                    .as_str()
                    .and_then(|id| ids.get(id))
                    .copied()
                    .ok_or("edge leaves load")
            };
            let key = (
                endpoint("start")?,
                edge["type"].as_str().ok_or("missing edge type")?,
                endpoint("end")?,
            );
            if expected.remove(&key) != Some(&edge["properties"]) {
                return Err("unexpected or modified evidence edge".into());
            }
        }
        if !expected.is_empty() {
            return Err("missing evidence edges".into());
        }
        Ok(())
    }
}

// Include links attached to either end of a load. A foreign or untagged
// edge can otherwise change which section the upstream reader follows.
async fn edges(db: &HelixDB, load: &str) -> Result<Vec<Vec<Value>>> {
    let query = serde_json::from_value(json!({
        "query": "MATCH (a)-[e]->(b) WHERE a.foundry_load=$load OR e.foundry_load=$load OR b.foundry_load=$load RETURN e",
        "parameters": {"load": load},
    }))?;
    Ok(db.cypher(query).await?.rows)
}

async fn nodes(db: &HelixDB, load: &str) -> Result<Vec<Vec<Value>>> {
    let query = serde_json::from_value(json!({
        "query": "MATCH (n {foundry_load:$load}) RETURN n",
        "parameters": {"load": load},
    }))?;
    Ok(db.cypher(query).await?.rows)
}

pub(super) async fn read(db: &HelixDB, load: &str, expected: Option<&str>) -> Result<Value> {
    key(load)?;
    let rows = nodes(db, load).await?;
    let marker = rows
        .iter()
        .map(|r| &r[0]["properties"])
        .find(|n| n["strandcase_format"] == FORMAT)
        .ok_or("no native batch for this load")?;
    let batch: Batch = serde_json::from_str(
        marker["strandcase_batch"]
            .as_str()
            .ok_or("missing original batch")?,
    )?;
    let graph = Graph::build(&batch)?;
    if graph.load != load || expected.is_some_and(|pin| pin != graph.digest) {
        return Err("load does not match the requested receipt".into());
    }
    graph.verify(db, &rows).await?;
    Ok(json!({
        "sha256": graph.digest, "batch": batch,
        "pins": {"rows": graph.row_pins, "facts": graph.fact_pins},
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Batch {
        serde_json::from_str(include_str!("../../fixtures/evidence.json")).unwrap()
    }

    #[test]
    fn pins_distinguish_originals_from_matching_excerpts() {
        let mut batch = fixture();
        let fact = &batch.facts[0];
        let first = fact.citation.verify(&batch.sources[1]).unwrap();
        assert_eq!((first.byte_offset, first.byte_length), (10, 28));
        batch.sources[1].text.push_str("Next paragraph.");
        let second = fact.citation.verify(&batch.sources[1]).unwrap();
        assert_eq!(first.range_sha256, second.range_sha256);
        assert_ne!(first.source_sha256, second.source_sha256);
        // Stored CSV ranges cover the original record terminator.
        batch.sources[0].text = batch.sources[0].text.replace("\r\n", "\n");
        assert!(Graph::build(&batch).is_err());
    }

    #[test]
    fn refuses_invalid_spans_even_after_a_valid_row() {
        for (start, end) in [(2, 38), (38, 10), (10, 10), (10, usize::MAX), (9, 38)] {
            let mut batch = fixture();
            let c = &mut batch.facts[0].citation;
            c.start = start;
            c.end = end;
            assert!(Graph::build(&batch).is_err());
        }
        let mut batch = fixture();
        batch.facts[0].citation.quote = "Something missing".into();
        assert!(Graph::build(&batch).is_err());
    }

    #[test]
    fn rejects_ambiguous_bindings_and_foreign_references() {
        let mut batch = fixture();
        batch.sources[1].id = "lab_table".into();
        assert!(Graph::build(&batch).is_err());
        let mut batch = fixture();
        batch.entities[1].kind = "Lab".into();
        batch.entities[1].name = "FIR LAB".into();
        assert!(Graph::build(&batch).is_err());
        let mut batch = fixture();
        batch.facts[0].object = "missing".into();
        assert!(Graph::build(&batch).is_err());
        let mut batch = fixture();
        let mut other = fixture().rows.pop().unwrap();
        other.property = "country".into();
        other.citation.quote = "Fir Lab".into();
        other.citation.start = 16;
        other.citation.end = 23;
        batch.rows.push(other);
        assert!(Graph::build(&batch).is_err());
    }

    #[test]
    fn writes_multiple_citations_for_one_relationship_without_repeating_it() {
        let mut batch = fixture();
        let mut second = fixture().facts.pop().unwrap();
        second.citation.source = "note".into();
        second.citation.start = 0;
        second.citation.end = second.citation.quote.len();
        let mut note = fixture().sources.pop().unwrap();
        note.id = "note".into();
        note.text = second.citation.quote.clone();
        batch.sources.push(note);
        batch.facts.push(second);
        let graph = Graph::build(&batch).unwrap();
        assert_eq!(
            graph.edges.iter().filter(|e| e.kind == "supports").count(),
            1
        );
        assert_eq!(graph.fact_pins.len(), 2);
        assert_ne!(
            graph.fact_pins[0].source_sha256,
            graph.fact_pins[1].source_sha256
        );
    }

    #[test]
    fn values_are_bound_and_identifiers_cannot_replace_protocol_fields() {
        let mut batch = fixture();
        batch.entities[0].name = "O'Brien `lab` β".into();
        let request = Graph::build(&batch).unwrap().create().unwrap();
        assert!(!request.query.contains("O'Brien"));
        for invalid in [
            "entity_key",
            "norm_name",
            "foundry_tx",
            "strandcase_slot",
            "a`b",
        ] {
            batch.rows[0].property = invalid.into();
            assert!(Graph::build(&batch).is_err());
        }
    }

    #[test]
    fn confidence_survives_json_decoding_and_stays_in_range() {
        let text =
            include_str!("../../fixtures/evidence.json").replace("0.98", "0.44130429217330325");
        let mut batch: Batch = serde_json::from_str(&text).unwrap();
        assert_eq!(batch.facts[0].confidence, 0.44130429217330325);
        batch.facts[0].confidence = 1.1;
        assert!(Graph::build(&batch).is_err());
    }
}
