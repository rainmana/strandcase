// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { FoundryDocument, OntologyVersion } from "@/shared/wfe";
import { WorkspaceContext } from "@/web/ui";
import { PortableDraftContext } from "@/web/portable-draft";
import {
  documentQueries,
  documentSetQueries,
} from "@/web/areas/documents/documents-api";
import { VersionPage } from "@/web/areas/ontology/version";
import { GenerationPage } from "@/web/areas/ontology/generations";
import { ontologyQueries } from "@/web/areas/ontology/queries";
import { InOntology } from "@/web/areas/ontology/scope";
import { readAgentBundle } from "@/web/areas/ontology/model";
import { togglePortableCreation } from "@/web/areas/ontology/portable-revision";
import { canCreateRevision } from "@/web/areas/ontology/edit-model";
import * as toml from "smol-toml";

const quote = "Alder Lab sponsors <Birch>.";
const text = "Résumé: " + quote;
const start = Buffer.byteLength(text.slice(0, text.indexOf(quote)));
const sha256 = createHash("sha256").update(text).digest("hex");
const source = {
  doc_id: "note",
  quote,
  sha256,
  start_byte: start,
  end_byte: start + Buffer.byteLength(quote),
};
const link =
  '[links.sponsors]\nfrom = "Lab"\nto = "Observatory"\ndescription = "A documented sponsorship."';
const types =
  '[types.Lab]\ndescription = "A lab."\n[types.Observatory]\ndescription = "An observatory."';
const route =
  '[extractions.documents]\ndocuments = ["set"]\nlinks = ["sponsors"]\n[extractions.documents.types.Lab]\ncreate = true\n[extractions.documents.types.Observatory]\ncreate = true';
const mappingsHeader = 'version = "draft"\nontology = "draft"\n\n';
const version: OntologyVersion = {
  id: "v1",
  version: 1,
  source: "ONTOLOGY_SOURCE_GENERATED",
  generationId: "g1",
  documentSetIds: ["set"],
  format: "ONTOLOGY_FORMAT_AGENT_BUNDLE",
  definition: {
    format: "agent_bundle",
    status: "done",
    ontology_toml: 'version = "draft"\n' + types + "\n" + link,
    mappings_toml: mappingsHeader + route,
    draft: {
      mappings_toml: mappingsHeader + route,
      ontology_toml: 'version = "draft"\n' + types + "\n" + link,
      draft: {
        items: {
          "extraction.documents": { status: "proposed", toml: route },
          "link.sponsors": {
            status: "proposed",
            toml: link,
            rationale: "Document note: " + quote,
          },
        },
      },
      strandcase_document_draft: {
        version: 1,
        set_id: "set",
        passages: { "link.sponsors": source },
      },
    },
  },
};
const upload: FoundryDocument = {
  id: "note",
  name: "Field note",
  setId: "set",
  sha256,
};
// Saved by the portable worker after a successful route-only revision.
function revision(parent: OntologyVersion): OntologyVersion {
  return {
    ...parent,
    id: parent.id + "_child",
    generationId: parent.generationId + "_revision",
    source: "ONTOLOGY_SOURCE_MANUAL",
    definition: {
      ...parent.definition,
      strandcase_portable_revision: true,
      parent_version_id: parent.id,
    },
  };
}

function page({
  qc = new QueryClient(),
  model = "local",
  v = version,
  files = [upload],
  tab = "sources",
  generation = false,
  content,
  grantee = false,
  role = "owner",
}: {
  qc?: QueryClient;
  model?: string;
  v?: OntologyVersion;
  files?: FoundryDocument[];
  tab?: string;
  generation?: boolean;
  content?: string;
  grantee?: boolean;
  role?: "owner" | "admin" | "member";
} = {}) {
  qc.setQueryData(ontologyQueries.version("ws", "o", v.id).queryKey, {
    version: v,
  });
  qc.setQueryData(ontologyQueries.generation("ws", "o", "g1").queryKey, {
    generation: {
      id: "g1",
      status: "ONTOLOGY_GENERATION_STATUS_SUCCEEDED",
      resultVersionId: "v1",
    },
  });
  qc.setQueryData(documentSetQueries.list("ws").queryKey, [
    { id: "set", name: "Notes" },
  ]);
  if (content !== undefined)
    qc.setQueryData(documentQueries.content("ws", "note").queryKey, {
      text: content,
    });
  qc.setQueryData(documentQueries.byIds("ws", ["note"]).queryKey, files);
  const child = generation
    ? h(GenerationPage, { generationId: "g1" })
    : h(VersionPage, { versionId: v.id });
  return renderToStaticMarkup(
    h(
      QueryClientProvider,
      { client: qc },
      h(
        WorkspaceContext.Provider,
        {
          value: {
            id: "ws",
            slug: "local",
            name: "Local",
            role,
            user: { id: "owner", name: "Owner", email: "owner@example.test" },
            onboarding: false,
            grantee,
            granted: [],
            partial: [],
            workflows: true,
            notify: () => {},
          },
        },
        h(
          PortableDraftContext.Provider,
          { value: model || undefined },
          h(
            MemoryRouter,
            { initialEntries: ["/?tab=" + tab] },
            h(InOntology, {
              ontology: { id: "o", name: "Case" },
              children: child,
            }),
          ),
        ),
      ),
    ),
  );
}
describe("reopening a portable document draft", () => {
  it("compares each saved revision with its own parent and links to its cited sources", () => {
    const parentKey = ontologyQueries.version("ws", "o", version.id).queryKey;
    const child = revision(version);
    const changedRoute = route.replace("create = true", "create = false");
    const draft = version.definition!.draft as {
      draft: { items: Record<string, unknown> };
    };
    child.version = 4; // Other children can be saved from this parent.
    child.definition = {
      ...child.definition,
      mappings_toml: mappingsHeader + changedRoute,
      draft: {
        ...draft,
        mappings_toml: mappingsHeader + changedRoute,
        draft: {
          ...draft.draft,
          items: {
            ...draft.draft.items,
            "extraction.documents": {
              status: "user_edited",
              basis: "process",
              toml: changedRoute,
            },
          },
        },
      },
    };
    for (const model of ["local", ""]) {
      const qc = new QueryClient();
      const open = (tab: string) => page({ qc, v: child, tab, model });
      expect(open("sources")).toContain('id="tab-tab-changes"');
      expect(qc.getQueryState(parentKey)).toBeUndefined();
      expect(open("changes")).toContain("Loading the parent version");
      qc.setQueryData(parentKey, { version });
      const html = open("changes");
      expect(html).toContain('aria-label="Entity creation changes"');
      expect(html).toContain(
        'scope="row">Lab</th><td>Can create new entities</td><td>Match existing entities only</td>',
      );
      expect(html).not.toContain('scope="row">Observatory');
      expect(html).toContain('href="/ontology/o/versions/v1"');
      expect(html).toContain(
        'href="/ontology/o/versions/v1_child?tab=sources"',
      );
    }
  });
  it("keeps an inaccessible or incompatible parent out of the comparison", () => {
    const qc = new QueryClient();
    const v = revision(version);
    const tab = "changes";
    const queryKey = ontologyQueries.version("ws", "o", version.id).queryKey;
    expect(page({ v: version, tab })).not.toContain('id="tab-tab-changes"');
    for (const html of [
      page({ qc, v, tab, grantee: true }),
      page({ qc, v: { ...v, evidenceWithheld: true }, tab }),
      page({ qc, v: { ...v, ontologyId: "other" }, tab }),
    ])
      expect(html).not.toContain('id="tab-tab-changes"');
    expect(qc.getQueryState(queryKey)).toBeUndefined();
    const open = () => page({ qc, v, tab });
    for (const parent of [
      null,
      { ...version, evidenceWithheld: true },
      { ...version, workspaceId: "other" },
    ]) {
      qc.setQueryData(queryKey, { version: parent });
      const html = open();
      expect(html).toContain("unavailable for comparison");
      expect(html).not.toContain('href="/ontology/o/versions/v1"');
    }
    // A denied refetch can leave data from an earlier successful read in the cache.
    qc.setQueryData(queryKey, { version });
    qc.getQueryCache()
      .find({ queryKey })!
      .setState({ status: "error", error: new Error("access denied") });
    expect(open()).toContain("unavailable for comparison");
    expect(open()).not.toContain("access denied");
  });
  it("renders the stored schema, selected route and linked evidence as text", () => {
    const bundle = readAgentBundle(version.definition);
    expect(
      bundle.ontology.ok && bundle.ontology.value.types.map((t) => t.name),
    ).toEqual(["Lab", "Observatory"]);
    expect(bundle.ontology.ok && bundle.ontology.value.links[0]).toMatchObject({
      name: "sponsors",
      from: "Lab",
      to: "Observatory",
    });
    expect(bundle.routes.ok && bundle.routes.value[0]).toMatchObject({
      documents: { kind: "sets", ids: ["set"] },
      links: ["sponsors"],
    });
    for (const model of ["local", ""]) {
      const html = page({ model });
      expect(html).toContain(
        "<blockquote>Alder Lab sponsors &lt;Birch&gt;.</blockquote>",
      );
      expect(html).toContain('href="/data/documents/note"');
      expect(html).toContain("Field note");
      expect(html).toContain(sha256);
      expect(html).toContain("link.sponsors");
    }
  });
  it("links only a current workspace upload from the cited set", () => {
    for (const files of [
      [],
      [{ ...upload, setId: "other" }],
      [{ ...upload, source: { externalId: "crm-row" } }],
    ]) {
      const html = page({ files });
      expect(html).toContain("<blockquote>");
      expect(html).not.toContain('href="/data/documents/note"');
    }
    expect(
      page({ v: { ...version, source: "ONTOLOGY_SOURCE_MANUAL" } }),
    ).not.toContain("<blockquote>");
    expect(
      page({ v: { ...version, documentSetIds: ["other"] } }),
    ).not.toContain("<blockquote>");
  });
  it("links the verified UTF-8 range to its first physical PDF page", () => {
    const pdf: FoundryDocument = {
      ...upload,
      mediaType: "application/pdf",
      status: "uploaded",
      read: {
        kind: "FOUNDRY_READ_KIND_PDF",
        state: "FOUNDRY_FILE_READ_STATE_READY",
        pages: 4,
      },
    };
    const prefix = "Résumé: " + quote + "\n\f\f";
    const cited = quote + "\n\fMore";
    const content = prefix + cited + " information.";
    const at = Buffer.byteLength(prefix);
    const citation = {
      ...source,
      quote: cited,
      start_byte: at,
      end_byte: at + Buffer.byteLength(cited),
      sha256: createHash("sha256").update(content).digest("hex"),
    };
    const withPassage = (passage: typeof citation) => {
      const definition = structuredClone(version.definition!);
      const draft = definition.draft as Record<string, unknown>;
      draft.strandcase_document_draft = {
        version: 1,
        set_id: "set",
        passages: { "link.sponsors": passage },
      };
      return { ...version, definition };
    };
    const v = withPassage(citation);
    const files = [pdf];
    for (const saved of [v, revision(v), revision(revision(v))]) {
      for (const model of ["local", ""]) {
        expect(page({ v: saved, content, files, model })).toContain(
          'href="/data/documents/note?view=pages&amp;page=3"',
        );
      }
      expect(page({ v: saved, content, files, grantee: true })).not.toContain(
        "Cited source passages",
      );
      expect(page({ v: saved, content: "changed", files })).not.toContain(
        "?view=pages",
      );
    }
    expect(page({ v, content, files })).toContain("Field note · Page 3");
    const duplicate = withPassage({
      ...citation,
      quote,
      end_byte: at + Buffer.byteLength(quote),
    });
    expect(page({ v: duplicate, content, files })).toContain(
      "Field note · Page 3",
    );
    const oversized = content + "é".repeat(13 * 1024);
    for (const html of [
      page({ v, files }),
      page({ v, files, content: content + "altered" }),
      page({
        v: withPassage({
          ...citation,
          sha256: createHash("sha256").update(oversized).digest("hex"),
        }),
        files,
        content: oversized,
      }),
      page({
        v: withPassage({
          ...citation,
          start_byte: at + 1,
          end_byte: citation.end_byte + 1,
        }),
        files,
        content,
      }),
      page({
        v: withPassage({
          ...citation,
          start_byte: 123,
          end_byte: 123 + Buffer.byteLength(cited),
        }),
        files,
        content,
      }),
      page({ v, content, files: [{ ...pdf, mediaType: "text/plain" }] }),
      page({ v, content, files: [{ ...pdf, read: undefined }] }),
    ]) {
      expect(html).toContain('href="/data/documents/note"');
      expect(html).not.toContain("view=pages");
    }
    for (const html of [
      page({ v: { ...v, evidenceWithheld: true }, content, files }),
      page({ v, content, files, grantee: true }),
      page({
        v,
        content,
        files: [{ ...pdf, source: { externalId: "remote" } }],
      }),
    ])
      expect(html).not.toContain('href="/data/documents/note');
  });
  it("does not turn arbitrary rationale or malformed citation metadata into links", () => {
    for (const marker of [
      undefined,
      {
        version: 1,
        set_id: "set",
        passages: { "link.sponsors": { ...source, end_byte: start + 1 } },
      },
      {
        version: 1,
        set_id: "set",
        passages: { "link.sponsors": { ...source, doc_id: "../../settings" } },
      },
      { version: 1, set_id: "set", passages: { "link.unknown": source } },
    ]) {
      const definition = structuredClone(version.definition!);
      const view = definition.draft as Record<string, unknown>;
      view.strandcase_document_draft = marker;
      expect(page({ v: { ...version, definition } })).not.toContain(
        "Cited source passages",
      );
    }
  });
  it("stages only changed creation flags and requires a preview of the current edit", () => {
    const bundle = readAgentBundle(version.definition);
    const first = togglePortableCreation(bundle, [], "Lab", false);
    const expected = {
      extractions: {
        documents: {
          documents: ["set"],
          links: ["sponsors"],
          types: { Lab: { create: false }, Observatory: { create: true } },
        },
      },
    };
    expect(first).toHaveLength(1);
    expect(first[0].put?.itemId).toBe("extraction.documents");
    expect(toml.parse(first[0].put!.toml)).toEqual(expected);
    expect(togglePortableCreation(bundle, first, "unknown", true)).toEqual(
      first,
    );
    expect(togglePortableCreation(bundle, first, "Lab", true)).toEqual([]);
    const second = togglePortableCreation(bundle, first, "Observatory", false);
    expected.extractions.documents.types.Observatory.create = false;
    expect(toml.parse(second[0].put!.toml)).toEqual(expected);

    const snapshot = JSON.stringify(first);
    const clean = {
      id: "rev1",
      status: "ONTOLOGY_GENERATION_STATUS_SUCCEEDED" as const,
      revision: {
        dryRun: true,
        resultJson:
          '{"status":"revised","findings":[],"cards":[],"rules":{"count":0,"evaluated":0}}',
      },
    };
    expect(canCreateRevision(clean, snapshot, first)).toBe(true);
    expect(canCreateRevision(clean, snapshot, second)).toBe(false);
    expect(
      canCreateRevision(
        {
          ...clean,
          revision: {
            dryRun: true,
            resultJson: '{"status":"refused","findings":[],"cards":[]}',
          },
        },
        snapshot,
        first,
      ),
    ).toBe(false);
  });
  it("exposes the creation toggles for saved portable drafts and their children", () => {
    const child = revision(version);
    for (const v of [version, child, revision(child)]) {
      const html = page({ v, tab: "edit" });
      expect(html).toContain('id="tab-panel-edit"');
      expect(html).toContain("Create new Lab entities");
      expect(html).toContain("Create new Observatory entities");
      expect(html).toMatch(/<button[^>]*disabled[^>]*>Preview edits</);
      expect(html).toMatch(/<button[^>]*disabled[^>]*>Create version</);
      expect(html).not.toContain("Item to edit");
      expect(html).not.toContain("Make current");
    }
    for (const v of [
      { ...version, definition: { ...version.definition, draft: {} } },
      {
        ...child,
        definition: {
          ...child.definition,
          strandcase_portable_revision: false,
        },
      },
      {
        ...child,
        definition: { ...child.definition, parent_version_id: child.id },
      },
      { ...child, documentSetIds: ["another"] },
      { ...child, evidenceWithheld: true },
    ]) {
      expect(page({ v, tab: "edit" })).not.toContain('id="tab-tab-edit"');
      expect(page({ v })).not.toContain("Cited source passages");
    }
    expect(page({ grantee: true, tab: "edit" })).not.toContain(
      'id="tab-tab-edit"',
    );
    expect(page({ role: "member", tab: "edit" })).not.toContain(
      'id="tab-tab-edit"',
    );
    expect(page({ model: "", tab: "edit" })).toContain("Item to edit");
    expect(page({ model: "", tab: "edit" })).not.toContain(
      "Create new Lab entities",
    );
    const finished = page({ generation: true });
    expect(finished).toContain("Review version");
    expect(finished).toContain("Sources tab");
    expect(finished).not.toContain("then make it current");
  });
});
