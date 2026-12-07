// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import type { OntologyVersion } from "@/shared/wfe";
import {
  portableCreationChanges,
  portableRevisionParentId,
} from "@/web/areas/ontology/portable-revision";

const schema = 'version = "draft"\n[types.Lab]\n[types.Site]\n[types.LAB]\n';
function documentRoute(entries: [string, boolean][], set = "notes") {
  return [
    "[extractions.documents]",
    `documents = ["${set}"]`,
    "links = []",
    ...entries.map(
      ([name, create]) =>
        `[extractions.documents.types.${name}]\ncreate = ${create}`,
    ),
  ].join("\n");
}
const original = documentRoute([
  ["Site", true],
  ["Lab", true],
  ["LAB", true],
]);
const edited = documentRoute([
  ["Lab", false],
  ["Site", true],
  ["LAB", false],
]);
function version(
  id: string,
  route: string,
  parent?: string,
  review = route,
  set = "notes",
): OntologyVersion {
  const mappings = 'version = "draft"\nontology = "draft"\n\n' + route;
  return {
    id,
    workspaceId: "workspace",
    ontologyId: "ontology",
    generationId: `generation-${id}`,
    source: parent ? "ONTOLOGY_SOURCE_MANUAL" : "ONTOLOGY_SOURCE_GENERATED",
    documentSetIds: [set],
    definition: {
      format: "agent_bundle",
      status: "done",
      ...(parent && {
        strandcase_portable_revision: true,
        parent_version_id: parent,
      }),
      ontology_toml: schema,
      mappings_toml: mappings,
      draft: {
        ontology_toml: schema,
        mappings_toml: mappings,
        strandcase_document_draft: { version: 1, set_id: set, passages: {} },
        draft: { items: { "extraction.documents": { toml: review } } },
      },
    },
  };
}
const root = version("root", original);
const left = version("left", edited, "root");
const right = version(
  "right",
  documentRoute([
    ["LAB", true],
    ["Lab", true],
    ["Site", false],
  ]),
  "root",
);
const reversal = version("reversal", original, "left");

describe("saved portable creation changes", () => {
  it("reports only changed types in deterministic name order regardless of the stored TOML order", () => {
    expect(portableCreationChanges(left, root)).toEqual([
      { name: "LAB", before: true, after: false },
      { name: "Lab", before: true, after: false },
    ]);
    const reorderedReview = documentRoute([
      ["LAB", false],
      ["Site", true],
      ["Lab", false],
    ]);
    expect(
      portableCreationChanges(
        version("other", edited, "root", reorderedReview),
        root,
      ),
    ).toEqual(portableCreationChanges(left, root));
    expect(
      portableCreationChanges(version("same", original, "root"), root),
    ).toEqual([]);
  });

  it("compares siblings and reversals only with their recorded immediate parent", () => {
    expect(portableRevisionParentId(root)).toBeUndefined();
    expect(portableRevisionParentId(left)).toBe("root");
    expect(portableRevisionParentId(reversal)).toBe("left");
    expect(portableCreationChanges(right, root)).toEqual([
      { name: "Site", before: true, after: false },
    ]);
    expect(portableCreationChanges(reversal, left)).toEqual([
      { name: "LAB", before: false, after: true },
      { name: "Lab", before: false, after: true },
    ]);
    expect(portableCreationChanges(left, right)).toBeUndefined();
    expect(portableCreationChanges(reversal, root)).toBeUndefined();
    expect(portableCreationChanges(root, left)).toBeUndefined();
    expect(
      portableCreationChanges(reversal, version("left", edited, "reversal")),
    ).toBeUndefined();
  });

  it("requires the saved lineage marker, valid identities and accessible source on both versions", () => {
    for (const child of [
      { ...left, evidenceWithheld: true },
      { ...left, generationId: "" },
      { ...left, documentSetIds: ["other"] },
      {
        ...left,
        definition: { ...left.definition, strandcase_portable_revision: false },
      },
      {
        ...left,
        definition: { ...left.definition, parent_version_id: "../root" },
      },
      {
        ...left,
        definition: { ...left.definition, parent_version_id: "left" },
      },
      { ...left, definition: { ...left.definition, status: "needs_input" } },
      { ...left, id: "" },
    ]) {
      expect(portableRevisionParentId(child)).toBeUndefined();
      expect(portableCreationChanges(child, root)).toBeUndefined();
    }
    for (const parent of [
      { ...root, evidenceWithheld: true },
      { ...root, ontologyId: "other" },
      { ...root, workspaceId: "other" },
      { ...root, documentSetIds: ["other"] },
      { ...root, definition: { ...root.definition, draft: {} } },
      version(
        "root",
        documentRoute([["Site", true]], "other"),
        undefined,
        undefined,
        "other",
      ),
    ])
      expect(portableCreationChanges(left, parent)).toBeUndefined();
  });

  it("declines malformed, inconsistent or incompatible saved routes without inferring defaults", () => {
    for (const route of [
      "[[broken",
      edited.replace("create = false", ""),
      edited.replace("create = false", 'create = "false"'),
      edited.replace("create = false", "create = 0"),
      edited.replace('["notes"]', '["notes", "notes"]'),
      edited.replace("links = []", 'links = ["sponsors"]'),
      edited.replace("types.Site", "types.Station"),
      edited.replace("[extractions.documents.types.Site]\ncreate = true\n", ""),
      edited + '\n[extractions.extra]\ndocuments = ["notes"]',
    ]) {
      expect(
        portableCreationChanges(version("left", route, "root"), root),
      ).toBeUndefined();
    }
    expect(
      portableCreationChanges(version("left", edited, "root", original), root),
    ).toBeUndefined();
    expect(
      portableCreationChanges(version("left", edited, "root", "[broken"), root),
    ).toBeUndefined();
    expect(
      portableCreationChanges(
        left,
        version("root", edited, undefined, original),
      ),
    ).toBeUndefined();
    expect(
      portableCreationChanges(left, {
        ...root,
        definition: { ...root.definition, ontology_toml: "other" },
      }),
    ).toBeUndefined();
    expect(
      portableCreationChanges(left, {
        ...root,
        definition: { ...root.definition, mappings_toml: undefined },
      }),
    ).toBeUndefined();
  });

  it("cannot compare a type absent from both saved schemas even when both routes agree on its name", () => {
    expect(
      portableCreationChanges(
        version("left", edited.replace("types.Site", "types.Station"), "root"),
        version("root", original.replace("types.Site", "types.Station")),
      ),
    ).toBeUndefined();
  });
});
