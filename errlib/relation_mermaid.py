"""🕸️ Relation diagrams as Mermaid: typed graphs (nodes/edges, OTL rels) and parsed RDF graphs → a fenced flowchart.

Moved from ONTO ``ontolib/knowledgegraph.py`` (2026-12-25): relation diagrams are DRAgoWing's (myon, 2026-12-23).
Standard library only and no imports, so consumers lock this one file. The graph itself (checking, slicing) stays with ONTO.
"""

__all__ = ["rdf_graph_mermaid", "graph_mermaid", "mermaid_renderer_js"]


def rdf_graph_mermaid(graph, *, focus=None):
    """Draw an already parsed RDF graph with its namespace labels."""
    triples = [tuple(term.n3(graph.namespace_manager) for term in triple) for triple in graph]
    return _diagram({}, triples, focus)


def graph_mermaid(data, *, focus=None):
    """Draw the topology of an OTL graph, optionally just one node and its neighbours."""
    labels = {n["id"]: n.get("name", n["id"]) for n in data["nodes"]}
    if "edges" in data:
        triples = []
        for edge in data["edges"]:
            kind = edge["kind"] if "kind" in edge else edge["relation"]
            if edge.get("basis"):
                kind += " (" + edge["basis"] + ")"
            triples.append((edge["source"], kind, edge["target"]))
    else:
        # OTL graph JSON stores each RDF predicate on the directed statement.
        triples = [(r["start"]["id"], r["properties"]["predicate"], r["end"]["id"])
                   for r in data["rels"]]
    return _diagram(labels, triples, focus)


def _diagram(labels, triples, focus):
    terms = set(labels)
    for source, _, target in triples:
        terms.update((source, target))
    if focus is not None:
        if focus not in terms:
            raise ValueError(f"Unknown focus node: {focus}")
        triples = [t for t in triples if focus in (t[0], t[2])]
        terms = {focus} | {term for source, _, target in triples for term in (source, target)}
    terms = sorted(terms)
    ids = {term: f"n{i}" for i, term in enumerate(terms)}

    def label(value):
        # Mermaid decimal entities keep RDF strings inside their quoted labels.
        return "".join(c if c.isalnum() or c in " ._:-" else f"#{ord(c)};" for c in value)

    lines = ["```mermaid", "flowchart TD"]
    for term in terms:
        lines.append(f'  {ids[term]}["{label(labels.get(term, term))}"]')
    for subject, predicate, obj in sorted(triples):
        lines.append(f'  {ids[subject]} -->|"{label(predicate)}"| {ids[obj]}')
    return "\n".join([*lines, "```", ""])


def mermaid_renderer_js():
    """ES module exporting renderDiagram(id, source); loads the pinned CDN on first render."""
    return """let renderer;
export async function renderDiagram(id, source) {
  renderer ??= import('https://cdn.jsdelivr.net/npm/mermaid@11.12.1/dist/mermaid.esm.min.mjs')
    .then(({default: mermaid}) => {
      mermaid.initialize({startOnLoad: false, securityLevel: 'strict'});
      return mermaid;
    });
  const mermaid = await renderer;
  return (await mermaid.render(id, source)).svg;
}
"""
