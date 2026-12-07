# Ontology and title agents

## Draft an ontology from documents on Windows, macOS or Linux

Choose an installed local Ollama model that supports JSON output. Start Ollama on its loopback address and pass that model’s name to the installed Strandcase executable. For example, replace `MODEL:TAG` with the name shown by `ollama list`.

```sh
strandcase desktop --draft-model 'MODEL:TAG'
```

For the browser UI, use `strandcase workspace --site --draft-model 'MODEL:TAG'`. On macOS the executable in the installed app is `/Applications/Strandcase.app/Contents/MacOS/strandcase`. The existing workspace and owner MCP endpoint work with either command. The helper ships in the installer. The owner supplies Ollama and the model weights.

1. Upload one to five plain-text, Markdown, or text-based PDF files to one document set. For a PDF, wait for Foundry’s local reader to finish extracting its text. The combined UTF-8 text must fit 24 KiB and the selected model’s available context. The PDF’s original file size is subject to the normal upload limit. An image-only scan needs a text layer before it can be used for drafting.
2. Create an ontology, select that set, and describe what you want to model. Strandcase sends the selected documents to the local model. Each proposed type or link must identify a selected document and quote a passage present in it. The helper checks the link endpoints and records the SHA-256 of the source text and the byte range of the first exact occurrence of each quotation. For a PDF those offsets refer to the extracted UTF-8 text, including its page breaks. The owner judges whether the passage supports the proposal.
3. Open the resulting schema version to review the types, links, and their rationales. For a verified PDF citation, select the link labeled with the page number to open the original PDF where the quotation begins. Foundry saves the draft in the workspace. You can reopen it after restarting with Ollama offline. The owner’s exported definition includes the quoted passages. Foundry withholds these passages from users who only have a grant on the ontology. Loading graph data, extracting facts and answering graph questions require additional agent capabilities.

### Revise a saved extraction rule offline

Start Strandcase in portable mode with `--draft-model MODEL:TAG` and open a saved portable version. Ollama can be stopped. In **Edit**, set **Create new … entities** for each type you want the documents rule to create. Clearing the checkbox restricts the rule to looking up existing entities of that type.

Select **Preview edits**, then **Create version** to save a child of the version you opened. The parent keeps its original rule. You can reopen or revise either version after restarting the workspace. Its cited types and links still open the same passages in the locally stored documents, including the original PDF page. An owner MCP client can use `revise_version` with `dry_run` set to `true` to preview the edit and `false` to save it. Saving the rule does not run extraction or load the graph.

To review a saved child, open its **Changes** tab. Each row names an entity type whose setting changed and shows its parent and child settings. Follow the parent link to inspect that version, or open **Sources** on the child to revisit the original PDF page. The comparison uses the parent you edited, even when another branch has a closer version number. It works with Ollama offline in both portable and regular workspace sessions.

The portable mode uses Foundry’s streaming `Turn` protocol for first drafts and its `Revise` protocol for saved rules. Its model selection lasts for the process and preserves the workspace’s saved full-agent configuration. An owner can read existing workflows and their run history through MCP during a drafting session. To edit or run workflows again, restart the workspace in its usual mode. [Public protocol](../upstream/foundry/backend/pb/proto/ontology_agent/v1/agent.proto) · [Installed-package acceptance test](../scripts/ci/smoke_document_draft.py)

A separate CPU-only trial used Ollama 0.40.19 and SmolLM2-360M-Instruct Q4_K_M to draft from Article I, section 1 of the US Constitution. The runner accepted the 241-token prompt. On two CPUs, including cold startup, the request reached the 160-second model deadline and produced no draft. The helper reported the timeout without saving a proposal. The helper, Ollama and their children contacted only loopback during this trial. The deterministic installed-package tests exercise the success path with exact citations. [Public source text](https://www.archives.gov/founding-docs/constitution-transcript) · [Model card](https://huggingface.co/HuggingFaceTB/SmolLM2-360M-Instruct)

## Product history and the review workflow

Palantir reports releasing Gotham for intelligence users in 2008 and Foundry for commercial data integration in 2016. In 2017 Airbus announced Skywise, built with Palantir to bring aviation data together. HelixDB describes Helix Foundry as its own open-source implementation of an ontology workflow. Strandcase’s source and licenses come from Helix Foundry, HelixDB and their dependencies. [Palantir SEC filing](https://www.sec.gov/Archives/edgar/data/1321655/000119312521323920/d178745d10q.htm) · [Airbus launch](https://www.airbus.com/en/newsroom/press-releases/2017-06-airbus-launches-skywise-aviations-open-data-platform) · [HelixDB’s account](https://www.helix-db.com/content/foundry/open-source-palantir-foundry-alternative-for-ontologies)

Palantir distinguishes object and link types from the underlying records and provides a review step for proposed schema changes. A peer-reviewed account of the N3C Enclave describes how recording inputs and retaining immutable artifacts supported reproducible analysis. Strandcase applies these ideas by saving a draft version with source quotations and reopening that exact version for review. [Objects, links and their types](https://www.palantir.com/docs/foundry/object-permissioning/overview) · [Ontology proposal review](https://www.palantir.com/docs/foundry/ontologies/review-ontology-proposals) · [N3C Enclave study](https://pmc.ncbi.nlm.nih.gov/articles/PMC7454687/)

## Use the full ontology agent on Ubuntu

On Ubuntu 24.04 amd64, close the workspace and run `strandcase-install-ontology-agent` as the account that uses Strandcase. This command needs Python 3 and a connection to HelixDB’s public container registry. It installs the verified upstream programs in `${XDG_DATA_HOME:-$HOME/.local/share}/strandcase/agents/ontology-agent/0.1.5-linux-amd64/`. The launcher checks the ownership and permissions of the executable and each parent directory. For a shared or symlinked home directory, choose an absolute, private `XDG_DATA_HOME` under trusted directories for both installation and launch, or use the package-managed copy. The add-on requires no Docker daemon or container runtime. Alternatively, build the full workspace and agent into one Debian package. That package supplies the programs under `/usr/lib/strandcase/agents/ontology-agent/0.1.5-linux-amd64/`. [Combined installer recipe](../README.md#build-the-full-ubuntu-installer) · [Agent provenance and license findings](LICENSING.md#ontology-agent)

Reopen Strandcase from the applications menu or run `strandcase workspace --site`. Both discover the installed agent. Strandcase launches `ontology-agent` on loopback port 50051, shares the document staging directory, checks the gRPC contract and stops the process with the workspace. The other upstream executables, `extract` and `ingest-mapped`, are available in the same versioned directory.

For one session, pass `--no-ontology-agent` to skip the installed add-on, `--draft-model 'MODEL:TAG'` to use the portable document-draft helper, or `--ontology-agent /absolute/path/to/ontology-agent` to use a specific trusted executable. These options apply to both `desktop` and `workspace`. The launcher prefers the installed per-user copy over the system copy. To remove a per-user copy, close the workspace and delete the named version directory above. To remove the package-managed copy, reinstall the standard workspace package with `sudo apt install --reinstall ./Strandcase_0.1.0-dev_amd64.deb`.

In Foundry’s workspace AI settings, choose your model endpoint and use **Test and save**. Foundry probes the roles used for drafting, answering, extraction, verification and titles. A configured endpoint can receive the documents and prompts required for those operations. An Ollama endpoint on loopback keeps inference local. The separate Jev evidence check has its own provider setting. [Model settings](MODELS.md)

To revise a saved ontology with the full agent, open its version, edit an extraction route, and select **Preview edits**. Review the findings, then select **Create version** to save the change as a child. The existing graph load continues to use its original schema and citations. The pinned agent returns an `EditNotAllowed` finding for a change to a type’s description. An owner MCP client can perform the same steps with the `revise_version` action, first with `dry_run` set to `true` and then with it set to `false`. [Owner MCP action](../upstream/foundry/backend/integration/foundry_schema.go) · [Installed-agent test](../scripts/ci/smoke_ontology_agent.py)

HelixDB's 0.1.5 Linux amd64 executable reports contract `4.35.0` and build `0.1.0+edd11ed`. Its SHA-256 is `edcf0024b927064fe126db2ad744449c1e4cba08b2d3b6d0a71f71f32b4af3b7`. The agent runs as your OS user. Its loopback gRPC interface trusts local callers. Other programs running under that account can access the workspace. The local-endpoint acceptance test traces IP connections during a complete extraction and review. The source for this binary revision is unavailable for a complete telemetry audit. Installing the add-on is an explicit choice. [Upstream image pin](https://github.com/HelixDB/helix-foundry/commit/2ab348517c87b995899ed9bf4e28d970af9fd801)

## Run the Linux agent on Apple Silicon

The Apple Silicon workspace can boot the official ARM64 agent in a diskless Linux VM hosted by the Strandcase executable. Finder, `desktop` and `workspace --site` use the same launcher. The Mac runs Foundry, HelixDB, MySQL and the MCP server. Linux receives read-only access to the workspace’s staged `work/` files. The VM uses two virtual CPUs and 1 GiB of RAM. Closing the workspace stops the VM. This feature is experimental pending an extraction and citation replay on physical Apple Silicon. [Apple VM API](https://developer.apple.com/documentation/virtualization/vzvirtualmachine) · [Hardware acceptance procedure](#qualify-the-full-agent-on-apple-silicon)

Close Strandcase and run the following once from Terminal with Python 3.11 or later. The installer in the app downloads the pinned Debian ARM64 components and three official HelixDB programs, verifies their hashes, and writes the guest to your account. Use the default workspace location for this example. If you set `XDG_DATA_HOME` for Strandcase, use `$XDG_DATA_HOME/strandcase/agents/0.1.5-linux-arm64` as the output instead.

```sh
python3 /Applications/Strandcase.app/Contents/Resources/agent-installer/build_apple_vm_guest.py \
  --output "$HOME/Library/Application Support/Strandcase/agents/0.1.5-linux-arm64"
```

Open Strandcase, choose Ollama at `http://127.0.0.1:11434` in workspace AI settings, select a locally installed model and choose **Test and save**. The guest has no network adapter. A private virtual socket carries four Ollama operations to the Mac for model listing, version, inspection and chat. A second private socket accepts graph requests only with a live token issued by Foundry for that operation. Your selected host model determines whether inference stays on the Mac. Hosted model endpoints inside the Linux agent are outside this first implementation. Strandcase’s separate host-side model commands keep their own provider configuration.

Foundry reaches the agent on the Mac’s loopback port 50051. As in the Ubuntu installation, the agent trusts local gRPC callers. Use this mode on a machine where other local accounts and processes are trusted.

The launcher discovers per-user guest assets first, followed by assets in `Contents/Resources/strandcase-vm` of a locally assembled app. To try a specific image, pass `--ontology-agent-vm /absolute/path/to/guest-assets` to `desktop` or `workspace`. To skip it for a session, pass `--no-ontology-agent`. Choosing `--draft-model` or an explicit `--ontology-agent` also takes priority over discovery. Close the workspace before removing the per-user guest directory. Your case data lives separately. [Mac disk image recipe](../README.md#build-the-apple-silicon-disk-image) · [Guest source and license terms](LICENSING.md#apple-silicon-agent-guest)

## Local generation titles

The optional `strandcase-title-agent` command titles a Foundry ontology generation from its goal using an installed Ollama model. It serves `GetInfo`, `Title` and a title-role `Probe` from Foundry’s public `ontology_agent.v1.Agent` protocol. The new Go implementation is licensed under Apache-2.0. It uses the public contract at Foundry revision `17144c453f39d2ad3bace1f499543dda01791dfa`, version `4.35.0`. [Upstream protocol](https://github.com/HelixDB/helix-foundry/blob/17144c453f39d2ad3bace1f499543dda01791dfa/backend/pb/proto/ontology_agent/v1/agent.proto) · [Title request and result schemas](https://github.com/HelixDB/helix-foundry/tree/17144c453f39d2ad3bace1f499543dda01791dfa/backend/pb/proto/ontology_agent/v1/schema) · [Apache license](../LICENSE)

## Run with a workspace

On the Ubuntu workspace installation, start Ollama on loopback and choose a model from `ollama list`. Substitute its installed name for `MODEL:TAG`. To check whether the model can produce a title, then generate one from your own goal, run the following commands.

```sh
strandcase-title-agent -model 'MODEL:TAG' -probe-title
printf '%s\n' 'Map the donors and exhibitions in the museum archive.' |
  strandcase-title-agent -model 'MODEL:TAG' -title-stdin
```

The probe sends a synthetic archive goal through the same inference path as a real title. Its JSON report includes the model identity, timing and usage on success. The second command reads the goal from standard input and writes the title to standard output. Both work before you create a workspace.

To make that model available to Foundry’s title service in a fresh workspace, start either the desktop or browser version with the same option.

```sh
strandcase desktop --ollama-model 'MODEL:TAG'
# For browser access instead:
strandcase workspace --site --ollama-model 'MODEL:TAG'
```

The launcher starts the packaged helper, probes the model on `127.0.0.1:11434`, pins its digest for the session and stops the helper on workspace shutdown. A workspace without an active AI setting uses this route for title requests. Existing workspace or deployment AI settings take precedence. Foundry’s general **Test and save** flow checks draft, Ask, extract, verify and title together. The local helper can certify the title role. Use the portable document draft mode above, or configure a full agent for generation in this title-only setup. [Workspace setup](MCP.md) · [Foundry’s title routing](../upstream/foundry/backend/services/foundry-read/title.go)

For a workspace with a separate, configured full agent, the existing manual route is also available. Start `strandcase-title-agent -model 'MODEL:TAG'` in one terminal and `strandcase workspace --title-agent-port 50052` in another. The saved setting must select that local Ollama model with free pricing for document extraction, which Foundry also uses for generation titles. Select other local ports for a standalone helper with `-port` and `-ollama-url`. [Foundry’s title model selection](../upstream/foundry/backend/ai/agent.go)

The helper rejects cloud model aliases and forwarded model keys, disables redirects and calls only its configured loopback origin. It allows one model request at a time. A title goal can contain up to 32 KiB and its reply can use up to 128 output tokens. Foundry gives the title service four seconds and falls back to the first sentence of the goal if inference fails or takes longer. [Helper source](../upstream/foundry/backend/cmd/strandcase-agent/titleagent/agent.go) · [Foundry’s fallback](../upstream/foundry/backend/ontologygen/title.go)

## Compare hosted decision models

To run your own questions with the installed command, see [Model commands](MODELS.md). The developer evaluation checks whether six claims are supported, contradicted or unresolved by a set of fictional records. Two examples require abstaining, including a shared alias that could refer to either of two entities. Preview the exact evidence, questions and expected answers locally.

```sh
python3 scripts/evaluate_system1.py --show-fixture
```

Select a provider explicitly to send the fixture. Each selection makes one billable request. For a comparison, repeat `--provider` on the same command line. The report records the returned labels, correct answers, correct abstentions, elapsed time and available token usage. The evaluator runs separately from the installed application.

| Provider | Selection | Environment variable | API |
| --- | --- | --- | --- |
| TypeSafe Jev | `--provider typesafe` | `TYPESAFE_API_KEY` | [TypeSafe System One](https://docs.typesafe.ai/api/system-one) |
| OpenAI Decisions | `--provider openai` | `OPENAI_API_KEY` | [OpenAI Decisions](https://developers.openai.com/api/docs/guides/decisions) |
| Jev through Venice | `--provider venice` | `VENICE_API_KEY` | [Venice Jev](https://docs.venice.ai/models/jev) |

```sh
python3 scripts/evaluate_system1.py --provider typesafe --provider venice
```

In a live run, TypeSafe Jev 1.14.0 classified all six correctly in 248 ms. Jev through Venice also scored six in 565 ms. Each route abstained on both unresolved claims. These were two routes to the Jev family using one batch. For a local comparison, CPU-only Qwen3.5 0.8B Q4_K_M received the same records and claims through Ollama with a constrained JSON response. It scored two of six in 7.64 seconds, correctly abstaining twice and missing all four determinate claims.

This six-case fixture checks the integration and makes mistakes easy to inspect. Before using a model to propose graph links, evaluate it on a larger labeled set with ambiguous names, explicit negations and missing evidence. [Evaluation script](../scripts/evaluate_system1.py)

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

A fresh Linux workspace with CPU-only Ollama and Qwen3.5 0.8B Q4_K_M answered a Foundry read-service title request in 0.50 seconds. The output was “Museum Object Catalog: Donors & Exhibitions”. The owner MCP endpoint showed no active or pending general AI setting before or after this call. A missing model failed the standalone probe. The public stdin command also generated a title without an ontology agent. [Model card](https://huggingface.co/Qwen/Qwen3.5-0.8B) · [Workspace acceptance test](../scripts/ci/smoke_foundry_workspace.py)

The Linux amd64 build with Go 1.26.3 linked six external modules. gRPC and the generated Google RPC types carry Apache-2.0 terms. The Go runtime, Go networking, system and text modules, and Go protobuf implementation carry BSD-style terms outside the Apache-2.0/MIT preference. The inventory also records Go’s bundled notices and protobuf’s embedded edition defaults.

For redistribution, collect the Go, protocol and dependency notices for the exact built artifact. From the repository root, run the collector with the same Go toolchain and build environment. Model weights have their own terms and are installed by the owner.

```sh
CGO_ENABLED=0 python3 scripts/packaging/foundry_licenses.py \
  --binary "$HOME/.local/bin/strandcase-title-agent" \
  --module-dir upstream/foundry/backend --entry ./cmd/strandcase-agent \
  --output /tmp/strandcase-title-agent-notices
```

## Qualify the full agent on Apple Silicon

Run this check on an Apple Silicon Mac that allows Apple's Virtualization framework to start a Linux guest. Install the Strandcase app, its VM assets, and the Mac workspace prerequisite (MySQL 8.4). The qualification tool uses native arm64 Python 3.11+ and `grpcurl`. Close Strandcase and stop any Ollama instance listening on port 11434 for the duration of the test. The script starts a deterministic model fixture on that loopback port and uses a fresh temporary workspace.

From the matching source checkout, use the first command to exercise normal installed-image discovery. The second command exercises an explicitly selected image directory containing `Image` and `initramfs.cpio.gz`.

```sh
python3 scripts/ci/smoke_ontology_agent.py /Applications/Strandcase.app/Contents/MacOS/strandcase --macos-vm
python3 scripts/ci/smoke_ontology_agent.py /Applications/Strandcase.app/Contents/MacOS/strandcase --macos-vm /absolute/path/to/guest-assets
```

To qualify the Mac, the test must verify the app’s virtualization entitlement and the guest agent’s gRPC contract and build. It uploads two notes to one document set, approves both proposed sponsorships through owner MCP and reads their citations from the graph. It previews and saves a change to the extraction rule and checks that the parent remains current. Through MCP Tasks it asks “Which observatories does Alder Lab sponsor?” and checks that the Birch and Cedar statements cite their respective document IDs and exact UTF-8 byte ranges. After restarting the workspace and guest, it must reopen both versions, recover the graph and both citations, and confirm that a second question cancelled while pending is still cancelled. [Hardware acceptance test](../scripts/ci/smoke_ontology_agent.py)
