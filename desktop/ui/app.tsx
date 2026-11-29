import { useRef, useState, type ChangeEvent } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import {
  readFoundry,
  foundryGraph,
  readAgentBundle,
  agentGraph,
  type Graph,
} from "../../upstream/foundry/src/web/areas/ontology/model";
import {
  OntologySchema,
  type SchemaEntity,
  type SchemaLink,
} from "../../upstream/foundry/src/web/areas/ontology/suggested-ontology";
import { isRecord } from "../../upstream/foundry/src/shared/json";
import sample from "../../upstream/foundry/mock/fixtures/foundry-definition.json";
import "../../upstream/foundry/src/web/workspace.css";
import "../../upstream/foundry/src/web/kit/kit.css";
import "./app.css";

function schema(value: unknown) {
  if (!isRecord(value))
    throw new Error("Expected a Foundry ontology JSON object.");
  const definition = isRecord(value.definition) ? value.definition : value;
  let graph: Graph;
  if (
    definition.format === "agent_bundle" ||
    typeof definition.ontology_toml === "string"
  ) {
    const bundle = readAgentBundle(definition);
    if (!bundle.ontology.ok) throw new Error(bundle.ontology.error);
    if (!bundle.mappings.ok) throw new Error(bundle.mappings.error);
    graph = agentGraph(bundle);
  } else if (Array.isArray(definition.entities)) {
    graph = foundryGraph(readFoundry(definition));
  } else {
    throw new Error(
      "Choose a Foundry Definition v1 or an agent-bundle export.",
    );
  }
  const entities: SchemaEntity[] = graph.nodes.map((node) => ({
    id: node.name,
    name: node.name,
    description: node.description,
    kind: "record",
    key: node.key.join(", "),
    rows: 0,
    properties: node.props.map((property) => property.name),
    members: node.sources.map((source) => {
      const table =
        source.kind === "table"
          ? source.table
          : source.object || source.sourceId;
      const origin =
        source.kind === "table" ? source.connectorId : source.sourceId;
      // Exports identify the connection, but do not give its provider type.
      const tableId = JSON.stringify([origin, table]);
      return {
        id: tableId,
        tableId,
        source: `Connection ${origin}`,
        table,
        label: table,
      };
    }),
  }));
  const links: SchemaLink[] = graph.edges.map((edge) => ({
    id: edge.name,
    name: edge.name,
    from: edge.from,
    to: edge.to,
    facts:
      edge.cardinality.replaceAll("_", " ") +
      (edge.required ? " · required" : ""),
    description: edge.description,
    code: edge.via,
  }));
  return { entities, links };
}

const example = { name: "Acme billing", ...schema(sample) };
function Workspace() {
  const [document, show] = useState(example);
  const [error, report] = useState("");
  const chooser = useRef<HTMLInputElement>(null);
  async function load(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      const loaded = schema(JSON.parse(await file.text()));
      show({ name: file.name, ...loaded });
      report("");
    } catch (e) {
      report(e instanceof Error ? e.message : "Failed to open the ontology.");
    }
  }
  return (
    <>
      <header>
        <strong>Strandcase</strong>
        <span>Foundry schema viewer</span>
        <button onClick={() => chooser.current?.click()}>Open ontology…</button>
        <input
          ref={chooser}
          type="file"
          accept=".json,application/json"
          onChange={load}
          hidden
        />
      </header>
      <article>
        <h1>{document.name}</h1>
        {error && <p role="alert">{error}</p>}
        <OntologySchema
          key={document.name}
          entities={document.entities}
          links={document.links}
        />
      </article>
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <MemoryRouter>
    <Workspace />
  </MemoryRouter>,
);
