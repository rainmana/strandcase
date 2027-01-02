# Changes to the upstream projects

Strandcase contributors modified Helix Foundry and HelixDB for local installation. The imports retain their upstream histories, licenses, copyright notices and bundled asset notices.

| Imported project | Source revision |
| --- | --- |
| Helix Foundry | [17144c453f39d2ad3bace1f499543dda01791dfa](https://github.com/HelixDB/helix-foundry/tree/17144c453f39d2ad3bace1f499543dda01791dfa) |
| HelixDB | [76904050cc5d8ef925e182e518bc01c30208628f](https://github.com/HelixDB/helix-db/tree/76904050cc5d8ef925e182e518bc01c30208628f) |

Foundry changes remove application analytics, session replay, signup attribution, usage-triggered GitHub checks and the forwarding endpoint. A patch to the MIT-licensed Next.js framework removes its event sender and identifier storage. The managed macOS site also skips the framework’s process-title change to keep the Node helper from registering with Launch Services. HelixDB also merged the dependency-only Next.js and Vite security update. [Upstream contribution](https://github.com/HelixDB/helix-foundry/pull/441) The reference Compose configuration disables upstream image reporting and SeaweedFS master usage reporting. The local onboarding prompt describes Strandcase workspace startup and private owner authentication. The local Foundry review page can evaluate one held relationship and its verified source quotation through a user-selected System One model. The owner service checks the current load and exact quotation before sending them. Foundry’s existing settlement path records the analyst’s decision. The local file upload path can store verified plain text before a model is configured when no live or current ontology load reads the target set. The read service supports an explicitly selected local title model when a workspace has no general AI setting. Foundry Assistant negotiates an output-limit parameter with compatible providers while preserving its per-turn budget. The fork adds an optional native Ollama title server, a title-role capability check and tests against the public gRPC contract. Strandcase regenerated the embedded MCP Apps view and adjusted the associated tests.

The portable agent drafts reviewable ontology versions from local text documents and text-based PDFs using Foundry’s standard PDF reader. Owners can follow a verified quotation to its physical page in the original PDF. The portable agent previews and saves offline changes to whether an extraction rule can create entities. Its child versions retain the parent’s cited passages and document set. The version page shows which entity creation settings changed relative to the saved parent. The version API withholds the portable agent’s source passages from ontology grantees. The desktop and owner API support draft review and read-only workflow history in the local workspace. The PDF viewer incorporates Helix Foundry’s fixes for reopening a document while the previous one closes and for restarting a failed worker. [Upstream worker lifetime fix](https://github.com/HelixDB/helix-foundry/commit/f985771d429d) · [Upstream worker recovery fix](https://github.com/HelixDB/helix-foundry/commit/8baca92da341)

The standalone [native evidence store](docs/EVIDENCE.md) adapts Tinybrain’s original-byte and range verification design to Strandcase’s embedded HelixDB. It adds the evidence CLI and read compatibility tests. The existing workspace keeps its current ingestion path.

The optional Turso build stores local MCP confirmations under the private workspace lock. It shares the owner and request checks with the MySQL backend. A connector sync queue and its tests cover concurrent claims and recovery while live workers continue to use MySQL. [Storage port](docs/TURSO.md)

In the Apple guest configuration, Foundry routes per-operation graph callbacks and four local Ollama API operations through private workspace sockets. The standard native workspace keeps its original callback transport.

HelixDB changes remove the metrics crate, the CLI exporter and query reporting. The server’s loopback HTTP interface checks request authorities and browser origins. CLI documentation and tests describe these changes.

## Generated files and dependency metadata

Strandcase modified the following files. This notice also identifies the modifications to formats that carry generated content or require an exact machine-readable representation.

| File | Modification by Strandcase contributors |
| --- | --- |
| [Foundry package manifest](upstream/foundry/package.json) | Removed the product tracking SDK and registered the pinned Next.js patch. |
| [Foundry dependency lock](upstream/foundry/pnpm-lock.yaml) | Removed the tracking SDK. Pinned Next.js 16.4.6 with the Strandcase telemetry and macOS process-title changes and updated the Vite dependency used by Vitest to 8.3.8 for upstream security fixes. |
| [Foundry Go modules](upstream/foundry/backend/go.mod) and [checksums](upstream/foundry/backend/go.sum) | Pinned the optional embedded Turso driver, platform libraries and purego. |
| [Foundry MCP Apps view](upstream/foundry/backend/integration/apps/answer.html) | Regenerated the embedded HTML, script and style from the modified frontend. Its byte-for-byte reproduction is covered by the MCP Apps test. |
| [HelixDB workspace lock](upstream/helix-db/Cargo.lock) | Recorded the modified workspace dependency graph. |
| [HelixDB database fuzz lock](upstream/helix-db/crates/db/fuzz/Cargo.lock) | Updated the fuzz workspace’s locked database dependencies. |
| [HelixDB testkit fuzz lock](upstream/helix-db/crates/db-testkit/fuzz/Cargo.lock) | Updated the testkit fuzz workspace’s locked dependencies. |

## File inventory

The paths below are relative to each imported tree. They describe the changes since the original integration commit `67958e493`. New components outside the imported trees are described in the project [README](README.md).

### Helix Foundry

<details>
<summary>Modified · 190 files</summary>

```text
AGENTS.md
Dockerfile
README.md
backend/agent/agent_test.go
backend/agent/llm/chat.go
backend/agent/llm/responses.go
backend/agent/loop.go
backend/ai/agent.go
backend/ai/deployment.go
backend/ai/resolve.go
backend/api/ai.go
backend/api/automations.go
backend/api/automations_test.go
backend/api/documents.go
backend/api/loads.go
backend/api/ontologies_test.go
backend/api/ontology.go
backend/api/ontology_generations.go
backend/cmd/foundry/config.go
backend/cmd/foundry/config_test.go
backend/cmd/foundry/run.go
backend/cmd/foundry/secrets.go
backend/cmd/foundry/secrets_test.go
backend/config/config.go
backend/config/config_test.go
backend/go.mod
backend/go.sum
backend/graphproxy/graphproxy.go
backend/graphproxy/readonly.go
backend/integration/apps/answer.html
backend/integration/foundry.go
backend/integration/foundry_automations_test.go
backend/integration/service.go
backend/local/directory/confirmations.go
backend/local/directory/confirmations_test.go
backend/local/directory/store.go
backend/local/integration.go
backend/local/integration_test.go
backend/ontologyagent/generator.go
backend/pkg/id/id.go
backend/services/foundry-read/read.go
backend/services/foundry-read/read_test.go
backend/services/foundry-read/service.go
backend/services/foundry-read/title.go
backend/store/foundry_documents.go
backend/store/foundry_revise_test.go
backend/store/model/foundry.go
backend/store/model/ontology_generation.go
backend/store/ontology_generations.go
backend/store/ontology_generations_test.go
backend/store/ontology_versions.go
backend/store/store.go
backend/store/unimplemented.go
backend/workers/foundry-ontology-worker/revise.go
backend/workers/foundry-ontology-worker/revise_test.go
backend/workers/foundry-ontology-worker/task.go
local/.env.example
local/README.md
local/compose.yaml
mock/routes/documents.ts
next.config.ts
package.json
playwright.config.ts
pnpm-lock.yaml
src/app/(app)/[...slug]/client.tsx
src/app/(app)/[...slug]/page.tsx
src/app/(app)/layout.tsx
src/app/(app)/page.tsx
src/server/agent-context.ts
src/server/config.ts
src/server/local.ts
src/server/papi-allowlist.ts
src/server/papi-handler.ts
src/server/password.ts
src/shared/github-star.ts
src/shared/wfe.ts
src/web/api.ts
src/web/areas/agent/dock.tsx
src/web/areas/agent/queries.ts
src/web/areas/agent/runtime-settings.tsx
src/web/areas/automations/impact.tsx
src/web/areas/automations/queries.ts
src/web/areas/automations/review.tsx
src/web/areas/dashboards/index.tsx
src/web/areas/dashboards/library.tsx
src/web/areas/dashboards/pin-visual.tsx
src/web/areas/dashboards/publish.tsx
src/web/areas/dashboards/queries.ts
src/web/areas/dashboards/sidebar.tsx
src/web/areas/data/connect-callback.tsx
src/web/areas/data/connection-form.tsx
src/web/areas/data/connection.tsx
src/web/areas/data/data-api.ts
src/web/areas/data/document.tsx
src/web/areas/data/event-source-form.tsx
src/web/areas/data/event-source-page.tsx
src/web/areas/data/event-source-send.tsx
src/web/areas/data/github-install-step.tsx
src/web/areas/data/request-connector.tsx
src/web/areas/data/sign-in.tsx
src/web/areas/data/sign-ins.ts
src/web/areas/data/slack-status.tsx
src/web/areas/data/tree.tsx
src/web/areas/data/upload.tsx
src/web/areas/documents/document-view.tsx
src/web/areas/documents/documents-api.ts
src/web/areas/documents/model.ts
src/web/areas/documents/pdf.tsx
src/web/areas/documents/sets.tsx
src/web/areas/documents/uploads.tsx
src/web/areas/explore/explorer/DatabaseExplorer.tsx
src/web/areas/ontology/agent-setup.tsx
src/web/areas/ontology/ask-start.tsx
src/web/areas/ontology/ask.tsx
src/web/areas/ontology/founder-suggestions.tsx
src/web/areas/ontology/generate-parts.tsx
src/web/areas/ontology/generate.tsx
src/web/areas/ontology/generations.tsx
src/web/areas/ontology/local-onboarding-prompt.ts
src/web/areas/ontology/model.ts
src/web/areas/ontology/new-ontology.tsx
src/web/areas/ontology/onboarding-prompt.ts
src/web/areas/ontology/production.tsx
src/web/areas/ontology/queries.ts
src/web/areas/ontology/sample-ask.tsx
src/web/areas/ontology/sample-tour.tsx
src/web/areas/ontology/sample.ts
src/web/areas/ontology/setup.tsx
src/web/areas/ontology/version-agent.tsx
src/web/areas/ontology/version-edit.tsx
src/web/areas/ontology/version.tsx
src/web/areas/ontology/versions.tsx
src/web/areas/reviews/api.ts
src/web/areas/reviews/nudge.tsx
src/web/areas/reviews/review-card.tsx
src/web/areas/reviews/reviews.css
src/web/areas/reviews/settle.tsx
src/web/areas/reviews/walkthrough.tsx
src/web/areas/workflows/index.tsx
src/web/areas/workspace/ai-gate.tsx
src/web/areas/workspace/ai.tsx
src/web/areas/workspace/billing.tsx
src/web/areas/workspace/enrichment.tsx
src/web/areas/workspace/members.tsx
src/web/areas/workspace/partner-apps-api.ts
src/web/areas/workspace/partner-apps-model.ts
src/web/areas/workspace/partner-apps-tab.tsx
src/web/areas/workspace/partner-authorize.tsx
src/web/areas/workspace/plan.ts
src/web/areas/workspace/pro-gate.tsx
src/web/areas/workspace/relay-api.ts
src/web/areas/workspace/slack-api.ts
src/web/areas/workspace/slack-installed.tsx
src/web/areas/workspace/slack-local.tsx
src/web/areas/workspace/slack.tsx
src/web/areas/workspace/switcher.tsx
src/web/main.tsx
src/web/password.tsx
src/web/shell/CommandPalette.tsx
src/web/shell/ErrorBoundary.tsx
src/web/shell/Shell.tsx
src/web/shell/Sidebar.tsx
src/web/shell/context.ts
src/web/shell/feedback.tsx
src/web/shell/shell.css
src/web/sign-in.tsx
src/web/workspaces.ts
tests/e2e/analytics.spec.ts
tests/e2e/auth.spec.ts
tests/e2e/documents.spec.ts
tests/e2e/local/local.spec.ts
tests/e2e/root.spec.ts
tests/stack/compose.yaml
tests/unit/agent-context.test.ts
tests/unit/api.test.ts
tests/unit/config.test.ts
tests/unit/data-api.test.ts
tests/unit/document-viewers.test.ts
tests/unit/local-compose.test.ts
tests/unit/local.test.ts
tests/unit/next-config.test.ts
tests/unit/ontology-onboarding-prompt.test.ts
tests/unit/ontology-wizard.test.ts
tests/unit/partner-apps-api.test.ts
tests/unit/partner-apps-model.test.ts
tests/unit/relay-api.test.ts
tests/unit/sample.test.ts
tests/unit/sign-ins.test.ts
tests/unit/slack-api.test.ts
tests/unit/workspaces.test.ts
```

</details>

<details>
<summary>Added · 56 files</summary>

```text
backend/agent/llm/output_limit.go
backend/agent/llm/output_limit_test.go
backend/api/strandcase_document_upload_test.go
backend/api/strandcase_draft.go
backend/api/strandcase_draft_test.go
backend/api/strandcase_review_evidence.go
backend/api/strandcase_review_evidence_test.go
backend/cmd/foundry/directory_mysql.go
backend/cmd/foundry/directory_turso.go
backend/cmd/foundry/directory_turso_test.go
backend/cmd/strandcase-agent/main.go
backend/cmd/strandcase-agent/titleagent/agent.go
backend/cmd/strandcase-agent/titleagent/agent_test.go
backend/cmd/strandcase-agent/titleagent/draft.go
backend/cmd/strandcase-agent/titleagent/draft_render.go
backend/cmd/strandcase-agent/titleagent/draft_render_test.go
backend/cmd/strandcase-agent/titleagent/draft_test.go
backend/cmd/strandcase-agent/titleagent/probe.go
backend/cmd/strandcase-agent/titleagent/probe_test.go
backend/cmd/strandcase-agent/titleagent/revise.go
backend/cmd/strandcase-agent/titleagent/revise_test.go
backend/graphproxy/strandcase_ollama.go
backend/graphproxy/strandcase_socket_other.go
backend/graphproxy/strandcase_socket_unix.go
backend/graphproxy/strandcase_vm.go
backend/graphproxy/strandcase_vm_test.go
backend/local/directory/strandcase_turso.go
backend/local/directory/strandcase_turso_test.go
backend/local/strandcase_review_evidence.go
backend/local/strandcase_review_evidence_test.go
backend/local/strandcasejev/runner.go
backend/local/strandcasejev/runner_test.go
backend/local/tursodb/confirmations.sql
backend/local/tursodb/db.go
backend/local/tursodb/db_test.go
backend/local/tursodb/links_unix.go
backend/local/tursodb/links_windows.go
backend/local/tursodb/syncs.go
backend/local/tursodb/syncs.sql
backend/local/tursodb/syncs_test.go
backend/ontologyagent/strandcase_pdf_draft_test.go
backend/pkg/id/id_test.go
backend/services/foundry-read/strandcase_title_test.go
backend/store/strandcase_document_upload_test.go
patches/next@16.4.6.patch
src/web/areas/ontology/portable-revision.ts
src/web/areas/ontology/version-changes.tsx
src/web/areas/reviews/evidence-check.tsx
src/web/mcp-url.ts
src/web/portable-draft.ts
tests/e2e/local/review-evidence.spec.ts
tests/unit/framework-privacy.test.ts
tests/unit/portable-draft-ui.test.ts
tests/unit/portable-revision-changes.test.ts
tests/unit/portable-version-render.test.ts
tests/unit/review-evidence.test.ts
```

</details>

<details>
<summary>Removed · 19 files</summary>

```text
src/app/github-star/route.ts
src/app/telemetry/route.ts
src/proxy.ts
src/server/github-star.ts
src/server/telemetry.ts
src/shared/usage.ts
src/web/analytics.ts
src/web/first-touch.ts
src/web/local-usage.ts
src/web/shell/star-prompt.tsx
src/web/telemetry.tsx
tests/e2e/star-prompt.spec.ts
tests/unit/analytics-events.test.ts
tests/unit/analytics.test.ts
tests/unit/first-touch.test.ts
tests/unit/github-star.test.ts
tests/unit/proxy.test.ts
tests/unit/telemetry-route.test.ts
tests/unit/usage.test.ts
```

</details>

### HelixDB

<details>
<summary>Modified · 53 files</summary>

```text
.github/workflows/cli-tests.yml
.github/workflows/rust-ci.yml
CONTRIBUTORS.md
Cargo.lock
Cargo.toml
crates/cli/CLAUDE.md
crates/cli/Cargo.toml
crates/cli/TESTING.md
crates/cli/src/commands/auth.rs
crates/cli/src/commands/chef.rs
crates/cli/src/commands/mod.rs
crates/cli/src/lib.rs
crates/cli/src/local_runtime.rs
crates/cli/src/main.rs
crates/cli/src/paths.rs
crates/cli/tests/command_surface.rs
crates/cli/tests/e2e_cli.rs
crates/cli/tests/support/mod.rs
crates/db-testkit/fuzz/Cargo.lock
crates/db/Cargo.toml
crates/db/examples/cypher_scaling.rs
crates/db/examples/storage_size.rs
crates/db/fuzz/Cargo.lock
crates/db/src/config/db.rs
crates/db/src/config/mod.rs
crates/db/src/cypher/explain.rs
crates/db/src/cypher/tests/admission.rs
crates/db/src/cypher/tests/compiled.rs
crates/db/src/cypher/tests/parameters.rs
crates/db/src/lib.rs
crates/db/src/migrations/datetime_strings.rs
crates/db/src/query_service.rs
crates/db/tests/cypher/sql.rs
crates/server/Cargo.toml
crates/server/src/benchmark.rs
crates/server/src/cypher_tests.rs
crates/server/src/diagnostics/tests.rs
crates/server/src/fenced_writer_tests.rs
crates/server/src/grpc.rs
crates/server/src/http.rs
crates/server/src/lib.rs
crates/server/src/server_timing_tests.rs
crates/server/src/state.rs
crates/server/src/tests.rs
crates/server/src/transport_contracts.rs
docs/cli/command-reference.mdx
docs/cli/command-reference/feedback.mdx
docs/cli/command-reference/metrics.mdx
docs/cli/configuration.mdx
docs/codebase-map.md
docs/database/helix-db/start-here/local-development/embedded-database.mdx
docs/database/helix-db/start-here/local-development/local-server.mdx
tools/opencypher-tck/src/runner.rs
```

</details>

<details>
<summary>Added · 1 file</summary>

```text
crates/server/src/http/local_authority.rs
```

</details>

<details>
<summary>Removed · 13 files</summary>

```text
.cargo/config.toml
crates/cli/Cargo.lock
crates/cli/src/commands/metrics.rs
crates/metrics/Cargo.toml
crates/metrics/README.md
crates/metrics/src/attribution.rs
crates/metrics/src/cli/config.rs
crates/metrics/src/cli/mod.rs
crates/metrics/src/cli/spool.rs
crates/metrics/src/lib.rs
crates/metrics/src/query.rs
crates/metrics/src/query/transport.rs
crates/metrics/src/telemetry.rs
```

</details>

The Windows x64 installer includes the local Foundry site and its Node runtime, Foundry and the title helper, and VersityGW. The native launcher provisions owner-only NTFS workspace state and runs the separate Oracle MySQL 8.4 distribution on a private loopback port. It starts the graph and service processes within a Windows Job Object so they stop when the workspace exits.

The bundled Go helper implements document-only ontology drafting against Foundry’s public agent protocol. The Go API, native launcher and local site support an explicit draft model, selected source quotations and a saved version for owner review.

The Ubuntu amd64 workspace can install HelixDB’s pinned Linux ontology tools per user or include them in a locally assembled Debian package. The native launcher discovers the installed agent for desktop, browser and MCP sessions.
