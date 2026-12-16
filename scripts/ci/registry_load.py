# SPDX-License-Identifier: Apache-2.0
"""Read the registry snapshot pinned to each load through Foundry's owner APIs."""

from dataclasses import replace
import time

from scripts.ci.smoke_foundry_workspace import action, require, tool


def _load(api, case):
    path = f"/v1/workspaces/{case.workspace_id}/foundry/ontologies/{case.ontology_id}/loads/{case.load_id}"
    load = api.call("GET", path)["load"]
    require(load["id"] == case.load_id and load["versionId"] == case.version_id,
            "Foundry returned a different load or schema version")
    return load


def verify_load_snapshot(api, case):
    """Correlate this load with its original sync, even after newer syncs."""
    registry = case.registry
    load = _load(api, case)
    sources = load.get("sources", [])
    require(load["status"] == "ready" and len(sources) == 1, "Expected a ready load with one table snapshot")
    source, = sources
    require(source["connectorId"] == registry.connector_id and source["table"] == registry.table
            and source["syncId"] == registry.sync_id and source.get("syncedAt"),
            "Load lost its association with the expected registry snapshot")
    sync = api.call("GET", f"/v1/workspaces/{case.workspace_id}/foundry/connector-syncs/{registry.sync_id}")["sync"]
    require(sync["id"] == registry.sync_id and sync["connectorId"] == registry.connector_id
            and sync["status"] == "CONNECTOR_SYNC_STATUS_SUCCEEDED" and int(sync["rowsSynced"]) == 2,
            "The load's sync history does not confirm both registry rows")
    sets = load.get("documentSets", [])
    require(len(sets) == 1 and sets[0]["setId"] == case.document_set_id and sets[0].get("routed")
            and sets[0].get("read") == len(case.document_ids), "Load did not read the original document set")


def reload_registry(client, api, case, *, registry=None):
    """Load the same version from the latest sync, retaining earlier loads for comparison."""
    verify_load_snapshot(api, case)
    if registry is not None:
        require(registry.source_id == case.registry.source_id and registry.sync_id != case.registry.sync_id,
                "Expected a new sync of the same table for the manual load")
    target = f"ontology:{case.workspace_id}/{case.ontology_id}"
    created = action(client, "create_load", target, {"version_id": case.version_id})
    require(created["id"] != case.load_id, "Loading the same version reused the previous load")
    staged = replace(case, load_id=created["id"], registry=registry or case.registry)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        load = _load(api, staged)
        if load["status"] == "ready":
            require(load.get("current"), "The new ready load did not become current")
            verify_load_snapshot(api, staged)
            return staged
        require(load["status"] == "writing", f"The new registry load ended {load['status']}")
        time.sleep(0.5)
    raise TimeoutError("The new registry load did not finish within 180s")


def refreshed_registry_load(client, api, staged, registry):
    """Wait for the default refresh, which may update or replace the staged load."""
    scope = {"workspace_id": staged.workspace_id, "ontology_id": staged.ontology_id}
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        current = tool(client, "helix_foundry_get_ontology", scope)["ontology"]["current_load"]["id"]
        case = replace(staged, load_id=current, registry=registry)
        load = _load(api, case)
        if any(s.get("syncId") == registry.sync_id for s in load.get("sources", [])):
            verify_load_snapshot(api, case)
            return case
        time.sleep(1)
    raise TimeoutError("Foundry did not refresh the current load to the second registry sync within 180s")
