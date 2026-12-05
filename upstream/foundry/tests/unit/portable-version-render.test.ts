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
    mappings_toml: 'version = "draft"\nontology = "draft"\n' + route,
    draft: {
      draft: {
        items: {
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
function page({
  model = "local",
  v = version,
  files = [upload],
  tab = "sources",
  generation = false,
  content,
  grantee = false,
}: {
  model?: string;
  v?: OntologyVersion;
  files?: FoundryDocument[];
  tab?: string;
  generation?: boolean;
  content?: string;
  grantee?: boolean;
} = {}) {
  const qc = new QueryClient();
  qc.setQueryData(ontologyQueries.version("ws", "o", "v1").queryKey, {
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
    : h(VersionPage, { versionId: "v1" });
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
            role: "owner",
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
    expect(page({ v, content, files })).toContain(
      'href="/data/documents/note?view=pages&amp;page=3"',
    );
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
  it("keeps generation and version review read-only in portable mode", () => {
    const html = page({ tab: "edit" });
    expect(html).not.toContain("Make current");
    expect(html).not.toContain('id="tab-tab-edit"');
    expect(html).not.toContain('id="tab-panel-edit"');
    expect(page({ model: "" })).toContain('id="tab-tab-edit"');
    const finished = page({ generation: true });
    expect(finished).toContain("Review version");
    expect(finished).toContain("Sources tab");
    expect(finished).not.toContain("then make it current");
  });
});
