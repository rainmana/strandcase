// SPDX-License-Identifier: Apache-2.0
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import type { OntologyVersion } from "../../../shared/wfe";
import { paths } from "../../paths";
import { useWorkspace } from "../../ui";
import { portableCreationChanges } from "./portable-revision";
import { ontologyQueries } from "./queries";
import { useOntology } from "./scope";

function creationSetting(create: boolean) {
  return create ? "Can create new entities" : "Match existing entities only";
}

export function PortableRevisionChanges({
  child,
  parentId,
}: {
  child: OntologyVersion;
  parentId: string;
}) {
  const { id: workspaceId } = useWorkspace();
  const { id: ontologyId } = useOntology();
  const query = useQuery(
    ontologyQueries.version(workspaceId, ontologyId, parentId),
  );
  if (query.isPending) return <p role="status">Loading the parent version…</p>;
  const parent = query.data?.version;
  const changes =
    !query.isError &&
    parent &&
    (!parent.workspaceId || parent.workspaceId === workspaceId) &&
    (!parent.ontologyId || parent.ontologyId === ontologyId)
      ? portableCreationChanges(child, parent)
      : undefined;
  if (!parent || !changes)
    return (
      <p role="status">The parent version is unavailable for comparison.</p>
    );

  return (
    <section className="on-stack" aria-label="Changes from parent">
      <h2>Entity creation changes</h2>
      <p>
        Compared with{" "}
        <Link to={paths.version(ontologyId, parent.id)}>
          parent version{parent.version ? ` ${parent.version}` : ""}
        </Link>
        .
      </p>
      {changes.length ? (
        <table className="on-props" aria-label="Entity creation changes">
          <thead>
            <tr>
              <th scope="col">Entity type</th>
              <th scope="col">Parent version</th>
              <th scope="col">This version</th>
            </tr>
          </thead>
          <tbody>
            {changes.map(({ name, before, after }) => (
              <tr key={name}>
                <th scope="row">{name}</th>
                <td>{creationSetting(before)}</td>
                <td>{creationSetting(after)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p>Both versions have the same entity creation settings.</p>
      )}
      <p>
        <Link to={paths.version(ontologyId, child.id, "sources")}>
          View cited sources
        </Link>
      </p>
    </section>
  );
}
