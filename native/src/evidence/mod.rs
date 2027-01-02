// SPDX-License-Identifier: Apache-2.0
//! Immutable, resolved loads for the native agent. No network or model client.
//! Adapts Tinybrain v4's original-byte receipts and source/range checks. See NOTICE.
mod graph;

use std::fs;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use db::{HelixDB, HelixDbSource};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use server::ServerResult as Result;
use sha2::{Digest, Sha256};

const MAX_INPUT: usize = 1024 * 1024;
const FORMAT: &str = "strandcase.evidence.v1";

#[derive(clap::Subcommand)]
pub(super) enum Command {
    /// Read a resolved JSON batch on stdin. An identical retry returns the original receipt.
    Put {
        /// Dedicated evidence directory. Start with an empty directory.
        #[arg(long)]
        data_dir: PathBuf,
    },
    /// Recheck the graph and every cited byte before returning the original JSON batch.
    Get {
        #[arg(long)]
        data_dir: PathBuf,
        #[arg(long)]
        load: String,
        /// Also require the SHA-256 from a previously saved receipt.
        #[arg(long)]
        expect_sha256: Option<String>,
    },
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Batch {
    pub load: String,
    pub ontology_version: String,
    pub sources: Vec<Source>,
    pub entities: Vec<Entity>,
    pub rows: Vec<Row>,
    pub facts: Vec<Fact>,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Source {
    pub id: String,
    pub text: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Entity {
    pub id: String,
    pub kind: String,
    pub name: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Row {
    pub entity: String,
    pub property: String,
    pub value: String,
    pub mapping: String,
    pub mapping_version: String,
    pub row_key: String,
    pub confidence: f64,
    pub citation: Citation,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Fact {
    pub subject: String,
    pub link: String,
    pub object: String,
    pub confidence: f64,
    pub citation: Citation,
}

/// Half-open UTF-8 byte range within an immutable original, including any CRLF.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Citation {
    pub source: String,
    pub start: usize,
    pub end: usize,
    pub quote: String,
}

/// Byte coordinates are relative to the original source, never a normalized copy.
#[derive(Serialize)]
pub struct RangePin {
    pub source_sha256: String,
    pub range_sha256: String,
    pub byte_offset: usize,
    pub byte_length: usize,
}

fn sha256(bytes: &[u8]) -> String {
    use std::fmt::Write;
    let mut hex = String::with_capacity(64);
    for byte in Sha256::digest(bytes) {
        write!(&mut hex, "{byte:02x}").expect("write to String");
    }
    hex
}

impl Citation {
    /// Check even a standalone citation without starting a database.
    pub fn verify(&self, source: &Source) -> Result<RangePin> {
        self.pin(source, &sha256(source.text.as_bytes()))
    }

    fn pin(&self, source: &Source, source_sha256: &str) -> Result<RangePin> {
        if self.quote.is_empty()
            || self.source != source.id
            || source.text.get(self.start..self.end) != Some(&self.quote)
        {
            return Err("citation must exactly match a nonempty UTF-8 byte range".into());
        }
        Ok(RangePin {
            source_sha256: source_sha256.to_owned(),
            range_sha256: sha256(self.quote.as_bytes()),
            byte_offset: self.start,
            byte_length: self.end - self.start,
        })
    }
}

fn marker(root: &Path) -> PathBuf {
    root.join(".strandcase-evidence-v1")
}

// Hold the same OS lock as 'serve' throughout the lookup, comparison, write and close.
// Never initialize an evidence store on top of an existing workspace or other database.
async fn open(root: &Path, create: bool) -> Result<(fs::File, HelixDB)> {
    if !create && !marker(root).is_file() {
        return Err("no native evidence store in this directory".into());
    }
    let lock = super::lock_data_dir(root)?;
    if !marker(root).is_file() {
        for entry in fs::read_dir(root)? {
            if entry?.file_name() != ".strandcase.lock" {
                return Err("use an empty directory dedicated to native evidence".into());
            }
        }
        fs::File::create_new(marker(root))?.sync_all()?;
    }
    let source = HelixDbSource::Disk {
        root: root.to_owned(),
        database: "db/".into(),
    };
    let db = if create {
        HelixDB::open(source).await?
    } else {
        HelixDB::open_reader(source).await?
    };
    Ok((lock, db))
}

/// Commit an entire immutable load, or verify that an earlier attempt already committed it.
pub async fn put(root: &Path, batch: &Batch) -> Result<Value> {
    let graph = graph::Graph::build(batch)?;
    let (_lock, db) = open(root, true).await?;
    let result = graph.commit(&db).await;
    db.close().await?;
    result
}

/// Return no evidence unless all original bytes, graph records and links verify.
pub async fn get(root: &Path, load: &str, expect_sha256: Option<&str>) -> Result<Value> {
    let (_lock, db) = open(root, false).await?;
    let result = graph::read(&db, load, expect_sha256).await;
    db.close().await?;
    result
}

pub(super) fn run(command: Command) -> Result<()> {
    let runtime = tokio::runtime::Runtime::new()?;
    let result = match command {
        Command::Put { data_dir } => {
            let mut input = Vec::new();
            io::stdin()
                .lock()
                .take(MAX_INPUT as u64 + 1)
                .read_to_end(&mut input)?;
            if input.len() > MAX_INPUT {
                return Err("evidence input exceeds 1 MiB".into());
            }
            let batch: Batch = serde_json::from_slice(&input)?;
            runtime.block_on(put(&data_dir, &batch))?
        }
        Command::Get {
            data_dir,
            load,
            expect_sha256,
        } => runtime.block_on(get(&data_dir, &load, expect_sha256.as_deref()))?,
    };
    let mut stdout = io::stdout().lock();
    serde_json::to_writer(&mut stdout, &result)?;
    writeln!(stdout)?;
    Ok(())
}
