// SPDX-License-Identifier: Apache-2.0
import * as toml from "smol-toml";
import { isRecord } from "../../../shared/json";
import type { OntologyEdit, OntologyVersion } from "../../../shared/wfe";
import { editItems, stageEdit } from "./edit-model";
import { versionFormat } from "./format";
import type { AgentBundle } from "./model";

const routeId = "extraction.documents";
const savedId = /^[A-Za-z0-9_-]{1,128}$/;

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
    savedId.test(parent) &&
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
  return {
    setId: marker.set_id,
    passages: marker.passages,
    parentId: child ? parent : undefined,
  };
}

/** The stored parent of a completed portable revision an authorized caller can read. */
export function portableRevisionParentId(version: OntologyVersion) {
  if (
    version.source === "ONTOLOGY_SOURCE_MANUAL" &&
    typeof version.id === "string" &&
    savedId.test(version.id) &&
    versionFormat(version) === "agent_bundle" &&
    version.definition?.status === "done"
  )
    return portableDraftMarker(version)?.parentId;
}

// Read explicit settings. The general route viewer treats a missing or invalid
// create flag as false, which would turn damaged data into a spurious change.
function creationSettings(extractions: unknown, setId: string) {
  if (!isRecord(extractions) || Object.keys(extractions).length !== 1) return;
  const route = extractions.documents;
  if (
    !isRecord(route) ||
    Object.keys(route).length !== 3 ||
    !Array.isArray(route.documents) ||
    route.documents.length !== 1 ||
    route.documents[0] !== setId ||
    !Array.isArray(route.links) ||
    !route.links.every(
      (name) => typeof name === "string" && /^[a-z][a-z0-9_]{0,63}$/.test(name),
    ) ||
    new Set(route.links).size !== route.links.length ||
    !isRecord(route.types)
  )
    return;
  const types: [string, boolean][] = [];
  for (const name of Object.keys(route.types).sort()) {
    const settings = route.types[name];
    if (
      !/^[A-Z][A-Za-z0-9_]{0,63}$/.test(name) ||
      !isRecord(settings) ||
      Object.keys(settings).length !== 1 ||
      typeof settings.create !== "boolean"
    )
      return;
    types.push([name, settings.create]);
  }
  if (types.length) return { links: route.links, types };
}

function savedCreationSettings(version: OntologyVersion, setId: string) {
  const def = version.definition;
  const view = def?.draft;
  const draft = isRecord(view) && view.draft;
  const item = isRecord(draft) && isRecord(draft.items) && draft.items[routeId];
  if (
    versionFormat(version) !== "agent_bundle" ||
    def?.status !== "done" ||
    typeof def.mappings_toml !== "string" ||
    typeof def.ontology_toml !== "string" ||
    !isRecord(view) ||
    (view.ontology_toml !== undefined &&
      view.ontology_toml !== def.ontology_toml) ||
    (view.mappings_toml !== undefined &&
      view.mappings_toml !== def.mappings_toml) ||
    !isRecord(item) ||
    typeof item.toml !== "string"
  )
    return;
  try {
    const mappings = toml.parse(def.mappings_toml);
    const review = toml.parse(item.toml);
    const schema = toml.parse(def.ontology_toml);
    const types = schema.types;
    const links = schema.links ?? {};
    if (
      schema.version !== "draft" ||
      !isRecord(types) ||
      !isRecord(links) ||
      mappings.version !== "draft" ||
      mappings.ontology !== "draft" ||
      Object.keys(mappings).length !== 3 ||
      Object.keys(review).length !== 1
    )
      return;
    const actual = creationSettings(mappings.extractions, setId);
    const reviewed = creationSettings(review.extractions, setId);
    // Both contain only ordered arrays of strings and booleans.
    if (
      actual &&
      reviewed &&
      Object.keys(types).length === actual.types.length &&
      actual.types.every(([name]) => Object.hasOwn(types, name)) &&
      Object.keys(links).length === actual.links.length &&
      actual.links.every((name) => Object.hasOwn(links, name)) &&
      JSON.stringify(actual) === JSON.stringify(reviewed)
    )
      return actual;
  } catch {
    // A malformed historical definition can still open in the version viewer.
    return undefined;
  }
}

/** Entity creation changes in a saved child compared with its recorded parent. */
export function portableCreationChanges(
  child: OntologyVersion,
  parent: OntologyVersion,
) {
  const parentId = portableRevisionParentId(child);
  const marker = portableDraftMarker(parent);
  if (
    !parentId ||
    parentId !== parent.id ||
    !marker ||
    marker.parentId === child.id ||
    marker.setId !== child.documentSetIds?.[0] ||
    (child.workspaceId &&
      parent.workspaceId &&
      child.workspaceId !== parent.workspaceId) ||
    (child.ontologyId &&
      parent.ontologyId &&
      child.ontologyId !== parent.ontologyId) ||
    typeof parent.definition?.ontology_toml !== "string" ||
    child.definition?.ontology_toml !== parent.definition.ontology_toml
  )
    return;
  const before = savedCreationSettings(parent, marker.setId);
  const after = savedCreationSettings(child, marker.setId);
  if (
    !before ||
    !after ||
    JSON.stringify(before.links) !== JSON.stringify(after.links) ||
    before.types.length !== after.types.length
  )
    return;
  const changes: { name: string; before: boolean; after: boolean }[] = [];
  for (const [index, [name, create]] of after.types.entries()) {
    const [oldName, oldCreate] = before.types[index];
    if (name !== oldName) return;
    if (create !== oldCreate)
      changes.push({ name, before: oldCreate, after: create });
  }
  return changes;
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
