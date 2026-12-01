# Local generation titles

The optional `strandcase-title-agent` command titles a Foundry ontology generation from its goal using an installed Ollama model. It serves `GetInfo` and `Title` from Foundry’s public `ontology_agent.v1.Agent` protocol. The new Go implementation is licensed under Apache-2.0. It uses the public contract at Foundry revision `17144c453f39d2ad3bace1f499543dda01791dfa`, version `4.35.0`. [Upstream protocol](https://github.com/HelixDB/helix-foundry/blob/17144c453f39d2ad3bace1f499543dda01791dfa/backend/pb/proto/ontology_agent/v1/agent.proto) · [Title request and result schemas](https://github.com/HelixDB/helix-foundry/tree/17144c453f39d2ad3bace1f499543dda01791dfa/backend/pb/proto/ontology_agent/v1/schema) · [Apache license](../LICENSE)

## Run with a workspace

Use a Strandcase workspace and Foundry backend built from this revision. On the same trusted machine, start Ollama and install the model you intend to use. The active Foundry workspace setting must use Ollama, free pricing, and that model for generation titles. Foundry uses its document extraction model for a workspace’s titles. A new workspace still needs a compatible full ontology agent to probe and activate model settings. The Linux workspace package installs the helper at `/usr/bin/strandcase-title-agent`. [Foundry’s title model selection](../upstream/foundry/backend/ai/agent.go) · [Workspace setup](MCP.md)

Start the helper in a terminal. Replace `MODEL:TAG` with the installed model’s name from `ollama list`.

```sh
/usr/bin/strandcase-title-agent -model 'MODEL:TAG'
```

In a second terminal, start the workspace with its usual options and select the title service.

```sh
strandcase workspace --title-agent-port 50052
```

The helper listens on `127.0.0.1:50052` and calls `http://127.0.0.1:11434`. Use `-port` and `-ollama-url` to select other local ports. The address and model in the workspace setting must match the helper. For a separately launched Foundry backend, set `HELIX_FOUNDRY__READ__TITLE_AGENT_ADDR=127.0.0.1:50052`. The read service uses the dedicated address only for its title contract check and title request. The existing agent continues to handle reads, generation, ingestion, extraction, Ask and model probes. With no override, reads and titles share Foundry’s usual agent connection. [Foundry routing](../upstream/foundry/backend/services/foundry-read/service.go)

Creating a generation sends its goal to the selected model. The helper checks Ollama’s installed model list, local model metadata and any digest recorded by Foundry’s probe. It rejects cloud model aliases and forwarded model keys. It pins each request to the configured loopback HTTP origin, disables redirects and uses no tools. It submits one text completion with a ceiling of 128 output tokens and reports the model’s input and output token counts at zero cost. The helper accepts one title at a time, goals up to 32 KiB and requested context windows up to 131,072 tokens. Its request deadline is at most 30 seconds. Foundry itself gives titles four seconds and uses the goal’s first sentence when the model fails or takes longer. Every other agent RPC on the helper returns gRPC `UNIMPLEMENTED`. [Helper source](../upstream/foundry/backend/cmd/strandcase-agent/titleagent/agent.go) · [Foundry’s fallback](../upstream/foundry/backend/ontologygen/title.go)

## Build from source

From the repository root, build with the Go toolchain specified in the backend module. The command below installs the helper in your account’s local binary directory.

```sh
mkdir -p "$HOME/.local/bin"
cd upstream/foundry/backend
CGO_ENABLED=0 go build -mod=readonly -trimpath -buildvcs=false \
  -o "$HOME/.local/bin/strandcase-title-agent" ./cmd/strandcase-agent
```

## Verify the integration

From `upstream/foundry/backend`, run the same tests locally or in CI.

```sh
go test -mod=readonly ./cmd/strandcase-agent/... ./services/foundry-read ./config
```

The tests use Foundry’s Go gRPC client and vendored JSON schemas. An Ollama HTTP fixture on loopback checks the exact goal, request options, response and token accounting. A second test runs the Foundry read service’s title and graph read handlers with independent gRPC connections. These checks exercise transport and routing. Model-specific title quality and inference speed require an installed model. [Client interoperability test](../upstream/foundry/backend/cmd/strandcase-agent/titleagent/agent_test.go) · [Routing test](../upstream/foundry/backend/services/foundry-read/strandcase_title_test.go)

A separate CPU-only run exercised Foundry’s title client, the compiled gRPC helper and Ollama 0.40.19 with SmolLM2 135M Instruct Q4_K_M. Across two cold starts and four warm requests on a four-CPU Linux VM, five requests returned a model title. One reached the 128-token limit and used Foundry’s fallback. All six completed within the four-second deadline. Warm requests took 149–320 ms. Some titles introduced details absent from the goal. The installer leaves the choice of model to the owner. [Model card](https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct) · [Test record](https://github.com/rainmana/strandcase/pull/7)

The Linux amd64 build with Go 1.26.3 linked six external modules. gRPC and the generated Google RPC types carry Apache-2.0 terms. The Go runtime, Go networking, system and text modules, and Go protobuf implementation carry BSD-style terms outside the Apache-2.0/MIT preference. The inventory also records Go’s bundled notices and protobuf’s embedded edition defaults.

For redistribution, collect the Go, protocol and dependency notices for the exact built artifact. From the repository root, run the collector with the same Go toolchain and build environment. Model weights have their own terms and are installed by the owner.

```sh
CGO_ENABLED=0 python3 scripts/packaging/foundry_licenses.py \
  --binary "$HOME/.local/bin/strandcase-title-agent" \
  --module-dir upstream/foundry/backend --entry ./cmd/strandcase-agent \
  --output /tmp/strandcase-title-agent-notices
```
