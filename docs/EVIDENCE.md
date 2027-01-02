# Native graph evidence

The `strandcase evidence` commands save resolved entities, properties and relationships with their original text in embedded HelixDB. They work offline without a model, running server, MySQL, Linux guest or helper executable. This is the first storage step toward a native agent. The full Foundry workspace still uses its existing agent.

## Try a round trip

Use a **new, private directory** separate from any workspace. From the repository root, run the following with a database-enabled Strandcase build on your PATH.

```sh
strandcase evidence put --data-dir ./evidence < native/fixtures/evidence.json
strandcase evidence get --data-dir ./evidence --load trial
```

On Windows, use Command Prompt for the input redirection. Keep the SHA-256 from the first command in a separate, trusted location. To check against that specific receipt later, run `strandcase evidence get --data-dir ./evidence --load trial --expect-sha256 HEX`, replacing `HEX` with the 64 lowercase hex digits.

The [example batch](../native/fixtures/evidence.json) describes Fir Lab once. A CSV row supplies its city, West. A separate Markdown source supports its relationship to Oak School. The two citations survive independently.

| Citation | Source | UTF-8 bytes | What reopens |
| --- | --- | --- | --- |
| City property | `lab_table`, mapping `labs`, row `a` | [14, 30) | `a,Fir Lab,West` including the original CRLF |
| Relationship | `fixture.md`, section 0 | [10, 38) | “Fir Lab supports Oak School.” after “Résumé: ” |

`put` returns the load ID, SHA-256 and `created`. An identical retry returns the same digest and `created: false`. Changing any source, claim, confidence or ordering requires a new load ID. JSON object field order and whitespace outside the source strings do not affect identity. The digest covers the versioned, typed Rust serialization of the batch. It differs from the hash of the input JSON file.

`get` returns the verified `batch`, its `sha256` and parallel `pins.rows` and `pins.facts` arrays. Each pin includes `source_sha256`, `range_sha256`, `byte_offset` and `byte_length`. A missing node, changed property, extra link into another load, invalid byte range or wrong expected receipt causes an error before any evidence reaches stdout. The optional external digest helps detect replacement of the graph and its internal receipt together. A checksum alone cannot authenticate a source or establish the truth of a claim.

## Current scope

- Send a complete, already resolved JSON batch on stdin. A caller supplies the row key, mapping/version, string property value, entity IDs, relationship and confidence. Each citation must exactly match the original bytes from `start` inclusive to `end` exclusive, on UTF-8 character boundaries. An exact quote can still omit important context. Use the full original to review it.
- A document occupies one section. IDs are local to a load. Entity names must be unique after lowercasing within a type. Graph identifiers use ASCII letters, digits and underscores, begin with a letter and have at most 64 bytes. Names starting with Foundry or Strandcase and reserved graph fields are unavailable. Each property has one value. Distinct passages may support the same relationship.
- The preview accepts at most 1 MiB of input and compact batch JSON, 64 sources, 128 entities and 128 citations in total. The graph uses one atomic write per load. Reopening rebuilds the expected graph and checks its nodes and edges. This intentionally favors verification of small loads over high-volume ingestion.
- The directory shares the lock used by `strandcase serve`. Stop the server before using either evidence command. The original texts are stored locally in plaintext and `get` prints them. Treat the directory and any captured output as sensitive. Starting `serve` exposes that directory to local clients with write access.
- Raw CSV mapping, entity resolution, model extraction, large-file streaming, PDF page navigation, history reconciliation and workspace permissions remain separate work. Use the [existing portable agent](AGENT.md) for PDF drafts and revisions. No live workspace migration runs here.

## What comes from Tinybrain

[Tinybrain Beta 8](https://github.com/rainmana/tinybrain/tree/261607a07e5fc2be914b104024a799d8ebcf7c59/v4) already pairs [atomic observation writes and exact retries](https://github.com/rainmana/tinybrain/blob/261607a07e5fc2be914b104024a799d8ebcf7c59/v4/src/store/ingest.rs#L82-L99) with [verified whole-source and range digests](https://github.com/rainmana/tinybrain/blob/261607a07e5fc2be914b104024a799d8ebcf7c59/v4/src/findings/subjects/code.rs#L182-L224). Strandcase applies these ideas to arbitrary UTF-8 ranges for both table and document evidence. Its graph projection uses the existing HelixDB dependency. Tinybrain’s v4 executable and its patched storage stack stay independent. [Attribution](../NOTICE)

## Verification

The [packaged test](../native/smoke.py) checks the saved bytes and both SHA-256 values independently in Python, replays the original, refuses a changed batch, saves a second load, and tests the directory lock and deliberate graph changes.

```sh
cargo test --locked --manifest-path desktop/Cargo.toml -p strandcase-native --lib
python native/smoke.py desktop/target/release/strandcase
```

Linux CI also runs the [reference reader test](../native/smoke_evidence_agent.py) with the pinned HelixDB 0.1.5 server and Foundry’s generated Go client. It writes with native Rust, restarts the graph using `serve`, then calls the upstream 4.35.0 Read RPC without a model. The check requires the exact entity ID, table row locator and Markdown quotation, including confidence and byte offsets. This verifies one read path. The rest of the agent protocol and its write lifecycle remain unverified.

```sh
python3 native/smoke_evidence_agent.py /path/to/strandcase /path/to/ontology-agent
```
