"""Inspect and search directed graphs supplied by callers (Mermaid drawing: ontolib/relation_mermaid.py, DRAgoWing's)."""
import base64
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter

__all__ = ["text_grams", "vector_index", "search", "hybrid_search", "pack_vector", "unpack_vector", "numeric_index", "record_graph", "record_from_graph"]


# 🧮 Vectors for a graph's nodes, so a word finds its node: one lexical index (any host, no model) and, when a host has
# embeddings of its own (an embedding model run elsewhere), their nearest neighbours. Standard library only (Pyodide too).

def text_grams(text, *, sizes=(2, 3)):
    """🔡 What a text is made of, counted: its character n-grams (NFKC, case folded, each word padded with spaces) and, for an
    ASCII identifier, the word and its camelCase / snake_case parts (``ModuleNotFoundError`` → module · not · found · error)."""
    folded = unicodedata.normalize("NFKC", text)
    grams = Counter()
    for word in re.findall(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]+", folded):
        if word[0].isascii() and (word[0].isalnum() or word[0] == "_"):
            parts = [p for p in re.split(r"_+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", word) if p]
            for part in {word, *parts}:
                grams["w:" + part.casefold()] += 1
        padded = f" {word.casefold()} "
        for n in sizes:
            for i in range(len(padded) - n + 1):
                grams[padded[i:i + n]] += 1
    return grams


def vector_index(texts, *, keep=48, sizes=(2, 3), doc_tf_cap=None):
    """🧮 TF-IDF character grams, optionally saturating repeated *document* terms.

    A positive ``doc_tf_cap`` limits each document gram's count *before*
    TF-IDF weighting and top-``keep`` selection. It prevents frequently
    repeated fields from monopolizing a small index. Query TF is unchanged:
    this is a document-indexing profile, not a new similarity engine.

    The default None retains the exact kg-vectors/1 output and ranking.
    The optional cap is recorded in otherwise JSON-serializable metadata.
    """
    if doc_tf_cap is not None and (isinstance(doc_tf_cap, bool)
                                   or not isinstance(doc_tf_cap, int) or doc_tf_cap < 1):
        raise ValueError("doc_tf_cap must be a positive integer or None")
    grams = {key: text_grams(text, sizes=sizes) for key, text in texts.items()}
    seen = Counter(gram for counted in grams.values() for gram in counted)
    idf = {gram: math.log((1 + len(grams)) / (1 + count)) + 1 for gram, count in seen.items()}
    docs = {}
    for key, counted in grams.items():
        weights = sorted(((gram, (1 + math.log(min(n, doc_tf_cap) if doc_tf_cap is not None else n)) * idf[gram])
                          for gram, n in counted.items()), key=lambda gw: (-gw[1], gw[0]))[:keep]
        norm = math.sqrt(sum(w * w for _, w in weights)) or 1.0
        docs[key] = {gram: round(w / norm, 4) for gram, w in weights}
    used = {gram for vector in docs.values() for gram in vector}
    index = {"schema": "kg-vectors/1", "kind": "char-ngram-tfidf", "sizes": list(sizes),
             "idf": {gram: round(idf[gram], 4) for gram in sorted(used)}, "docs": docs}
    if doc_tf_cap is not None:
        index["doc_tf_cap"] = doc_tf_cap
    return index


def search(index, query, *, k=5):
    """🔎 The ``k`` texts of a ``vector_index`` nearest a query (cosine), best first: [(id, score)], ties by id; grams the
    index never kept do not count, and a query that shares none finds nothing."""
    idf = index["idf"]
    weights = {gram: (1 + math.log(n)) * idf[gram] for gram, n in text_grams(query, sizes=tuple(index["sizes"])).items() if gram in idf}
    norm = math.sqrt(sum(w * w for w in weights.values()))
    if not norm:
        return []
    scored = ((key, sum(weights[g] * w for g, w in vector.items() if g in weights) / norm) for key, vector in index["docs"].items())
    return sorted(((key, round(score, 4)) for key, score in scored if score > 0), key=lambda ks: (-ks[1], ks[0]))[:k]


def hybrid_search(index, query, *, keyword_ids=(), eligible_ids=None, k=5, vector_floor=0.0):
    """Combine caller-verified keyword matches and existing TF-IDF candidates.

    ``keyword_ids`` is the caller's ranked, exact/keyword result (for example
    from its own title matcher). Preserve that order, even when the compact
    vector index has dropped the matching term. ``eligible_ids``, if supplied,
    filters both channels (e.g. an explicit graph topic). Append the remaining
    vector candidates in ``search`` order, with an optional caller-calibrated
    cosine floor for *vector-only* matches.

    Rows contain the node id, whether it matched the caller's keywords, and
    the existing cosine score (None if absent). These are retrieval
    candidates, never evidence of an ontology relation. No second index or
    model is built, and the inputs are not changed.
    """
    if (not isinstance(index, dict) or index.get("schema") != "kg-vectors/1"
            or not isinstance(index.get("docs"), dict)):
        raise ValueError("unsupported text vector index schema")
    if not isinstance(query, str):
        raise ValueError("query must be a string")
    if isinstance(k, bool) or not isinstance(k, int) or k < 0:
        raise ValueError("k must be a nonnegative integer")
    if (isinstance(vector_floor, bool) or not isinstance(vector_floor, (int, float))
            or not 0 <= vector_floor <= 1):
        raise ValueError("vector_floor must be a number between zero and one")
    docs = index["docs"]

    def ids(values, name):
        if (not isinstance(values, (list, tuple))
                or any(not isinstance(value, str) or value not in docs for value in values)):
            raise ValueError(name + " must be an ordered sequence of known vector ids")
        return list(dict.fromkeys(values))

    keywords = ids(keyword_ids, "keyword_ids")
    eligible = set(docs if eligible_ids is None else ids(eligible_ids, "eligible_ids"))
    if not query.strip() or not k:
        return []
    keyword_set = set(keywords)
    vector_rows = search(index, query, k=len(docs))
    scores = dict(vector_rows)
    ordered = [key for key in keywords if key in eligible]
    ordered.extend(key for key, score in vector_rows
                   if key in eligible and key not in keyword_set and score >= vector_floor)
    return [{"id": key, "keyword_match": key in keyword_set,
             "vector_score": scores.get(key)} for key in ordered[:k]]


def pack_vector(vector):
    """📦 A dense vector (an embedding) as short text: L2-normalised, then signed bytes in base64 (``int8:`` + base64)."""
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return "int8:" + base64.b64encode(bytes((round(x / norm * 127) & 0xFF) for x in vector)).decode("ascii")


def unpack_vector(text):
    """📦 ``pack_vector``'s text back to floats (unit length up to rounding)."""
    if not text.startswith("int8:"):
        raise ValueError("a packed vector starts with int8:")
    return [(b - 256 if b > 127 else b) / 127 for b in base64.b64decode(text[5:])]


# 📐 Measured quantities use a numerical metric, not cosine embedding similarity.
def _numeric_values(vector, *, length=None):
    if not isinstance(vector, (list, tuple)) or not vector:
        raise ValueError("numeric vector must be a nonempty list or tuple")
    if length is not None and len(vector) != length:
        raise ValueError("numeric vector dimensions differ")
    try:
        if any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) for v in vector):
            raise ValueError("numeric vectors must contain finite numbers only")
        return [float(v) for v in vector]
    except OverflowError as exc:
        raise ValueError("numeric vectors must contain finite numbers only") from exc


def _validate_numeric_ids(vectors):
    if not isinstance(vectors, dict) or not vectors:
        raise ValueError("numeric index needs a nonempty id -> vector mapping")
    if any(not isinstance(key, str) or not key for key in vectors):
        raise ValueError("numeric vector ids must be nonempty strings")


def _validate_numeric_source(source_sha256):
    if source_sha256 is not None and (not isinstance(source_sha256, str) or
                                      re.fullmatch(r"[0-9a-f]{64}", source_sha256) is None):
        raise ValueError("source_sha256 must be a lowercase 64-character SHA256")


def _validate_numeric_dimensions(dimensions, *, length=None):
    if (not isinstance(dimensions, (tuple, list)) or not dimensions
            or (length is not None and len(dimensions) != length)
            or any(not isinstance(item, str) or not item for item in dimensions)
            or len(set(dimensions)) != len(dimensions)):
        raise ValueError("dimensions must uniquely name each numeric coordinate")


def numeric_index(vectors, *, dimensions=None, source_sha256=None):
    """JSON-serializable numeric index retaining magnitude, units and source identity.

    Missing/trace fields require an upstream explicit policy: no silent zeros.
    """
    _validate_numeric_ids(vectors)
    _validate_numeric_source(source_sha256)
    docs, length = {}, None
    for key, vector in sorted(vectors.items()):
        values = _numeric_values(vector, length=length)
        length = len(values)
        docs[key] = values
    if dimensions is None:
        dimensions = [str(i) for i in range(length)]
    _validate_numeric_dimensions(dimensions, length=length)
    return {"schema": "kg-numeric-vectors/1", "dimensions": list(dimensions),
            "source_sha256": source_sha256, "docs": docs}


# A graph is data: building, slicing, rotating its layout, masking and negative
# perturbations are graph operations, not database queries or network fetches.
def _graph_copy(graph):
    from copy import deepcopy

    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("edges"), list):
        raise ValueError("graph requires nodes and edges arrays")
    nodes = graph["nodes"]
    edges = graph["edges"]
    if any(not isinstance(n, dict) or not isinstance(n.get("id"), str) or not n["id"] for n in nodes):
        raise ValueError("each node needs a nonempty string id")
    ids = [n["id"] for n in nodes]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate node id")
    if any(not isinstance(e, dict) or
           any(not isinstance(e.get(field), str) or not e[field] for field in ("source", "target"))
           for e in edges):
        raise ValueError("each edge needs string source and target")
    return deepcopy(graph)


def build_graph(nodes, edges, *, schema=None):
    """Construct an isolated JSON graph; do not infer ontology facts or mutate input."""
    graph = _graph_copy({"nodes": nodes, "edges": edges})
    ids = {node["id"] for node in graph["nodes"]}
    if any(edge["source"] not in ids or edge["target"] not in ids for edge in graph["edges"]):
        raise ValueError("build_graph does not accept dangling edges")
    if schema is not None:
        if not isinstance(schema, str) or not schema:
            raise ValueError("schema must be a nonempty string")
        graph["schema"] = schema
    return graph


def record_graph(value, *, source):
    """Project a parsed JSON/TOON definition as a reversible, source-scoped graph.

    Source contains a nonempty id and SHA-256 of the author's original bytes.
    Field names, array positions, scalar types and values are structural facts;
    this projection infers no domain relation or physical observation. The same
    parsed value remains suitable for the owning implementation's validator.
    """
    if (not isinstance(source, dict) or not isinstance(source.get("id"), str)
            or not source["id"] or not isinstance(source.get("sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])):
        raise ValueError("source needs an id and SHA-256 of the original bytes")
    # Refuse silent JSON coercion (e.g. tuple values and non-string keys),
    # including keys that would collapse to the same JSON field name.
    normalized = json.loads(json.dumps(source, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    if normalized != source:
        raise ValueError("source metadata must be JSON without coercion")
    source = normalized
    identity = json.dumps([source["id"], source["sha256"]], ensure_ascii=False, separators=(",", ":"))
    root = "record:" + hashlib.sha256(identity.encode("utf-8")).hexdigest() + "#"
    nodes, edges, active = [], [], set()
    types = {dict: "Object", list: "Array", str: "String", int: "Integer",
             float: "Number", bool: "Boolean", type(None): "Null"}

    def visit(item, pointer, name):
        kind = types.get(type(item))
        if kind is None or (type(item) is float and not math.isfinite(item)):
            raise ValueError("record graph needs a finite JSON value")
        identifier = root + pointer
        node = {"id": identifier, "type": kind, "name": name, "pointer": pointer}
        nodes.append(node)
        if type(item) not in (dict, list):
            # TOON can write whole-valued floats such as 6.0 as the integer 6.
            # Store the finite Number's round-trippable spelling under its explicit type.
            node["value"] = repr(item) if type(item) is float else item
            return identifier
        if id(item) in active:
            raise ValueError("record graph does not accept cyclic records")
        active.add(id(item))
        try:
            children = item.items() if type(item) is dict else enumerate(item)
            for position, (key, child) in enumerate(children):
                if type(item) is dict and type(key) is not str:
                    raise ValueError("record field names must be strings")
                escaped = str(key).replace("~", "~0").replace("/", "~1")
                target = visit(child, pointer + "/" + escaped, str(key))
                edge = {"source": identifier, "target": target,
                        "kind": "hasField" if type(item) is dict else "hasItem",
                        "position": position}
                if type(item) is dict:
                    edge["key"] = key
                edges.append(edge)
        finally:
            active.remove(id(item))
        return identifier

    visit(value, "", "root")
    result = build_graph(nodes, edges, schema="kg-record-graph/1")
    model = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return dict(result, root=root, source=source, record_sha256=hashlib.sha256(model.encode("utf-8")).hexdigest())


def _canonical_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False)


def record_from_graph(graph):
    """Recover the parsed record from a complete structural projection, not a graph slice.

    Reject dangling, altered, cyclic, ambiguous or incomplete data by validating
    the graph and comparing the canonical reprojection, including scalar types,
    field order and source identity. Original bytes remain the author's file.
    """
    if not isinstance(graph, dict) or graph.get("schema") != "kg-record-graph/1":
        raise ValueError("expected kg-record-graph/1")
    checked = _graph_copy(graph)
    nodes = {node["id"]: node for node in checked["nodes"]}
    children = {}
    for edge in checked["edges"]:
        if edge["source"] not in nodes or edge["target"] not in nodes:
            raise ValueError("dangling record graph edge")
        if type(edge.get("position")) is not int or edge["position"] < 0:
            raise ValueError("invalid record graph position")
        children.setdefault(edge["source"], []).append(edge)
    seen = set()

    def restore(identifier):
        if identifier not in nodes or identifier in seen:
            raise ValueError("missing or repeated record graph node")
        seen.add(identifier)
        node = nodes[identifier]
        items = sorted(children.get(identifier, ()), key=lambda edge: edge["position"])
        if [edge["position"] for edge in items] != list(range(len(items))):
            raise ValueError("record graph positions must be consecutive")
        if node.get("type") == "Object":
            if any(edge.get("kind") != "hasField" or type(edge.get("key")) is not str for edge in items):
                raise ValueError("invalid record object edge")
            if len({edge["key"] for edge in items}) != len(items):
                raise ValueError("duplicate record field")
            return {edge["key"]: restore(edge["target"]) for edge in items}
        if node.get("type") == "Array":
            if any(edge.get("kind") != "hasItem" for edge in items):
                raise ValueError("invalid record array edge")
            return [restore(edge["target"]) for edge in items]
        if items or "value" not in node:
            raise ValueError("invalid record scalar node")
        if node.get("type") == "Number":
            try:
                if not isinstance(node["value"], str):
                    raise ValueError("record Number needs its exact spelling")
                value = float(node["value"])
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("invalid record Number") from exc
            if not math.isfinite(value) or repr(value) != node["value"]:
                raise ValueError("record Number is not canonical and finite")
            return value
        return node["value"]

    if not isinstance(checked.get("root"), str):
        raise ValueError("record graph requires a root id")
    value = restore(checked["root"])
    rebuilt = record_graph(value, source=checked.get("source"))
    if seen != set(nodes) or _canonical_json(rebuilt) != _canonical_json(checked):
        raise ValueError("record graph is incomplete or differs from the canonical projection")
    return value


def table_graph(data, shape=None, *, scope=""):
    """🗂️ Read a definition's own tables as a graph, so its facts are written once and never again for the graph.

    ``shape`` (default: the definition's own ``graph`` entry) says, once per kind of definition, what its columns are::

        graph:
          type: Calculation
          name: title
          nodes[2]{table,id,type,name}:
            symbols,symbol,Quantity,label
            results,symbol,Quantity,label
          edges[3]{table,column,relation,type}:
            results,uses,uses,Quantity
            symbols,unit,unit,Unit
            results,unit,unit,Unit

    ``nodes``: each row of ``table`` is a node; ``id`` and ``name`` are its columns and ``type`` is the type itself (left empty, the
    row's own ``type`` column). ``edges``: a cell of ``column`` (one value or a list) points from its row to a ``type`` that ``nodes``
    lists, by that row's id, or to any other type, by the value itself: that node is made once and shared. An empty ``table`` is the
    definition's own top level. With ``type``, the definition is a node too and each row is ``partOf`` it. A table is a list of rows,
    or a mapping whose keys are the column ``key`` (and a plain value the column ``value``). Every other plain cell stays an attribute
    under its column's name; an empty cell is one that was not written, and nested parts are left to the definition.

    Three more columns, each written only where it is needed. ``split`` (edges): the text between the values of a cell that holds
    several (``" "``, ``"|"``). ``relation`` (nodes): a table inside other rows is named by its path (``faces.feelings``), and each of
    its rows points to the row that holds it, by this relation (``partOf`` when empty). ``key`` (nodes, true): the id column is the
    thing's own key, not a handle. Its node is ``type:cell``, the very node any other definition points at by that value; rows of
    several tables with one key add up to one node and may not contradict each other, and the node's ``key`` lists the columns
    that made it one. ``⚙`` and ``⚙️`` are one value (``_key``); without a written name, the node is called as it was first written.

    🔑 A row's id is a handle: ``scope/`` and the cell, or the table and row number when the cell is empty. The same symbol in two
    definitions stays two nodes; whether they are one is settled last, by ``ontology.identity``. ``record_graph`` is the other reading:
    every field in its place, reversible, and without a word about what the columns mean.
    """
    shape = data.get("graph") if shape is None else shape
    if (not isinstance(shape, dict) or set(shape) - {"type", "name", "nodes", "edges"} or not (shape.get("type") or shape.get("nodes"))):
        raise ValueError("a table graph's shape takes nodes, edges, and type and name for the definition itself")
    places, pointers = shape.get("nodes"), shape.get("edges")
    places = [] if places is None else places
    pointers = [] if pointers is None else pointers
    for rows, columns, needed in ((places, "table id type name key relation", {"table", "id"}), (pointers, "table column relation type split", {"column", "relation", "type"})):
        if not isinstance(rows, (list, tuple)) or any(not isinstance(row, dict) or set(row) - set(columns.split()) or any(not row.get(key) for key in needed) for row in rows):
            raise ValueError(f"a row of a table graph's shape takes {columns} and needs {', '.join(sorted(needed))}")
    tables = {row["table"] for row in places} | ({""} if shape.get("type") else set())
    if stray := {row.get("table") or "" for row in pointers} - tables:
        raise ValueError(f"edges leave from a table that is no node: {', '.join(sorted(stray)) or 'the definition itself'}")
    blank = lambda cell: cell is None or cell == "" or cell == []
    plain = lambda cell: not isinstance(cell, dict) and not (isinstance(cell, list) and any(isinstance(item, (dict, list)) for item in cell))
    prefix = f"{scope}/" if scope else ""
    nodes, edges, written, known, tabled = {}, {}, [], {}, {"": [(data, None)]}   # tabled: each table's (row, the row that holds it)

    def rows_of(table):
        if table in tabled:
            return tabled[table]
        outer, _, inner = ("", "", table) if table in data else table.rpartition(".")
        found = []
        for holder, _ in ([(data.get(outer), None)] if isinstance(data.get(outer), dict) and outer not in {row["table"] for row in places} else rows_of(outer)):
            rows = holder.get(inner)
            if rows is None:
                rows = []
            if isinstance(rows, dict):
                mapped = []
                for key, row in rows.items():
                    if isinstance(row, dict) and "key" in row and _canonical_json(row["key"]) != _canonical_json(key):
                        raise ValueError(f"{table}: row key contradicts its mapping key")
                    mapped.append({"key": key, **(row if isinstance(row, dict) else {"value": row})})
                rows = mapped
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError(f"{table} is not a table of rows")
            found += [(row, holder) for row in rows]
        return tabled.setdefault(table, found)

    def link(source, relation, target):
        edges[source, relation, target] = {"source": source, "relation": relation, "target": target}

    def add(identity, row, table, kind, column, name, handle=None, key=False):
        pointing = [edge for edge in pointers if (edge.get("table") or "") == table]
        node = {"id": identity, "type": kind, **({"name": str(row[name])} if name and not blank(row.get(name)) else {})}
        for title, cell in row.items():
            if (blank(cell) or not plain(cell) or title in (name, *(edge["column"] for edge in pointing))
                    or title == column and (key or column in ("id", "name", "key"))):
                continue   # said already: as the node's name, by an edge or in its id
            if title in ("id", "name", "key") or title == "type" and cell != kind:
                raise ValueError(f"{table or 'the definition'}: the column {title} needs its place in the shape")
            node[title] = cell
        if key:
            node["key"] = [f"{table}.{column}"]
        said = nodes.setdefault(identity, node)
        if said is not node:
            if not key or "key" not in said:
                raise ValueError(f"{identity} is listed twice")
            _add_up(said, node, table)
        if handle is not None:
            handles = known.setdefault(kind, {})
            if handles.setdefault(handle, identity) != identity:
                raise ValueError(f"{kind} {handle}: ambiguous row id")
        written.append((identity, row, table, pointing))

    record, holders, containment, spelled = None, {}, [], {}   # spelled: a key as its first row writes it
    if shape.get("type"):
        record = scope or str(data.get("id") or shape["type"])
        add(record, data, "", shape["type"], "id", shape.get("name"))
    for place in places:
        for number, (row, holder) in enumerate(rows_of(place["table"]), 1):
            kind, cell, key = place.get("type") or row.get("type"), row.get(place["id"]), bool(place.get("key"))
            if not isinstance(kind, str) or not kind:
                raise ValueError(f"{place['table']} row {number} has no type")
            empty = blank(cell)
            if key and empty:
                raise ValueError(f"{place['table']} row {number} has no {place['id']}, its key")
            if key:
                spelled.setdefault(f"{kind}:{_key(cell)}", str(cell))
            identity = f"{kind}:{_key(cell)}" if key else prefix + (f"{place['table']}-{number}" if empty else str(cell))
            add(identity, row, place["table"], kind, place["id"], place.get("name"), None if empty else _key(cell) if key else str(cell), key)
            holders.setdefault(id(row), set()).add(identity)
            containment.append((identity, id(holder), place.get("relation") or "partOf"))
    # Resolve containment only after every declared row has an identity.
    for identity, holder_id, relation in containment:
        if holder_id in holders:
            parents = holders[holder_id]
            if len(parents) != 1:
                raise ValueError(f"{identity}: ambiguous containing row")
            link(identity, relation, next(iter(parents)))
        elif record is not None:
            link(identity, "partOf", record)
    for node in nodes.values():
        if "key" in node:
            node.setdefault("name", spelled[node["id"]])
    local, shared = {place.get("type") for place in places} | set(known), {}
    for identity, row, table, pointing in written:
        for edge in pointing:
            cell, kind = row.get(edge["column"]), edge["type"]
            if not plain(cell):
                raise ValueError(f"{table} {edge['column']} points with plain values")
            if edge.get("split") and isinstance(cell, str):
                cell = [part.strip() for part in cell.split(edge["split"]) if part.strip()]
            for value in () if blank(cell) else cell if isinstance(cell, list) else [cell]:
                handles = known.get(kind, {})
                target = handles.get(str(value), handles.get(_key(value)))
                if target is None and kind in local:
                    raise ValueError(f"{identity} {edge['relation']} {value}: no {kind} has that id")
                if target is None:
                    target = f"{kind}:{_key(value)}"
                    shared.setdefault(target, {"id": target, "type": kind, "name": str(value)})
                link(identity, edge["relation"], target)
    return build_graph([*nodes.values(), *shared.values()], list(edges.values()))


def _key(cell):
    """🔣 The text a value is known by in ``type:value``: without the variation selectors U+FE0E and U+FE0F, which only ask for the text
    or the colour drawing of the same character."""
    return str(cell).translate({0xFE0E: None, 0xFE0F: None})


def _add_up(said, node, where):
    """🗝️ What two rows with one key say of the thing, in ``said``: every cell of both, the columns that made them one, and no
    contradiction. A name that is only the key's own text gives way to a written one."""
    own = said["id"].partition(":")[2]
    said["key"] = list(dict.fromkeys([*said["key"], *node["key"]]))
    node = {title: cell for title, cell in node.items() if title != "key" and not (title == "name" and _key(cell) == own)}
    if other := [title for title in node if title in said and _canonical_json(said[title]) != _canonical_json(node[title]) and not (title == "name" and _key(said[title]) == own)]:
        raise ValueError(f"{said['id']} is described twice, with another {other[0]} in {where}")
    said.update(node)


def join_graphs(graphs):
    """🧩 Several graphs as one: a node they share is kept once and must say the same everywhere. Nothing is matched by name.

    A node that is only pointed at (``type:value`` and no more, as ``table_graph`` makes it) gives way to the one that describes it.
    🗝️ Nodes that ``table_graph`` made by the same ``key`` add up, as the rows of one definition's tables do: each keeps what the other
    does not say, a contradiction is refused, and ``key`` lists the columns of both."""
    nodes, edges = {}, []
    pointed = lambda node: node == {"id": f"{node.get('type')}:{_key(node.get('name'))}", "type": node.get("type"), "name": node.get("name")}
    keyed = lambda node: isinstance(node.get("key"), list) and node["id"].startswith(f"{node.get('type')}:")
    for graph in graphs:
        for node in graph["nodes"]:
            said = nodes.setdefault(node["id"], node)
            if pointed(said) and not pointed(node):
                nodes[node["id"]] = node
            elif said is not node and not pointed(node) and _canonical_json(said) != _canonical_json(node):
                if not (keyed(said) and keyed(node)):
                    raise ValueError(f"{node['id']} differs between the graphs")
                nodes[node["id"]] = said = {**said}   # a graph that was given stays as it was
                _add_up(said, node, "another graph")
        edges.extend(graph["edges"])
    return build_graph(list(nodes.values()), edges)


def concept_view(graph):
    """Project recorded edge statements around explicit shared concept nodes.

    Input uses the normal nodes/edges contract. An edge's optional "topics"
    contains IDs of existing concept nodes, in the caller's vocabulary. No
    classification or dependency is inferred from names, text or proximity.
    Missing topics are displayed in a separate unclassified bucket.

    Each original statement gets its own view node and retains the full
    original edge (including direction, provenance and state). This avoids
    joining unrelated sources and targets merely because they share a topic.
    The result is a view for drawing/filtering, NOT an ontology assertion or
    a replacement dependency graph for impact walks. "spine" supplies the
    central node IDs for a renderer; it does not introduce links between them.
    """
    original = build_graph(graph["nodes"], graph["edges"])
    nodes = original["nodes"]
    known = {node["id"] for node in nodes}
    used = set(known)
    statements = original["edges"]
    edges, spine = [], set()
    unknown = None

    def allocate(base):
        # View IDs cannot overwrite a real node, including user IDs that
        # happen to resemble a generated statement or bucket identifier.
        candidate = base
        while candidate in used:
            candidate += "~"
        used.add(candidate)
        return candidate

    for index, statement in enumerate(statements):
        topics = statement.get("topics", [])
        if not isinstance(topics, list) or any(
            not isinstance(topic, str) or topic not in known for topic in topics
        ) or len(topics) != len(set(topics)):
            raise ValueError("edge topics must be a list of distinct existing node IDs")
        relation = statement.get("relation", statement.get("kind"))
        if not isinstance(relation, str) or not relation.strip():
            raise ValueError("concept view requires a named relation on each edge")
        if not topics:
            if unknown is None:
                unknown = allocate("view:unclassified")
                nodes.append({"id": unknown, "name": "未分類", "view_role": "unclassified"})
            topics = [unknown]
        identity = allocate(f"view:statement:{index}")
        nodes.append({"id": identity, "name": relation, "view_role": "statement",
                      "statement": statement})
        edges.extend([
            {"source": statement["source"], "target": identity, "relation": "view:source"},
            {"source": identity, "target": statement["target"], "relation": "view:target"},
        ])
        for topic in topics:
            spine.add(topic)
            edges.append({"source": topic, "target": identity, "relation": "view:about"})

    result = build_graph(nodes, edges, schema="onto-concept-view/1")
    result["spine"] = sorted(spine - {unknown}) + ([unknown] if unknown else [])
    result["view_only"] = True
    result["source_schema"] = graph.get("schema")
    return result


def concept_memberships(graph, *, topics=None):
    """Summarize explicit topic memberships without asserting direct dependencies.

    Reuse concept_view for validation and stable statement IDs. Keep one
    concept-to-participant edge per pair, with separate source/target roles
    and references to every statement. The original statements are retained
    in the returned "statements" list. Selecting topics is a display filter,
    not an inference, and does not imply a source-to-target cross product.
    """
    view = concept_view(graph)
    if topics is None:
        selected = set(view["spine"])
    else:
        if (not isinstance(topics, (list, tuple)) or
                any(not isinstance(t, str) for t in topics) or
                len(set(topics)) != len(topics) or not set(topics) <= set(view["spine"])):
            raise ValueError("topics must be distinct IDs in the concept spine")
        selected = set(topics)
    statements = {n["id"]: n for n in view["nodes"] if n.get("view_role") == "statement"
                  and "statement" in n}
    # Use only the generated view edges as membership evidence, not any
    # source graph node's arbitrary view_role/statement attributes.
    source_nodes = {n["id"] for n in graph["nodes"]}
    statements = {k: v for k, v in statements.items() if k not in source_nodes}
    groups, included = {}, set()
    for edge in view["edges"]:
        if edge["relation"] != "view:about" or edge["source"] not in selected:
            continue
        topic, statement_id = edge["source"], edge["target"]
        statement = statements[statement_id]["statement"]
        included.add(statement_id)
        for role in ("source", "target"):
            participant = statement[role]
            group = groups.setdefault((topic, participant), {"source": [], "target": []})
            group[role].append(statement_id)
    ids = selected | {participant for _, participant in groups}
    nodes = [n for n in view["nodes"] if n["id"] in ids]
    edges = [{"source": topic, "target": participant, "relation": "view:membership",
              "roles": roles, "count": len(set(roles["source"]) | set(roles["target"]))}
             for (topic, participant), roles in sorted(groups.items())]
    result = build_graph(nodes, edges, schema="onto-concept-memberships/1")
    result.update(spine=[t for t in view["spine"] if t in selected],
                  view_only=True, source_schema=view["source_schema"],
                  statements=[n for n in statements.values() if n["id"] in included])
    return result


def slice_graph(graph, seeds, *, depth=1, direction="both", relations=None):
    """Induced subgraph around seed node IDs, with bounded directed expansion.

    depth=0 keeps only the seeds. direction=out/in/both controls traversal, not
    the orientation of the edges retained in the result. No new edges are inferred.
    """
    data = _graph_copy(graph)
    if isinstance(seeds, str):
        seeds = [seeds]
    if not isinstance(seeds, (list, tuple, set, frozenset)) or not seeds:
        raise ValueError("seeds must be one or more node ids")
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
        raise ValueError("depth must be a nonnegative integer")
    if direction not in ("both", "in", "out"):
        raise ValueError("direction must be one of both, in, out")
    nodes = {node["id"] for node in data["nodes"]}
    selected = set(seeds)
    if not selected <= nodes:
        raise ValueError("unknown seed node: " + ", ".join(sorted(map(str, selected - nodes))))
    if relations is not None:
        if isinstance(relations, str):
            relations = [relations]
        relations = set(relations)
        if not all(isinstance(item, str) and item for item in relations):
            raise ValueError("relations must contain nonempty strings")
    reached = set(selected)
    frontier = selected
    adjacency = {}
    if depth:
        for edge in data["edges"]:
            label = edge.get("kind", edge.get("relation"))
            if relations is not None and label not in relations:
                continue
            source, target = edge["source"], edge["target"]
            # Dangling endpoints have never been eligible traversal nodes.
            if source not in nodes or target not in nodes:
                continue
            if direction in ("both", "out"):
                adjacency.setdefault(source, set()).add(target)
            if direction in ("both", "in"):
                adjacency.setdefault(target, set()).add(source)
    for _ in range(depth):
        frontier = {neighbor for node in frontier
                    for neighbor in adjacency.get(node, ())} - reached
        reached.update(frontier)
        if not frontier:
            break
    data["nodes"] = [node for node in data["nodes"] if node["id"] in reached]
    data["edges"] = [
        edge for edge in data["edges"]
        if edge["source"] in reached and edge["target"] in reached and
        (relations is None or edge.get("kind", edge.get("relation")) in relations)
    ]
    return data


def mask_graph(graph, *, node_ids=None, keys=("name", "label"), replacement="[MASKED]"):
    """Hide selected node fields without changing identities or edges.

    Fields in the nested properties mapping are masked too. The mask is a copy;
    it never modifies the caller's graph or silently removes graph relationships.
    """
    data = _graph_copy(graph)
    if node_ids is None:
        selected = {n["id"] for n in data["nodes"]}
    else:
        selected = {node_ids} if isinstance(node_ids, str) else set(node_ids)
    known = {n["id"] for n in data["nodes"]}
    if not selected <= known:
        raise ValueError("unknown masked node: " + ", ".join(sorted(map(str, selected - known))))
    if isinstance(keys, str):
        keys = (keys,)
    if not isinstance(keys, (tuple, list, set, frozenset)) or not keys or any(
        not isinstance(key, str) or not key or key in {"id", "source", "target"} for key in keys
    ):
        raise ValueError("mask keys must be nonempty and must not include node ids or edge endpoints")
    for node in data["nodes"]:
        if node["id"] not in selected:
            continue
        for key in keys:
            if key in node:
                node[key] = replacement
            if isinstance(node.get("properties"), dict) and key in node["properties"]:
                node["properties"][key] = replacement
    return data


def rotate_graph(graph, *, quarter_turns=1, center=(0, 0)):
    """Rotate positioned node layouts by multiples of 90 degrees, never edges.

    Accepts node x/y or node.position.x/y. This is a visual layout operation,
    not a semantic reversal of predicates.
    """
    import math

    data = _graph_copy(graph)
    if isinstance(quarter_turns, bool) or not isinstance(quarter_turns, int):
        raise ValueError("quarter_turns must be an integer")
    if not isinstance(center, (tuple, list)) or len(center) != 2 or any(
        isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in center
    ):
        raise ValueError("center must be a pair of finite numbers")
    changed = False
    for node in data["nodes"]:
        location = node.get("position")
        location = location if isinstance(location, dict) else node
        if "x" not in location and "y" not in location:
            continue
        x, y = location.get("x"), location.get("y")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (x, y)):
            raise ValueError("position must contain finite x and y")
        x -= center[0]
        y -= center[1]
        for _ in range(quarter_turns % 4):
            x, y = -y, x
        location["x"], location["y"] = x + center[0], y + center[1]
        changed = True
    if not changed:
        raise ValueError("graph has no positioned nodes to rotate")
    return data


def perturb_graph(graph, *, mode="remove-edge", edge_index=0):
    """Deterministic adversarial graph test fixture, never a claim about reality.

    remove-edge: simulate missing evidence.
    reverse-edge: test direction-sensitive reasoning.
    dangling-edge: remove the target node while deliberately retaining its edge.
    """
    data = _graph_copy(graph)
    if mode not in ("remove-edge", "reverse-edge", "dangling-edge"):
        raise ValueError("unknown graph perturbation")
    if isinstance(edge_index, bool) or not isinstance(edge_index, int) or not 0 <= edge_index < len(data["edges"]):
        raise ValueError("edge_index out of range")
    if mode == "remove-edge":
        data["edges"].pop(edge_index)
    elif mode == "reverse-edge":
        edge = data["edges"][edge_index]
        edge["source"], edge["target"] = edge["target"], edge["source"]
    else:
        target = data["edges"][edge_index]["target"]
        data["nodes"] = [node for node in data["nodes"] if node["id"] != target]
    return data


__all__ += ["build_graph", "table_graph", "join_graphs", "concept_view", "concept_memberships", "slice_graph", "mask_graph", "rotate_graph", "perturb_graph"]
