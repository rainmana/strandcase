# Strandcase

Strandcase is an independent paired fork of [Helix Foundry](https://github.com/HelixDB/helix-foundry) and [HelixDB](https://github.com/HelixDB/helix-db). The goal is one local installation for people investigating relationships between sources, people, systems, and documents. HelixDB created both upstream projects. This project has no affiliation with or endorsement from HelixDB.

**Engineering preview.** Strandcase runs Foundry’s schema viewer and a persistent HelixDB database on Linux, macOS and Windows. On Linux, one command also starts a persistent workspace with the original Foundry owner API and MCP server. It requires locally installed Foundry, MySQL and SeaweedFS executables. Add a prebuilt Foundry site to use the full interface in a browser or Tauri window. Ontology generation, ingestion and cited Ask still need the separate ontology agent and a configured model. Public installers are pending license review. [Feature parity](docs/PARITY.md) · [License decisions](docs/LICENSING.md) · [Native workspace setup](docs/MCP.md#start-a-persistent-workspace-on-linux)

## Run the preview

| Command | What opens |
| --- | --- |
| `strandcase` | Tauri desktop schema viewer. Select **Open ontology** to read a local export. The initial view uses Foundry’s Acme billing fixture. |
| `strandcase workspace --data-dir ./case-workspace` | Linux owner workspace. Starts the graph, SQL, object store and Foundry MCP. Add `--site /path/to/standalone/server.js` for the full site at `http://localhost:3000`. [Prerequisites and MCP access](docs/MCP.md#start-a-persistent-workspace-on-linux) |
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

The executable is `desktop/target/release/strandcase` or `strandcase.exe` on Windows. The schema viewer and graph engine embed everything they need beyond OS libraries. The Linux workspace uses the native services listed above. Only its optional full site requires Node at runtime. All modes run without Docker or a cloud account. The builder needs access to package registries on its first build. To build for a server without GUI libraries, append `--no-default-features --features database` to the Cargo command. That build supports `web`, `serve` and, on Linux, `workspace`.

### Native packages

The build matrix assembles a Debian package on Linux, an app bundle on macOS and a per-user NSIS installer on Windows. The macOS bundle targets macOS 13 or later for the Safari 16 web assets. The Windows build expects the system WebView2 Runtime. Each package includes the upstream attribution, its target dependency inventory, and the license and NOTICE texts collected from the installed Cargo and npm packages. CI extracts the Debian package, opens the macOS app bundle or installs the Windows package, then runs graph and web smoke tests against the packaged executable. Linux checks the rendered sample. macOS and Windows check for an app window when the runner has an interactive desktop.

Pull requests and pushes to `main` retain the dependency reports. After approving distribution of a particular revision, a maintainer can run **Strandcase build** manually on that revision and select **Retain tested native packages after license approval**. The run provides a Debian package, a compressed macOS app and a Windows installer as Actions artifacts. [Build runs](https://github.com/rainmana/strandcase/actions/workflows/build.yml)

To package a locally compiled release, generate the reports from the repository root, then run the same bundler used by CI. Replace `deb` with `app` or `nsis` on the matching OS.

```sh
python scripts/inventory.py --notices THIRD-PARTY-NOTICES.txt > license-inventory.json
cd desktop
npm exec --yes --package=@tauri-apps/cli@2.12.6 -- tauri bundle \
  --ci --no-binary-patching --bundles deb \
  --config '{"bundle":{"resources":{"../license-inventory.json":"licenses/dependency-inventory.json","../THIRD-PARTY-NOTICES.txt":"licenses/THIRD-PARTY-NOTICES.txt"}}}'
```

## Verification

```sh
python native/smoke.py desktop/target/release/strandcase
python desktop/smoke_web.py desktop/target/release/strandcase
python scripts/inventory.py > license-inventory.json
```

Use the executable’s `.exe` suffix on Windows. The graph test writes a node pair and edge, shuts down the engine, reopens the same directory and queries the edge. The web test checks the embedded resources and loopback binding. With Playwright Chromium installed, `node desktop/test-ui.mjs PATH_TO_BINARY` opens both upstream export formats, checks recovery from a bad file and records off-origin requests. To use an existing Chromium installation, set `CHROMIUM_PATH` to its executable. [MCP probe for a separately running Foundry owner endpoint](docs/MCP.md)

## Provenance

Both upstream histories are parents of the combined import. The source lives in [upstream/foundry](upstream/foundry) and [upstream/helix-db](upstream/helix-db). Nested upstream workflows, legacy installers and Dockerfiles are retained as source history and reference material. Strandcase builds from the top-level workflow and manifests described above.

| Source | Import revision |
| --- | --- |
| Helix Foundry | [17144c453f39d2ad3bace1f499543dda01791dfa](https://github.com/HelixDB/helix-foundry/commit/17144c453f39d2ad3bace1f499543dda01791dfa) |
| HelixDB | [76904050cc5d8ef925e182e518bc01c30208628f](https://github.com/HelixDB/helix-db/commit/76904050cc5d8ef925e182e518bc01c30208628f) |

Original license and attribution files remain alongside their sources. Strandcase contributions use Apache-2.0. See the [license](LICENSE), [Foundry attribution](NOTICE), [modification record](CHANGES.md), and [third-party review](docs/LICENSING.md).
