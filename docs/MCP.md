# Helix MCP compatibility

The local Foundry owner interface is the compatibility target for Strandcase. Foundry publishes it on loopback at `http://localhost:8081/mcp` over Streamable HTTP. Its bearer can act as the owner across all local workspaces. Keep it in the MCP client's credential store or environment. The native HelixDB query listener and the desktop window do not themselves provide this interface. [Pinned local interface](../upstream/foundry/backend/local/integration.go) · [Owner setup](../upstream/foundry/local/README.md#connect-your-agent)

| Interface | Upstream behavior | Integration work |
| --- | --- | --- |
| Local Foundry MCP | Workspace discovery, connectors, documents, ontology generation and revision, graph reads, Ask, review, dashboards, use cases and workflows. Long operations support MCP Tasks. Ask exposes an HTML answer view. | The Ubuntu, Apple Silicon and Windows x64 workspaces start the upstream Go service and its directory. Installer work must retain owner authentication, confirmations, host and origin checks, tool schemas, elicitation and resource handling. [Tool registration](../upstream/foundry/backend/integration/foundry.go) |
| Unified Helix Cloud MCP | A single hosted endpoint provides permission-scoped database queries, administration, observability and Foundry tools. The former separate query and admin endpoints are retired. API event sources and cloud administration belong to the hosted offering. | A compatible local query adapter would need real reads and one-use write confirmations. Cloud tenant administration, OAuth and cloud metrics depend on the hosted control plane. [Upstream contract](../upstream/helix-db/docs/database/helix-cloud/connect/mcp.mdx) |
| Helix documentation MCP | The upstream CLI registers `https://docs.helix-db.com/mcp` in coding agents. | Remote docs access requires an explicit client connection. Offline documentation search would need an index over appropriately licensed material. [CLI registration](../upstream/helix-db/crates/cli/src/setup.rs) |
| Earlier Python MCP | `helix-py[mcp]` exposed individual graph traversal and search tools for the earlier Helix API. | Existing clients that use names such as `out_step` or `search_keyword` need their own compatibility tests and translation to the current engine. [Versioned Python package](https://pypi.org/project/helix-py/0.2.31/) |

## Start a persistent workspace on Windows

Install the x64 Strandcase installer and Oracle MySQL Community Server 8.4. Open **Strandcase** from Start, or run the installed `strandcase.exe workspace` in PowerShell for MCP alone. Add `--site` to serve Foundry at `http://localhost:3000`. [Windows installation](../README.md#install-on-windows-x64)

Configure the client for Streamable HTTP at `http://localhost:8081/mcp`. Use the owner bearer from `%LOCALAPPDATA%\Strandcase\workspace\secrets\site-token`. The app protects the workspace with Windows access controls. Its private MySQL listener uses `127.0.0.1:13306`. Close the desktop window or press Ctrl-C in the foreground CLI before backing up the whole workspace, including its secret files. Restore to the same Windows account on a filesystem supporting NTFS access controls. Use a logical migration to move data between OSes.

## Start a persistent workspace on Apple Silicon

Install the app from its DMG and install `mysql@8.4` with Homebrew. Launch **Strandcase** in Finder for the managed site, or start it in Terminal with `/Applications/Strandcase.app/Contents/MacOS/strandcase workspace --site`. Use `workspace` alone to run the owner MCP service without the site. [Mac installation](../README.md#install-on-apple-silicon)

Connect using Streamable HTTP at `http://localhost:8081/mcp`. Configure the bearer token in your MCP client from `~/Library/Application Support/Strandcase/workspace/secrets/site-token`. It grants owner access. Quit Strandcase before backing up the entire workspace directory, including the hidden files and secrets. Restart the app to reopen it. The launcher accepts `--mcp-port` and `--data-dir` for custom installations.

## Start a persistent workspace on Linux

Use an unprivileged account on a trusted machine. On Ubuntu 24.04 amd64, install the full workspace package and run `strandcase workspace`. To start the included site as well, use `strandcase workspace --site`. The desktop menu uses the same supervisor and opens the site in Tauri. Its default data directory is `${XDG_DATA_HOME:-$HOME/.local/share}/strandcase/workspace`. The `--data-dir` option accepts a new directory or an empty owner-only directory. [Build and install](../README.md#install-the-ubuntu-workspace)

For document extraction and cited answers, the Ubuntu package can also install HelixDB’s full ontology agent. After installation the usual `strandcase workspace` command starts it for owner MCP clients. [Ubuntu agent setup](AGENT.md#use-the-full-ontology-agent-on-ubuntu)

The installer provides the Go backend, VersityGW object store, production site and Node. Ubuntu supplies the MySQL 8.0 server and client executables through APT. Strandcase runs its own unprivileged MySQL instance on a private Unix socket. HelixDB’s HTTP and gRPC ports are 16969 and 16970. The services use loopback and support one running workspace per machine.

Existing SeaweedFS workspaces retain that format. Supply your original `weed` (tested with 4.47) on PATH or with `--weed /path/to/weed`. Keep the full backup, including the secrets, graph, SQL and object directories. The launcher rejects mismatched store formats. For a source-only install, compile Foundry with `go build -o "$HOME/.local/bin/foundry" ./cmd/foundry` from `upstream/foundry/backend`. Pass `--foundry`, `--weed` or `--versitygw` and any MySQL paths shown in `strandcase workspace --help`. To use an independently built site, pass `--site /path/to/standalone/server.js`. [Local site build](#open-the-full-foundry-site)

On a SeaweedFS restart, Strandcase waits for the master to register the local volume server and its mounted volumes before starting Foundry. The S3 listener can accept connections several seconds before the master knows where to find previously uploaded bytes. [SeaweedFS volume registration](https://github.com/seaweedfs/seaweedfs/blob/4.47/weed/server/master_grpc_server.go)

Point your MCP client at `http://localhost:8081/mcp` using Streamable HTTP. If 8081 is in use, pass `--mcp-port PORT` and use the address the launcher prints. Configure bearer authentication from the private file `<data-dir>/secrets/site-token` through your client's secret store. The launcher prints the file path. The token grants owner access. The optional website, graph and storage services are also reachable by processes on the same machine.

Stop with Ctrl-C. Start the same command with the same data directory to reopen the workspace. Stop the workspace before backing up the **entire directory**, including its hidden files and secrets, and preserve permissions when restoring. The stored keys are needed to reopen connections and authenticate clients. Service logs are in `<data-dir>/logs/`. The launcher uses local executables and needs neither Python nor Docker. [License considerations for external services](LICENSING.md)

## Disposable Linux test setup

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

Build the local edition once from the repository root with Node 24 and pnpm 10.17.0. Local mode is selected at build time.

```sh
cd upstream/foundry
corepack pnpm install --frozen-lockfile
NEXT_PUBLIC_FOUNDRY_MODE=local NEXT_TELEMETRY_DISABLED=1 corepack pnpm build
cp -a public .next/standalone/
cp -a .next/static .next/standalone/.next/
```

From the Foundry directory, start or restart the persistent workspace with the same runtime options and add the standalone site.

```sh
strandcase workspace --data-dir "$HOME/strandcase-data" --foundry "$HOME/.local/bin/foundry" \
  --site "$PWD/.next/standalone/server.js"
```

Open `http://localhost:3000` in a browser or use `strandcase foundry --port 3000` from a second terminal with the desktop build. Strandcase starts Node on loopback, supplies the token file to the site, and shuts it down with the workspace. Keep this machine private because anyone who can reach the local site can act as the owner.

For the disposable test setup, keep the Python launcher running with `--serve`. Start Node manually using the token-file path the launcher prints.

```sh
FOUNDRY_LOCAL_TOKEN_FILE=/path/from/the/native-launcher/owner-token \
FOUNDRY_ORIGIN=http://localhost:3000 HELIX_WFE_ORIGIN=http://127.0.0.1:18081 \
HOSTNAME=127.0.0.1 PORT=3000 NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 \
NEXT_PUBLIC_FOUNDRY_MODE=local node .next/standalone/server.js
```

Use the same site address as above. The Next server authenticates `/papi` requests with the owner token on the server side. Stop the site before ending the disposable backend session. [Site configuration](../upstream/foundry/src/server/config.ts) · [Standalone layout](../upstream/foundry/Dockerfile)

The production UI redirected its root to an HTML page, served its compiled JavaScript, and returned the real owner and seeded workspace through `/papi/v1/whoami` and `/papi/v1/workspaces` against the native backend. Those checks cover site-to-backend access. Ontology generation and graph-backed workflows also need the services and model described above.

## Follow an Ask question as an MCP task

On Ubuntu 24.04 amd64, install the full ontology agent, configure a model, and load an ontology with evidence. Connect your MCP client to the owner endpoint. A client using the upstream `2026-07-28` protocol can submit a graph question and check back later. [Ubuntu agent setup](AGENT.md#use-the-full-ontology-agent-on-ubuntu)

1. Advertise `io.modelcontextprotocol/tasks` in the client capabilities and call `helix_foundry_ask` with the workspace ID, ontology ID, load ID, question and a client token for this question.
2. If the reply has `resultType: "task"`, keep its `taskId`. Call `tasks/get` with that ID at the suggested `pollIntervalMs` while the task is `working`. A question that finishes immediately can return its answer in the original tool call.
3. When the task is `completed`, read the question's status from `result.structuredContent.status`. An `answered` question carries its answer and citations in `result.structuredContent.result`. You can use the same task ID after reopening the workspace.
4. To cancel a pending question, call `tasks/cancel` with its task ID, then use `tasks/get` to check the outcome. Cancellation is cooperative. A cancelled question has status `cancelled` inside the completed task.

To ask across a database and your notes, sync the MySQL connector and upload the notes to a document set. Select both sources when generating the ontology. Map the table and the notes to the same entity, load the version and approve the extracted relationships you want to include.

Earlier builds could leave a refresh waiting hours past its due time on a computer west of UTC. After updating, restart the workspace. On Linux, macOS and Windows, the launcher starts its private MySQL server in UTC so Foundry and the scheduler use the same clock. Previously stored timestamps keep their recorded values.

To compare an answer before and after a source change, keep its load ID. A refresh can change the current load in place.

1. Use the confirmed owner operation `create_load` for the same ontology version. Wait for this new load to become current **before** resyncing the connector.
2. Resync the connector and wait for the current load to list the new sync ID. If the next automatic refresh is still some time away, you can call `create_load` again after the sync succeeds.
3. Submit the same question with the new load ID and a fresh client token.

The web citation displays the row key and opens the connector’s current table. To check the earlier value, pass the earlier load ID to `helix_foundry_read_graph`. The `foundry.graph.retain_loads` setting limits how many loads stay available for graph reads. [Load retention](../upstream/foundry/backend/config/config.go)

### Compare an answer after a source row disappears

The Linux acceptance test asks “Which observatories does Alder Lab sponsor, and which city does its registry list?” across three loads of the same ontology version. A deterministic local model fixture uses the evidence returned by the full agent.

| Registry change | Alder Lab in the graph | Saved Ask citations |
| --- | --- | --- |
| Initial sync | Northport, `LAB-001` | Registry row and two sponsorship notes |
| City updated | Southport, `LAB-001` | Updated row and the same two notes |
| Alder row deleted and Maple row inserted | No registry ID or city | The two sponsorship notes only |

For the last sync, the test preserves the Southport load and explicitly loads the new snapshot. Maple Lab’s city, Eastport, cites `LAB-003`. The notes still establish that Alder Lab sponsors Birch and Cedar observatories. After restart with the registry offline, the test checks each saved answer against its own load and sync and verifies the exact UTF-8 bytes of both quotations. [Acceptance test](../scripts/ci/smoke_ontology_agent.py) · [Pinned upstream task contract](../upstream/foundry/backend/integration/tasks_test.go)

## Check a running local installation

Set `FOUNDRY_LOCAL_TOKEN` in the environment from the install's secret store. Run the probe from the repository root with Python 3.9 or later.

```sh
python3 scripts/check_foundry_mcp.py --url http://127.0.0.1:8081/mcp
```

The read-only check targets the pinned default owner configuration, including enabled automations. It checks unauthenticated requests receive HTTP 401, initializes the older protocol used by upstream clients, sends the initialized notification, forwards any session ID, follows pagination, and checks the named owner tools. It calls workspace discovery without printing workspace data, reads the MCP Apps answer resource, and checks Tasks advertisement through the 2026-07-28 stateless discovery protocol. It sends the bearer directly to the chosen loopback listener and never follows redirects. [Probe](../scripts/check_foundry_mcp.py) · [Upstream wire tests](../upstream/foundry/backend/integration/wire_test.go)

The read-only probe covers discovery and one read. The [workspace acceptance test](../scripts/ci/smoke_foundry_workspace.py) also creates an ontology and document set through confirmed MCP operations, uploads real bytes and writes an edge. After restarting the launcher it checks the records, object bytes, owner bearer and graph edge. The Ubuntu full-agent test above adds extraction, approval, graph reads and cited Ask. Remaining checks include generation, load and connector-sync tasks, form elicitation, and replay refusal across restarts. Compare those workflows with the pinned self-hosted baseline. [Upstream owner integration test](../upstream/foundry/backend/cmd/foundry/integration_test.go) · [Upstream stack test](../upstream/foundry/tests/stack/zz-integrations.spec.ts)
