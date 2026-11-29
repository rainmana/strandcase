# Helix MCP compatibility

The local Foundry owner interface is the compatibility target for Strandcase. Foundry publishes it on loopback at `http://localhost:8081/mcp` over Streamable HTTP. Its bearer can act as the owner across all local workspaces. Keep it in the MCP client's credential store or environment. The native HelixDB query listener and the desktop window do not themselves provide this interface. [Pinned local interface](../upstream/foundry/backend/local/integration.go) · [Owner setup](../upstream/foundry/local/README.md#connect-your-agent)

| Interface | Upstream behavior | Integration work |
| --- | --- | --- |
| Local Foundry MCP | Workspace discovery, connectors, documents, ontology generation and revision, graph reads, Ask, review, dashboards, use cases and workflows. Long operations support MCP Tasks. Ask exposes an HTML answer view. | The native recipe runs the upstream Go service and directory. Installer work must retain owner authentication, confirmations, host and origin checks, tool schemas, elicitation and resource handling. [Tool registration](../upstream/foundry/backend/integration/foundry.go) |
| Unified Helix Cloud MCP | A single hosted endpoint provides permission-scoped database queries, administration, observability and Foundry tools. The former separate query and admin endpoints are retired. API event sources and cloud administration belong to the hosted offering. | A compatible local query adapter would need real reads and one-use write confirmations. Cloud tenant administration, OAuth and cloud metrics depend on the hosted control plane. [Upstream contract](../upstream/helix-db/docs/database/helix-cloud/connect/mcp.mdx) |
| Helix documentation MCP | The upstream CLI registers `https://docs.helix-db.com/mcp` in coding agents. | Remote docs access requires an explicit client connection. Offline documentation search would need an index over appropriately licensed material. [CLI registration](../upstream/helix-db/crates/cli/src/setup.rs) |
| Earlier Python MCP | `helix-py[mcp]` exposed individual graph traversal and search tools for the earlier Helix API. | Existing clients that use names such as `out_step` or `search_keyword` need their own compatibility tests and translation to the current engine. [Versioned Python package](https://pypi.org/project/helix-py/0.2.31/) |

## Try the native Foundry backend on Linux

Use a normal, unprivileged Linux account with Go 1.26.3, MySQL Server and its command-line client 8.0.46, SeaweedFS 4.47 (`weed`), and Python 3.9 or later. The database and object store here are separate native processes with their own licenses. See the [license inventory](LICENSING.md).

From the repository root, build the production Go entry point and start a disposable workspace. The Go build fetches its pinned modules on the first run.

```sh
work_dir=$(mktemp -d)
(cd upstream/foundry/backend && go build -o "$work_dir/foundry" ./cmd/foundry)
python3 scripts/try_foundry_mcp.py --foundry "$work_dir/foundry" --serve
```

The launcher initializes a new MySQL data directory behind a private Unix socket, starts SeaweedFS with local credentials, runs Foundry with loopback listeners and prints the path to a mode-0600 bearer file. Configure an MCP client for Streamable HTTP at `http://127.0.0.1:18081/mcp` using the file contents as the bearer. Ctrl-C stops the three services and deletes their temporary workspace. Omit `--serve` to run the probe and exit immediately. The binary in `$work_dir` can be reused. The launcher accepts absolute paths for each executable. [Run options](../scripts/try_foundry_mcp.py)

This setup was exercised with the production backend, a real MySQL directory and SeaweedFS on Linux. Foundry's readiness check returned HTTP 200. The probe passed all 39 catalog checks and read a seeded workspace and the answer view. The upstream owner integration test also passed with a fresh MySQL database, including ontology creation, changed-payload and replay refusals, and the expected Ask error on an unloaded ontology. A separate upload check created a document set and wrote sample bytes using a presigned PUT to the native object store. Document completion returned the upstream prerequisite error asking the owner to choose an AI provider. This recipe covers agent access and the local directory. Graph loads, document extraction and cited answers also require a running compatible HelixDB HTTP gateway, ontology-agent service and, where applicable, a configured model. The Foundry site and desktop packaging have separate startup requirements. [Backend startup](../upstream/foundry/backend/cmd/foundry/run.go)

## Open the full Foundry site

Keep the native launcher running with `--serve`. In another terminal, set `FOUNDRY_LOCAL_TOKEN_FILE` to the **file path** it prints. Build the local edition with Node 24 and the project's pnpm 10.17.0 toolchain. Local mode is selected at build time.

```sh
cd upstream/foundry
corepack pnpm install --frozen-lockfile
NEXT_PUBLIC_FOUNDRY_MODE=local NEXT_TELEMETRY_DISABLED=1 corepack pnpm build
cp -a public .next/standalone/
cp -a .next/static .next/standalone/.next/
```

From that directory, start the standalone Next server. Replace the sample token-file path with the value printed for this run.

```sh
FOUNDRY_LOCAL_TOKEN_FILE=/path/from/the/native-launcher/owner-token \
FOUNDRY_ORIGIN=http://localhost:3000 HELIX_WFE_ORIGIN=http://127.0.0.1:18081 \
HOSTNAME=127.0.0.1 PORT=3000 NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 \
NEXT_PUBLIC_FOUNDRY_MODE=local node .next/standalone/server.js
```

Open `http://localhost:3000` in a browser, or use `strandcase foundry --port 3000` with the GUI build. Keep the hostname and port consistent with `FOUNDRY_ORIGIN`. The Next server authenticates `/papi` requests with the owner token on the server side. This site gives anyone who can reach it owner access, so the listener binds to IPv4 loopback. Stop the site before ending the disposable backend session. [Site configuration](../upstream/foundry/src/server/config.ts) · [Standalone layout](../upstream/foundry/Dockerfile)

The production UI redirected its root to an HTML page, served its compiled JavaScript, and returned the real owner and seeded workspace through `/papi/v1/whoami` and `/papi/v1/workspaces` against the native backend. Those checks cover site-to-backend access. Ontology generation and graph-backed workflows also need the services and model described above.

## Check a running local installation

Set `FOUNDRY_LOCAL_TOKEN` in the environment from the install's secret store. Run the probe from the repository root with Python 3.9 or later.

```sh
python3 scripts/check_foundry_mcp.py --url http://127.0.0.1:8081/mcp
```

The read-only check targets the pinned default owner configuration, including enabled automations. It checks unauthenticated requests receive HTTP 401, initializes the older protocol used by upstream clients, sends the initialized notification, forwards any session ID, follows pagination, and checks the named owner tools. It calls workspace discovery without printing workspace data, reads the MCP Apps answer resource, and checks Tasks advertisement through the 2026-07-28 stateless discovery protocol. It sends the bearer directly to the chosen loopback listener and never follows redirects. [Probe](../scripts/check_foundry_mcp.py) · [Upstream wire tests](../upstream/foundry/backend/integration/wire_test.go)

A pass covers discovery and one read. Release validation also needs a disposable native workspace to exercise document upload completion, prepare/execute and replay refusal, graph reads and Ask with citations, task polling and cancellation, form elicitation, and persistence across restart. Run the same workflows against the pinned self-hosted baseline and compare responses. Use the upstream headless and stack suites as fixtures. [Upstream owner integration test](../upstream/foundry/backend/cmd/foundry/integration_test.go) · [Upstream stack test](../upstream/foundry/tests/stack/zz-integrations.spec.ts)
