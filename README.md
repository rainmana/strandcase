<!-- markdownlint-disable MD033 -->
<h1 align="center">
  <img src="docs/assets/strandcase-mark.png" width="112" height="112" alt="Strandcase logo, a woven S with an amber endpoint"><br>
  Strandcase
</h1>

<p align="center"><strong>Map relationships across notes and PDFs. Follow a citation back to the passage it came from.</strong></p>

<p align="center">
  <a href="https://github.com/rainmana/strandcase/actions/workflows/build.yml"><img alt="Native installer build status" src="https://github.com/rainmana/strandcase/actions/workflows/build.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="Strandcase code license: Apache 2.0" src="https://img.shields.io/badge/Strandcase_code-Apache_2.0-12655d"></a>
  <a href="https://github.com/rainmana/strandcase/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/rainmana/strandcase?style=flat&amp;color=f2b746"></a>
</p>

<p align="center">
  <a href="#install-on-apple-silicon"><img alt="Install on macOS for Apple Silicon" src="https://img.shields.io/badge/macOS-Apple_Silicon-12655d?style=for-the-badge"></a>
  <a href="#install-on-windows-x64"><img alt="Install on Windows x64" src="https://img.shields.io/badge/Windows-x64-12655d?style=for-the-badge"></a>
  <a href="#install-the-ubuntu-workspace"><img alt="Install on Ubuntu amd64" src="https://img.shields.io/badge/Ubuntu-amd64-12655d?style=for-the-badge"></a>
</p>
<p align="center"><a href="docs/MCP.md">Connect an MCP client</a> · <a href="#project-status">Project checklist</a> · <a href="#star-history">Star history</a></p>
<!-- markdownlint-enable MD033 -->

Strandcase is a local-first workspace for investigating connections between people, systems, and documents. It runs on your computer with a Tauri desktop app, an optional browser interface and no Docker requirement. It is an independent paired fork of [Helix Foundry](https://github.com/HelixDB/helix-foundry) and [HelixDB](https://github.com/HelixDB/helix-db). HelixDB created both upstream projects. This project has no affiliation with or endorsement from HelixDB.

**Engineering preview.** The Ubuntu amd64, Apple Silicon and Windows x64 packages include HelixDB, Foundry’s API and owner MCP service, its local website and Node runtime, a filesystem-backed S3 gateway, and a local agent for titles and document-based ontology drafts. MySQL comes from APT on Ubuntu, Homebrew on Mac, and a separate Oracle MySQL Community Server 8.4 installation on Windows. Ubuntu 24.04 amd64 users can also install HelixDB’s full ontology agent for extraction and cited Ask. [Feature parity](docs/PARITY.md) · [License inventory](docs/LICENSING.md)

To draft a schema from notes and text-based PDF reports, start the installed app with `strandcase desktop --draft-model MODEL:TAG` using an installed Ollama model. Each proposed type and link carries a quotation from a selected document. With inference offline, you can change whether the extraction rule creates entities, save a child version, compare its settings with its parent, and reopen its original PDF citations. [Portable draft walkthrough](docs/AGENT.md#draft-an-ontology-from-documents-on-windows-macos-or-linux)

## Install on Windows x64

Install Oracle MySQL Community Server **8.4 LTS (x64)**. The MSI’s default installation directory works with Strandcase. You can also extract Oracle’s ZIP and set the user environment variable `STRANDCASE_MYSQL_HOME` to its installation directory (the parent of `bin`). Strandcase starts a private database for your Windows account. Its data is separate from any MySQL service you already run. [Oracle downloads](https://dev.mysql.com/downloads/mysql/8.4.html?os=3)

Run the Strandcase `-setup.exe`, then open **Strandcase** from Start. The installer includes the Foundry website, its Node runtime, and the graph and object-storage executables. It uses the Windows WebView2 Runtime. Closing the Foundry window stops the workspace.

For browser access, run the installed `strandcase.exe workspace --site` and open `http://localhost:3000`. For MCP alone, run `strandcase.exe workspace`. The default workspace is `%LOCALAPPDATA%\Strandcase\workspace`. [Owner token and backup](docs/MCP.md#start-a-persistent-workspace-on-windows)

## Install on Apple Silicon

The Tauri preview runs on M-series MacBooks. The app declares macOS 13.5 as its minimum, and CI tests installation and Finder launch on macOS 15. You can build the disk image on your Mac. Merge builds test the image and retain license reports. A maintainer can make an approved image downloadable through a manual Actions run. The preview app is ad hoc signed. Gatekeeper may block a copy downloaded from GitHub. A Developer ID signature and Apple notarization are still pending. [Build the Mac preview](#build-the-apple-silicon-disk-image) · [Installer downloads](#download-a-tested-installer)

The build directions include the MySQL runtime. If you already have a disk image, run `brew install mysql@8.4` to install the database prerequisite. Open the image, drag **Strandcase** to **Applications**, then open **Strandcase** in Finder. It starts Foundry, owner MCP and a private MySQL instance for your account. Quitting the app stops the workspace.

You can upload documents and reopen existing PDF citations without a model. Generating a portable draft uses a local Ollama model. For full extraction and graph-backed Ask, the optional ARM64 Linux agent runs through Apple’s Virtualization framework and still awaits qualification on a physical Mac. [Portable drafts](docs/AGENT.md#draft-an-ontology-from-documents-on-windows-macos-or-linux) · [Optional Mac agent](docs/AGENT.md#run-the-linux-agent-on-apple-silicon)

For a browser and MCP session, quit the desktop app and run the following command.

```sh
/Applications/Strandcase.app/Contents/MacOS/strandcase workspace --site
```

Open `http://localhost:3000` for Foundry. MCP clients connect to `http://localhost:8081/mcp` with the owner token. Your workspace lives in `~/Library/Application Support/Strandcase/workspace`. [Owner credentials and backup](docs/MCP.md#start-a-persistent-workspace-on-apple-silicon)

## Install the Ubuntu workspace

Run this command from the directory containing the full workspace `.deb` built below.

```sh
sudo apt install ./Strandcase_0.1.0-dev_amd64.deb
```

Open **Strandcase** from the applications menu to start Foundry and its private workspace. The menu entry runs `strandcase desktop`. Close the window to stop its services. For a browser, run `strandcase workspace --site` and open `http://localhost:3000`. For MCP alone, run `strandcase workspace` and connect to `http://localhost:8081/mcp`. Each mode uses the same data directory. [Owner authentication, backup and existing workspaces](docs/MCP.md#start-a-persistent-workspace-on-linux)

For extraction and cited Ask on **Ubuntu 24.04 amd64**, close Strandcase and run this once as your normal user. It downloads HelixDB’s three pinned Linux programs directly from its registry and verifies their hashes. Reopen Strandcase and choose **Test and save** in Foundry’s AI settings. Desktop, browser and MCP sessions then use the same agent. [Agent setup, install locations and overrides](docs/AGENT.md#use-the-full-ontology-agent-on-ubuntu)

```sh
strandcase-install-ontology-agent
```

To check an installed Ollama model before using it, run `strandcase-title-agent -model 'MODEL:TAG' -probe-title`. For evidence classification with Jev or text generation with Venice and other OpenAI-compatible providers, use the installed model CLI on any of the three platforms. [Model commands and token limits](docs/MODELS.md) · [Local titles and the six-case evaluation](docs/AGENT.md)

To review a held relationship against its source quotation, start `strandcase desktop --decision-provider typesafe` or use `--decision-provider venice`. Open the loaded ontology’s **Review** page and select **Check evidence**. The result links to the cited passage. The analyst controls approval. [Reviewing relationships with Jev](docs/MODELS.md#check-a-relationship-in-foundry)

## Run the preview

| Command | What opens |
| --- | --- |
| `strandcase viewer` | Tauri desktop schema viewer. Select **Open ontology** to read a local export. The initial view uses Foundry’s Acme billing fixture. |
| `strandcase workspace --data-dir ./case-workspace` | Local owner workspace on all three platforms. Starts the graph, SQL, object store and Foundry MCP. Add `--site` for the full site at `http://localhost:3000`. [Prerequisites and MCP access](docs/MCP.md#start-a-persistent-workspace-on-linux) |
| `strandcase model decide\|chat\|info` | Classify evidence, send a text prompt or read the selected model’s advertised limits. [Usage and provider setup](docs/MODELS.md) |
| `strandcase evidence put\|get --data-dir ./evidence` | Save a resolved graph load and verify its original CSV rows and document quotations offline. [Example and limits](docs/EVIDENCE.md) |
| `strandcase foundry --port 3000` | A Tauri window on the full Foundry site at `http://localhost:3000`. Start the local site and backend first. |
| `strandcase web --port 8787` | The same viewer at `http://127.0.0.1:8787`. Files stay in the browser. Port `0` chooses a free port and prints the address. |
| `strandcase serve --data-dir ./case-data` | A persistent HelixDB instance. HTTP defaults to `127.0.0.1:6969` and gRPC to `127.0.0.1:6970`. Use `serve --help` for options. |

Closing the desktop window ends the viewer. Ctrl-C stops the foreground server or workspace. Reopen the same data directory to resume. Processes and data directories belong to the current OS user. The browser listener serves only the compiled viewer assets. The separate database listener gives local OS processes direct read/write access to that instance. Use a private user account for sensitive work.

## Build from source

Use the Rust toolchain pinned in [rust-toolchain.toml](upstream/helix-db/rust-toolchain.toml), Node 24, pnpm 10.17.0 and a C/C++ toolchain with CMake. Desktop builds use the native webview on each OS. Linux needs GTK 3 and WebKitGTK 4.1 development packages. Windows needs the MSVC C++ tools, NASM and WebView2. macOS needs Xcode command line tools. The workflow contains the runner setup. [Three-platform build](.github/workflows/build.yml)

```sh
pnpm --dir upstream/foundry install --frozen-lockfile --ignore-scripts
node desktop/build-ui.mjs
cargo build --locked --release --manifest-path desktop/Cargo.toml
```

The executable is `desktop/target/release/strandcase` or `strandcase.exe` on Windows. The schema viewer and graph engine embed everything they need beyond OS libraries. The native workspace installers supply the local site and Node. A source build can use separately installed services and a standalone site. All modes run without Docker or a cloud account. The builder needs access to package registries on its first build. To build for a server without GUI libraries, append `--no-default-features --features database` to the Cargo command. That build supports `web`, `serve` and `workspace`.

### Native packages

Look for the woven green S with an amber dot in Finder, the Windows Start menu, and the Ubuntu applications menu. The Windows setup executable uses the same mark.

The build matrix assembles a Debian package on Linux, an Apple Silicon disk image on macOS and a per-user NSIS installer on Windows. The Mac app declares macOS 13.5 as its minimum for the bundled Node runtime. The workspace CI target is macOS 15 on Apple Silicon. The Windows build expects the system WebView2 Runtime. Each package includes the upstream attribution, its target dependency inventory, and the license and NOTICE texts collected from the installed Cargo and npm packages. CI installs the full Debian package and its declared dependencies with APT, mounts the Mac disk image and copies its app or installs the Windows package, then runs graph and web smoke tests against the packaged executable. Linux checks the rendered sample. macOS and Windows check for an app window when the runner has an interactive desktop.

Pull requests and pushes to `main` retain the dependency reports. A manual run can also retain tested packages for the approved platforms. [Installer downloads](#download-a-tested-installer)

For manual Linux and Windows packaging, generate the reports from the repository root. The example below bundles the Linux desktop. The Apple Silicon preview build generates its own reports.

```sh
python scripts/inventory.py --notices THIRD-PARTY-NOTICES.txt --covered-sources desktop/target/covered-sources > license-inventory.json
cd desktop
npm exec --yes --package=@tauri-apps/cli@2.12.6 -- tauri bundle \
  --ci --no-binary-patching --bundles deb \
  --config '{"bundle":{"resources":{"../license-inventory.json":"licenses/dependency-inventory.json","../THIRD-PARTY-NOTICES.txt":"licenses/THIRD-PARTY-NOTICES.txt","target/covered-sources/":"licenses/covered-sources/"}}}'
```

### Download a tested installer

For a Mac download, a maintainer first reviews redistribution of the standard Apple Silicon package for the selected revision. An installer artifact in this public repository is available to signed-in users with read access. [Mac distribution terms](docs/LICENSING.md#apple-silicon-workspace-distribution) · [Outstanding review](docs/LICENSING.md#external-redistribution-review)

1. Open **Actions → Strandcase build → Run workflow** and select the reviewed branch or tag.
2. Choose **Apple Silicon Mac only**, check **Retain tested native packages after license approval**, and run the workflow. Choose **All platforms** only when distributing all three installers has been approved.
3. After the Mac job passes, open **Download the installer ZIP** in the job summary, or select `strandcase-macos-15-ARM64` under **Artifacts** on the run page. Extract the ZIP. To verify the disk image, run `shasum -a 256` on the extracted DMG and compare the digest with the Mac job summary for that commit.
4. Install MySQL with `brew install mysql@8.4`, open the DMG, drag **Strandcase** into **Applications**, and launch it from Finder. [Build runs](https://github.com/rainmana/strandcase/actions/workflows/build.yml)

### Build the Windows workspace installer

On x64 Windows, build the release executable and generate the license inventory above. From the repository root, use PowerShell, Python 3.11+, Go 1.26.3, Node 24, pnpm 10.17.0 and Git. Choose a short build directory on a local NTFS drive.

```powershell
$work = Join-Path $env:TEMP "scw"
$config = Join-Path $work "bundle.json"
python scripts/packaging/prepare_windows_runtime.py --work-dir $work --cache-dir "$work/inputs" --config $config
Push-Location desktop
npm exec --yes --package=@tauri-apps/cli@2.12.6 -- tauri bundle --ci --no-binary-patching --bundles nsis --config $config
Pop-Location
```

### Build the Apple Silicon disk image

Open Terminal on your Apple Silicon Mac (`uname -m` should print `arm64`). On a fresh Mac, run `xcode-select --install` and finish installing the Command Line Tools. Install Homebrew and follow its shell setup instructions so `brew` is available in Terminal. [Homebrew](https://brew.sh/)

Install the build tools and the MySQL runtime, and put the Homebrew tools on this shell’s path. The builder uses Python 3.11 or later, Node 24, and the repository’s pinned Rust, Go and pnpm versions.

```sh
brew install cmake go node@24 python@3.13 rustup mysql@8.4
export PATH="$(brew --prefix node@24)/bin:$(brew --prefix rustup)/bin:$(brew --prefix python@3.13)/libexec/bin:$PATH"
```

From the directory where you want to keep the source, run the following. For an existing checkout, run the build command from its root.

```sh
git clone https://github.com/rainmana/strandcase.git
cd strandcase
./scripts/build-macos-preview.sh
```

The first build downloads tools and dependencies. It produces a disk image containing the Tauri app, Foundry, the local services, and third-party notices and applicable source archives. Open the image and drag **Strandcase** to **Applications**. CI mounts the same image and checks the installed app’s signature, files and workspace behavior. [Build workflow](.github/workflows/build.yml)

```sh
open desktop/target/release/bundle/dmg/Strandcase-0.1.0-dev-macOS-arm64.dmg
```

For a personal DMG with the Linux agent already inside, run the following on a Mac after building the preview. The packager verifies the assets, re-signs the personal app ad hoc with the virtualization entitlement, and leaves the standard distribution guest-free. Use a local copy of the app you want to package. The resulting DMG still requires the Mac workspace’s MySQL 8.4 prerequisite. [Guest licensing](docs/LICENSING.md#apple-silicon-agent-guest)

```sh
app=desktop/target/release/bundle/macos/Strandcase.app
python3 scripts/packaging/build_apple_vm_guest.py --output desktop/target/apple-guest
python3 scripts/packaging/prepare_macos_runtime.py --app "$app" --vm-assets desktop/target/apple-guest
python3 scripts/packaging/build_macos_dmg.py "$app" desktop/target/personal-dmg
```

### Build the full Ubuntu installer

The Tauri command above produces the base package. From the repository root on amd64 Linux, use Python 3.11+, Go 1.26.3, Node 24, pnpm 10.17.0, git, and dpkg-deb. The builder compiles the sidecars, builds the production local site, collects third-party materials and writes the combined package. It fetches pinned build inputs. The installed app starts without contacting package registries.

```sh
python3 scripts/packaging/prepare_linux_runtime.py \
  --base-deb desktop/target/release/bundle/deb/Strandcase_0.1.0-dev_amd64.deb \
  --output desktop/target/workspace/Strandcase_0.1.0-dev_amd64.deb \
  --work-dir desktop/target/workspace-build --cache-dir desktop/target/workspace-inputs
```

To carry the official Linux agent to a second Ubuntu 24.04 amd64 machine, build a single personal-use package from the **full workspace** package. Only the packaging machine needs access to HelixDB’s registry. The resulting package also needs the usual Ubuntu dependencies, including MySQL, available from APT or a local mirror.

```sh
python3 scripts/packaging/build_linux_installer.py \
  --base-deb desktop/target/workspace/Strandcase_0.1.0-dev_amd64.deb \
  --with-ontology-agent --output ./strandcase-with-agent.deb
sudo apt install --reinstall ./strandcase-with-agent.deb
```

This optional package contains third-party code under additional licenses. The available upstream materials do not establish a complete dependency or notice inventory for redistribution. [Agent license findings](docs/LICENSING.md#ontology-agent)

The original license texts, source archives and inventories for the Go services and full website are under `/usr/share/doc/strandcase/`. The desktop executable’s materials are under `/usr/lib/Strandcase/licenses/`. Check the remaining redistribution questions before sending binaries to others. [Licensing](docs/LICENSING.md)

To reuse a site build with `--site-dist`, run `NEXT_PUBLIC_FOUNDRY_MODE=local NEXT_PUBLIC_APP_ENV=prod STRANDCASE_PACKAGE_SITE=1 pnpm exec next build --webpack` from `upstream/foundry` first. This records the frontend dependencies for that build’s license inventory.

## Verification

```sh
python native/smoke.py desktop/target/release/strandcase
python desktop/smoke_web.py desktop/target/release/strandcase
python scripts/ci/smoke_model_endpoints.py desktop/target/release/strandcase
python scripts/inventory.py > license-inventory.json
```

Use the executable’s `.exe` suffix on Windows. The graph test writes a node pair and edge, shuts down the engine, reopens the same directory and queries the edge. It also checks the [native evidence store](docs/EVIDENCE.md) across restarts and rejects altered citations. The web test checks the embedded resources and loopback binding. With Playwright Chromium installed, `node desktop/test-ui.mjs PATH_TO_BINARY` opens both upstream export formats, checks recovery from a bad file and records off-origin requests. To use an existing Chromium installation, set `CHROMIUM_PATH` to its executable. [MCP probe for a separately running Foundry owner endpoint](docs/MCP.md)

## Provenance

Both upstream histories are parents of the combined import. The source lives in [upstream/foundry](upstream/foundry) and [upstream/helix-db](upstream/helix-db). Nested upstream workflows, legacy installers and Dockerfiles are retained as source history and reference material. Strandcase builds from the top-level workflow and manifests described above.

| Source | Import revision |
| --- | --- |
| Helix Foundry | [17144c453f39d2ad3bace1f499543dda01791dfa](https://github.com/HelixDB/helix-foundry/commit/17144c453f39d2ad3bace1f499543dda01791dfa) |
| HelixDB | [76904050cc5d8ef925e182e518bc01c30208628f](https://github.com/HelixDB/helix-db/commit/76904050cc5d8ef925e182e518bc01c30208628f) |

Original license and attribution files remain alongside their sources. Strandcase contributions use Apache-2.0. See the [license](LICENSE), [Foundry attribution](NOTICE), [modification record](CHANGES.md), and [third-party review](docs/LICENSING.md).

## Star history

<!-- markdownlint-disable MD033 -->
<a href="https://www.star-history.com/?repos=rainmana%2Fstrandcase&amp;type=date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=rainmana%2Fstrandcase&amp;type=date&amp;theme=dark">
    <img src="https://api.star-history.com/chart?repos=rainmana%2Fstrandcase&amp;type=date" alt="Strandcase GitHub stars over time" width="660">
  </picture>
</a>
<!-- markdownlint-enable MD033 -->

[View stargazers on GitHub](https://github.com/rainmana/strandcase/stargazers)

## Project status

### Available in the engineering preview

- [x] Run Foundry on a local HelixDB workspace in a Tauri window or a browser, and connect an MCP client to Foundry’s original owner service. [Workspace and MCP](docs/MCP.md)
- [x] Draft an ontology from notes and text-based PDFs with local Ollama. With the model offline, toggle whether a rule can create entities, save a child version, compare it with its parent and reopen the original PDF citations. [Portable drafts and revisions](docs/AGENT.md#revise-a-saved-extraction-rule-offline)
- [x] Preserve original UTF-8 sources and exact row and quote ranges in a standalone Rust graph store. Verify the saved evidence offline and test a mixed load with the upstream Read RPC. [Native evidence](docs/EVIDENCE.md)
- [x] Use Jev-compatible endpoints for evidence decisions and OpenAI-compatible endpoints for text generation. [Model support](docs/MODELS.md)
- [x] Install the optional full Helix agent on Ubuntu 24.04 amd64 for extraction and cited Ask. [Ubuntu agent](docs/AGENT.md#use-the-full-ontology-agent-on-ubuntu)
- [x] Compare saved Ask answers across MySQL updates, insertions and deletions on Linux. When a lab’s row disappears, its two cited sponsorships survive. Earlier locations remain verifiable on retained graph loads after restart. MCP clients can poll or cancel pending questions. [Ask tasks](docs/MCP.md#follow-an-ask-question-as-an-mcp-task)
- [x] Store owner MCP confirmations in embedded Turso in an opt-in developer build. Test concurrent use, restart and replay protection. [Try the storage port](docs/TURSO.md)
- [x] Remove Foundry’s Databuddy tracker and HelixDB’s product-metrics dependency. [Removal and network checks](docs/PARITY.md)
- [x] Build and test native installers in GitHub Actions for Ubuntu amd64, Apple Silicon and Windows x64. An approved manual run can retain just the Mac installer and report its SHA-256 checksum. [Personal Mac build](#build-the-apple-silicon-disk-image) · [Installer downloads](#download-a-tested-installer)

### Work still open

- [ ] Verify full-agent extraction, approval and cited Ask on a physical Apple Silicon Mac. [Hardware acceptance test](docs/AGENT.md#qualify-the-full-agent-on-apple-silicon)
- [ ] Connect native evidence storage to structured ingestion, extraction and the workspace. [Current scope](docs/EVIDENCE.md#current-scope)
- [ ] Verify other connectors, extraction across multiple document sets, and the remaining graph and MCP contracts. [Parity criteria](docs/PARITY.md) · [MCP inventory](docs/MCP.md)
- [ ] Move the remaining metadata and live workers to Turso, migrate existing workspaces and remove the separate MySQL setup. [Storage milestones](docs/TURSO.md#remaining-work-before-switching-installers)
- [ ] Complete network checks across the final packages, including startup, import, queries and shutdown. [Telemetry and egress coverage](docs/PARITY.md)
- [ ] Resolve third-party redistribution obligations, sign release installers and notarize the Mac app for public download. [Redistribution review](docs/LICENSING.md#external-redistribution-review)
