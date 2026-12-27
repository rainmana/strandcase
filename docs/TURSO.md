# Embedded Turso metadata

The developer build of the Foundry service stores owner MCP write confirmations in a local Turso Database file. The standard installers still use MySQL. Both builds need the usual workspace prerequisites, including MySQL for the rest of Foundry. The graph stays in HelixDB and the object store is unchanged. The Turso adapter uses no cloud account, sync URL or network service.

## Try a disposable workspace

Start with an installed Ubuntu workspace package, a checkout of the same revision and the [backend Go toolchain](../upstream/foundry/backend/go.mod). Stop any other Strandcase workspace using the same ports. From the repository root, run the following in a shell.

```sh
trial=$(mktemp -d)
(
  cd upstream/foundry/backend
  CGO_ENABLED=0 go build -mod=readonly -tags strandcase_turso -o "$trial/foundry-turso" ./cmd/foundry
)
strandcase workspace --data-dir "$trial/workspace" --foundry "$trial/foundry-turso" --mcp-port 18983
```

Connect an [owner MCP client](MCP.md) to the selected port. Stop the workspace before switching backends. To return to the packaged service, repeat the last command without the `--foundry` option and its value. This exercise changes the test workspace. Keep real cases on the standard build.

Each backend trusts only its own five-minute confirmations. Switching does not copy or revoke them. Prepare a new confirmation on the active backend after a switch. If a previous request was interrupted, check the operation’s state first. Consuming a confirmation and performing its requested action are separate operations, as in Foundry.

## Storage and concurrency

The launcher holds its exclusive workspace lock. One Foundry process opens `metadata-<workspace-id>.db` in that private directory. Keep the database and its companion files together. The adapter refuses linked files and unexpected schemas. It stores the token digest, binding, expiry and consumption time. It never stores the plaintext token.

[Turso supports concurrent writers](https://docs.turso.tech/tursodb/concurrent-writes). The adapter selects MVCC journaling and starts each write with `BEGIN CONCURRENT` on a dedicated connection. Independent writes can overlap. Two callers can read the same unspent confirmation, but only one may commit the update. On a busy or write conflict the adapter retries the whole transaction up to seven times, including the ownership, payload and expiry checks. Callbacks must avoid external side effects. [Multi-process access](https://docs.turso.tech/feature-status) remains experimental.

## Verify the port

Run the Go checks without a MySQL test server. The tests use temporary local files and include overlapping writes, a forced stale snapshot, abrupt process exit, confirmation races and lease recovery.

```sh
(
  cd upstream/foundry/backend
  export CGO_ENABLED=0
  go test -mod=readonly -tags strandcase_turso ./local/tursodb
  go test -mod=readonly -tags strandcase_turso ./local/directory -run Turso
  go test -mod=readonly -tags strandcase_turso ./cmd/foundry -run Turso
)
```

After building the tagged service, stop the interactive workspace and run the [Linux acceptance test](../scripts/ci/smoke_turso.py) from the same shell.

```sh
python3 scripts/ci/smoke_turso.py /usr/bin/strandcase "$trial/foundry-turso"
```

The test creates a disposable workspace with the packaged service. It switches to Turso, rejects the pending MySQL confirmation and a changed payload, executes a fresh Turso confirmation after restart, refuses replay on the next launch, then reopens the ontology with the packaged service. It checks the MySQL confirmation table throughout the switch. [CI](../.github/workflows/build.yml) traces IP connections on Linux, runs the shared confirmation contract against MySQL and tests the tagged adapter on Linux, macOS and Windows.

## Remaining work before switching installers

1. The [connector queue](../upstream/foundry/backend/local/tursodb/syncs.go) supports enqueue, history, claims, renewal, requeue, retries, terminal outcomes and recovery of expired leases. It rejects terminal schedule updates. Keep live workers on MySQL until connector records, schedules, snapshot history and change batches can share transactions with their lease checks.
2. Port the remaining directory and application tables, migrations and workers. Compare workspace isolation, timestamp and sort behavior, cancellation, jobs and saved evidence against MySQL. Keep MySQL available as an external data source.
3. Build a migration that leaves the source intact and verifies identifiers, relationships, citations and outstanding jobs before switching. Exercise backup, restore, failure and rollback on every platform.
4. Complete the [native library review](LICENSING.md#embedded-turso-developer-build) and installer tests. Remove the private MySQL service and setup steps once a complete workspace can operate without them.
