// SPDX-License-Identifier: Apache-2.0
import * as toml from "smol-toml";
import { isRecord } from "../../../shared/json";
import type { OntologyEdit, OntologyVersion } from "../../../shared/wfe";
import { editItems, stageEdit } from "./edit-model";
import type { AgentBundle } from "./model";

const routeId = "extraction.documents";

// The original generation carries its scoped marker. Only a child saved by
// the portable revision worker also carries the server's lineage flag.
export function portableDraftMarker(version: OntologyVersion) {
  const definition = version.definition;
  const view = definition?.draft;
  const marker = isRecord(view) && view.strandcase_document_draft;
  const parent = definition?.parent_version_id;
  const child =
    version.source === "ONTOLOGY_SOURCE_MANUAL" &&
    definition?.strandcase_portable_revision === true &&
    typeof parent === "string" &&
    /^[A-Za-z0-9_-]{1,128}$/.test(parent) &&
    parent !== version.id;
  if (
    (version.source !== "ONTOLOGY_SOURCE_GENERATED" && !child) ||
    !version.generationId ||
    version.evidenceWithheld ||
    !isRecord(marker) ||
    marker.version !== 1 ||
    typeof marker.set_id !== "string" ||
    !marker.set_id ||
    version.documentSetIds?.length !== 1 ||
    marker.set_id !== version.documentSetIds[0] ||
    !isRecord(marker.passages)
  )
    return undefined;
  return { setId: marker.set_id, passages: marker.passages };
}

export function portableCreationRoute(
  version: OntologyVersion,
  bundle: AgentBundle,
) {
  const marker = portableDraftMarker(version);
  if (
    !marker ||
    bundle.status !== "done" ||
    !bundle.ontology.ok ||
    !bundle.mappings.ok ||
    !bundle.routes.ok ||
    bundle.routes.value.length !== 1
  )
    return undefined;
  const [route] = bundle.routes.value;
  if (
    route.name === "documents" &&
    route.documents.kind === "sets" &&
    route.documents.ids.length === 1 &&
    route.documents.ids[0] === marker.setId &&
    route.types.length &&
    bundle.items[routeId]?.toml
  )
    return route;
}

// Stage a complete Foundry put item while preserving its sets, links and all
// other type settings. Restoring the saved value drops an unchanged edit.
export function togglePortableCreation(
  bundle: AgentBundle,
  edits: OntologyEdit[],
  type: string,
  create: boolean,
): OntologyEdit[] {
  const staged = edits.find((edit) => edit.put?.itemId === routeId);
  const source = staged?.put?.toml ?? editItems(bundle)[routeId];
  if (!source) return edits;
  const doc = toml.parse(source);
  const table = doc.extractions;
  const route = isRecord(table) && table.documents;
  const types = isRecord(route) && route.types;
  const entry = isRecord(types) && Object.hasOwn(types, type) && types[type];
  if (!isRecord(entry) || typeof entry.create !== "boolean") return edits;
  entry.create = create;
  return stageEdit(bundle, edits, {
    put: { itemId: routeId, toml: toml.stringify(doc) },
  });
}
