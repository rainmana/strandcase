# SPDX-License-Identifier: Apache-2.0
"""Capture a local MySQL registry through the owner API and verify its stored snapshot."""

from dataclasses import dataclass, replace
import hashlib
import time

from scripts.ci.smoke_foundry_workspace import action, require, tool


@dataclass(frozen=True)
class Registry:
    connector_id: str
    sync_id: str
    table: str

    @property
    def source_id(self):
        # Foundry's ontologyagent.TableSourceID, also exposed by the owner's get_version.
        identity = (self.connector_id + "\0" + self.table).encode("utf-8")
        return "src_" + hashlib.sha256(identity).hexdigest()[:16]


def _table(tables):
    require(len(tables) == 1, "Registry must expose exactly one table")
    table = tables[0]
    require(table["name"] in {"labs", "registry.labs"}, "Registry exposed the wrong table")
    require(table.get("primaryKey") == ["lab_id"], "Registry table lost its primary key")
    require([column["name"] for column in table["columns"]] == ["lab_id", "name", "city"],
            "Registry table has unexpected columns")
    return table


def _read_sync(client, workspace_id, registry):
    sync = tool(client, "helix_foundry_get_sync", {
        "workspace_id": workspace_id, "connector_id": registry.connector_id, "sync_id": registry.sync_id,
    })["sync"]
    require(sync["id"] == registry.sync_id, "Foundry returned a different registry sync")
    return sync


def verify_registry(client, api, workspace_id, registry):
    """Read the recorded sync and its table metadata without contacting the source."""
    path = f"/v1/workspaces/{workspace_id}/foundry/connectors/{registry.connector_id}"
    connector = api.call("GET", path)["connector"]
    require(connector["id"] == registry.connector_id and connector["workspaceId"] == workspace_id
            and connector["kind"] == "mysql", "Foundry returned a different registry connector")
    table = _table(connector.get("tables", []))
    require(table["name"] == registry.table and table["syncId"] == registry.sync_id
            and int(table["rowCount"]) == 2 and table.get("syncedAt"),
            "The connector does not show the expected two-row registry snapshot")
    sync = _read_sync(client, workspace_id, registry)
    require(sync["status"] == "succeeded" and sync["rows_synced"] == 2 and sync.get("finished_at"),
            "Registry sync history did not confirm both rows")


def sync_registry(client, api, workspace_id, config):
    path = f"/v1/workspaces/{workspace_id}/foundry/connectors"
    created = api.call("POST", path, {"name": "Lab registry", "config": config})
    table = _table(created["discovery"]["tables"])
    connector = created["connector"]
    connector_id = connector["id"]
    sync = connector.get("lastSync")
    if not sync:
        try:
            sync = action(client, "sync_connector", f"connector:{workspace_id}/{connector_id}", {})
        except RuntimeError:
            # Creation also schedules a sync. A concurrent scheduler can claim it first.
            sync = api.call("GET", f"{path}/{connector_id}")["connector"].get("lastSync")
            if not sync:
                raise
    return _wait_for_sync(client, api, workspace_id, Registry(connector_id, sync["id"], table["name"]))


def resync_registry(client, api, workspace_id, previous, *, change):
    """Sync the same connector again and check the exact row changes."""
    expected = {
        "relocate": {"updates": 1, "inserts": 0, "deletes": 0},
        "replace": {"updates": 0, "inserts": 1, "deletes": 1},
    }[change]
    sync = action(client, "sync_connector", f"connector:{workspace_id}/{previous.connector_id}", {})
    require(sync["id"] != previous.sync_id, "The registry resync returned the previous sync ID")
    registry = _wait_for_sync(client, api, workspace_id, replace(previous, sync_id=sync["id"]))
    detail = api.call("GET", f"/v1/workspaces/{workspace_id}/foundry/connector-syncs/{sync['id']}")["sync"]
    changes = detail.get("tables", [])
    require(detail["id"] == registry.sync_id and detail["connectorId"] == registry.connector_id
            and len(changes) == 1 and changes[0]["table"] == registry.table and changes[0]["kind"] == "changes",
            "The registry resync did not report changes for the expected table")
    counts = {key: int(changes[0].get(key, 0)) for key in expected}
    require(counts == expected, f"Expected registry changes {expected}, got {counts}")
    return registry


def _wait_for_sync(client, api, workspace_id, registry):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        sync = _read_sync(client, workspace_id, registry)
        if sync["status"] == "succeeded":
            verify_registry(client, api, workspace_id, registry)
            return registry
        require(sync["status"] in {"queued", "running"},
                f"Registry sync {registry.sync_id} ended {sync['status']}")
        time.sleep(0.5)
    raise TimeoutError(f"Registry sync {registry.sync_id} did not finish within 120s")
