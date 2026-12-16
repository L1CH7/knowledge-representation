"""Движок семантической сети: 5 видов запросов, собственный BFS/DFS и валидация словаря отношений."""

from __future__ import annotations

from collections import deque
from typing import Any

from rdflib import Literal, RDF, RDFS, URIRef

from engine.kb_store import KBStore


class SemanticNetEngine:
    """Реализует операции и 5 видов запросов над графом semantic_net."""

    def __init__(self, store: KBStore) -> None:
        self.store = store

    @property
    def graph(self):
        return self.store.get_graph("semantic_net")

    @property
    def SN(self):
        return self.store.SN

    @property
    def EX(self):
        return self.store.EX

    def _sn_uri(self, value: str | URIRef) -> URIRef:
        if isinstance(value, URIRef):
            return value
        text = str(value).strip()
        if text.startswith(("http://", "https://", "urn:")):
            return URIRef(text)
        if ":" in text:
            return self.store.uri(text)
        return self.SN[text]

    # ------------------------------------------------------------------
    # Справочники групп, понятий и словаря отношений
    # ------------------------------------------------------------------
    def list_groups(self) -> list[dict[str, str]]:
        groups = []
        for g_uri in sorted(self.graph.subjects(RDF.type, self.SN.ConceptGroup), key=str):
            groups.append(
                {
                    "uri": str(g_uri),
                    "qname": self.store.qname(g_uri),
                    "label": self.store.label(g_uri, ("semantic_net",)),
                }
            )
        return groups

    def list_relation_types(self) -> list[dict[str, Any]]:
        rels = []
        for r_uri in sorted(self.graph.subjects(RDF.type, self.SN.RelationType), key=str):
            domain_groups = [self.store.qname(d) for d in self.graph.objects(r_uri, self.SN.domainGroup)]
            range_groups = [self.store.qname(rg) for rg in self.graph.objects(r_uri, self.SN.rangeGroup)]
            is_trans = self.graph.value(r_uri, self.SN.isTransitive)
            same_grp = self.graph.value(r_uri, self.SN.sameGroupOnly)
            rels.append(
                {
                    "uri": str(r_uri),
                    "qname": self.store.qname(r_uri),
                    "label": self.store.label(r_uri, ("semantic_net",)),
                    "inverse_label": str(self.graph.value(r_uri, self.SN.inverseLabel) or ""),
                    "relation_group": str(self.graph.value(r_uri, self.SN.relationGroup) or ""),
                    "domain_groups": domain_groups,
                    "range_groups": range_groups,
                    "is_transitive": bool(is_trans.toPython()) if isinstance(is_trans, Literal) else False,
                    "same_group_only": bool(same_grp.toPython()) if isinstance(same_grp, Literal) else False,
                }
            )
        return rels

    def _relation_uri_set(self) -> set[URIRef]:
        return set(self.graph.subjects(RDF.type, self.SN.RelationType))

    def list_concepts(self) -> list[dict[str, Any]]:
        concepts = []
        for c_uri in sorted(self.graph.subjects(RDF.type, self.SN.Concept), key=str):
            grp = self.graph.value(c_uri, self.SN.inGroup)
            concepts.append(
                {
                    "uri": str(c_uri),
                    "qname": self.store.qname(c_uri),
                    "label": self.store.label(c_uri, ("semantic_net",)),
                    "group_qname": self.store.qname(grp) if grp else "",
                    "group_label": self.store.label(grp, ("semantic_net",)) if isinstance(grp, URIRef) else "",
                    "comment": str(self.graph.value(c_uri, RDFS.comment) or ""),
                }
            )
        return concepts

    # ------------------------------------------------------------------
    # Запрос 1: Карточка понятия (собственные + унаследованные по isA)
    # ------------------------------------------------------------------
    def get_isa_ancestors(self, concept_uri: URIRef) -> list[URIRef]:
        """Возвращает упорядоченный список предков по sn:isA (от ближайшего к корню)."""
        ancestors: list[URIRef] = []
        visited: set[URIRef] = {concept_uri}
        queue: deque[URIRef] = deque([concept_uri])
        while queue:
            curr = queue.popleft()
            for parent in self.graph.objects(curr, self.SN.isA):
                if isinstance(parent, URIRef) and parent not in visited:
                    visited.add(parent)
                    ancestors.append(parent)
                    queue.append(parent)
        return ancestors

    def get_concept_card(self, concept_id: str | URIRef) -> dict[str, Any]:
        c_uri = self._sn_uri(concept_id)
        if (c_uri, RDF.type, self.SN.Concept) not in self.graph:
            raise KeyError(f"Понятие не найдено в семантической сети: {concept_id}")

        grp = self.graph.value(c_uri, self.SN.inGroup)
        rel_types = self._relation_uri_set()

        own_properties = [str(p) for p in self.graph.objects(c_uri, self.SN.hasProperty)]
        inherited_properties: list[dict[str, str]] = []
        seen_props = set(own_properties)

        ancestors = self.get_isa_ancestors(c_uri)
        for anc in ancestors:
            anc_label = self.store.label(anc, ("semantic_net",))
            anc_qname = self.store.qname(anc)
            for p in self.graph.objects(anc, self.SN.hasProperty):
                p_str = str(p)
                if p_str not in seen_props:
                    seen_props.add(p_str)
                    inherited_properties.append(
                        {
                            "value": p_str,
                            "from_concept": anc_qname,
                            "from_label": anc_label,
                        }
                    )

        outgoing: list[dict[str, str]] = []
        for pred, obj in self.graph.predicate_objects(c_uri):
            if pred in rel_types and isinstance(obj, URIRef):
                outgoing.append(
                    {
                        "relation": self.store.qname(pred),
                        "relation_label": self.store.label(pred, ("semantic_net",)),
                        "target": self.store.qname(obj),
                        "target_label": self.store.label(obj, ("semantic_net",)),
                    }
                )

        incoming: list[dict[str, str]] = []
        for subj, pred in self.graph.subject_predicates(c_uri):
            if pred in rel_types and isinstance(subj, URIRef):
                incoming.append(
                    {
                        "source": self.store.qname(subj),
                        "source_label": self.store.label(subj, ("semantic_net",)),
                        "relation": self.store.qname(pred),
                        "relation_label": self.store.label(pred, ("semantic_net",)),
                        "inverse_label": str(self.graph.value(pred, self.SN.inverseLabel) or ""),
                    }
                )

        # Связанные фреймы, правила и сценарии (через ex:mapsToConcept и ex:source)
        linked_frames: list[dict[str, str]] = []
        frames_g = self.store.get_graph("frames")
        for f_uri in frames_g.subjects(self.EX.mapsToConcept, c_uri):
            linked_frames.append(
                {
                    "qname": self.store.qname(f_uri),
                    "label": self.store.label(f_uri, ("frames",)),
                    "kind": str(frames_g.value(f_uri, self.EX.frameKind) or "frame"),
                }
            )

        linked_rules: list[str] = []
        rules_g = self.store.get_graph("rules")
        for r_uri in rules_g.subjects(self.EX.source, c_uri):
            linked_rules.append(self.store.qname(r_uri))

        return {
            "uri": str(c_uri),
            "qname": self.store.qname(c_uri),
            "label": self.store.label(c_uri, ("semantic_net",)),
            "group_qname": self.store.qname(grp) if grp else "",
            "group_label": self.store.label(grp, ("semantic_net",)) if isinstance(grp, URIRef) else "",
            "comment": str(self.graph.value(c_uri, RDFS.comment) or ""),
            "ancestors": [
                {"qname": self.store.qname(a), "label": self.store.label(a, ("semantic_net",))}
                for a in ancestors
            ],
            "own_properties": own_properties,
            "inherited_properties": inherited_properties,
            "outgoing_relations": outgoing,
            "incoming_relations": incoming,
            "linked_frames": linked_frames,
            "linked_rules": linked_rules,
            "user_origin": str(self.graph.value(c_uri, self.EX.userOrigin) or ""),
        }

    # ------------------------------------------------------------------
    # Запрос 2: Собственные BFS и DFS без сторонних графовых библиотек
    # ------------------------------------------------------------------
    def _build_adjacency(self, directed: bool = False) -> dict[URIRef, list[tuple[URIRef, URIRef, str]]]:
        """Строит список смежности: node -> [(neighbor, relation_uri, direction)]."""
        rel_types = self._relation_uri_set()
        concepts = set(self.graph.subjects(RDF.type, self.SN.Concept))
        adj: dict[URIRef, list[tuple[URIRef, URIRef, str]]] = {c: [] for c in concepts}
        for s, p, o in self.graph:
            if p in rel_types and s in concepts and o in concepts:
                adj[s].append((o, p, "forward"))
                if not directed:
                    adj[o].append((s, p, "backward"))
        for k in adj:
            adj[k].sort(key=lambda item: (str(item[0]), str(item[1])))
        return adj

    def bfs_path(self, start_id: str | URIRef, end_id: str | URIRef, directed: bool = False) -> dict[str, Any]:
        """Собственный поиск в ширину (BFS) с возвратом порядка обхода и пути."""
        start = self._sn_uri(start_id)
        end = self._sn_uri(end_id)
        adj = self._build_adjacency(directed=directed)
        if start not in adj or end not in adj:
            return {"algorithm": "BFS", "found": False, "path": [], "edges": [], "visited_order": [], "visited_count": 0}

        visited: set[URIRef] = {start}
        visited_order: list[dict[str, str]] = []
        parent_map: dict[URIRef, tuple[URIRef, URIRef, str] | None] = {start: None}
        queue: deque[URIRef] = deque([start])

        found = False
        while queue:
            curr = queue.popleft()
            visited_order.append({"qname": self.store.qname(curr), "label": self.store.label(curr, ("semantic_net",))})
            if curr == end:
                found = True
                break
            for nxt, rel_uri, direction in adj[curr]:
                if nxt not in visited:
                    visited.add(nxt)
                    parent_map[nxt] = (curr, rel_uri, direction)
                    queue.append(nxt)

        return self._format_search_result("BFS", found, end, parent_map, visited_order)

    def dfs_path(self, start_id: str | URIRef, end_id: str | URIRef, directed: bool = False) -> dict[str, Any]:
        """Собственный поиск в глубину (DFS) с возвратом порядка обхода и пути."""
        start = self._sn_uri(start_id)
        end = self._sn_uri(end_id)
        adj = self._build_adjacency(directed=directed)
        if start not in adj or end not in adj:
            return {"algorithm": "DFS", "found": False, "path": [], "edges": [], "visited_order": [], "visited_count": 0}

        visited: set[URIRef] = set()
        visited_order: list[dict[str, str]] = []
        parent_map: dict[URIRef, tuple[URIRef, URIRef, str] | None] = {start: None}
        stack: list[URIRef] = [start]

        found = False
        while stack:
            curr = stack.pop()
            if curr in visited:
                continue
            visited.add(curr)
            visited_order.append({"qname": self.store.qname(curr), "label": self.store.label(curr, ("semantic_net",))})
            if curr == end:
                found = True
                break
            for nxt, rel_uri, direction in reversed(adj[curr]):
                if nxt not in visited:
                    if nxt not in parent_map:
                        parent_map[nxt] = (curr, rel_uri, direction)
                    stack.append(nxt)

        return self._format_search_result("DFS", found, end, parent_map, visited_order)

    def _format_search_result(
        self,
        algorithm: str,
        found: bool,
        end: URIRef,
        parent_map: dict[URIRef, tuple[URIRef, URIRef, str] | None],
        visited_order: list[dict[str, str]],
    ) -> dict[str, Any]:
        path_nodes: list[dict[str, str]] = []
        path_edges: list[dict[str, str]] = []
        if found:
            rev_nodes: list[URIRef] = []
            rev_edges: list[dict[str, str]] = []
            curr: URIRef | None = end
            while curr is not None:
                rev_nodes.append(curr)
                step = parent_map.get(curr)
                if step is not None:
                    prev, rel_uri, direction = step
                    rel_label = (
                        self.store.label(rel_uri, ("semantic_net",))
                        if direction == "forward"
                        else str(self.graph.value(rel_uri, self.SN.inverseLabel) or self.store.label(rel_uri, ("semantic_net",)))
                    )
                    rev_edges.append(
                        {
                            "from": self.store.qname(prev),
                            "to": self.store.qname(curr),
                            "relation": self.store.qname(rel_uri),
                            "relation_label": rel_label,
                            "direction": direction,
                        }
                    )
                    curr = prev
                else:
                    curr = None
            rev_nodes.reverse()
            rev_edges.reverse()
            path_nodes = [
                {"qname": self.store.qname(n), "label": self.store.label(n, ("semantic_net",))}
                for n in rev_nodes
            ]
            path_edges = rev_edges

        return {
            "algorithm": algorithm,
            "found": found,
            "path": path_nodes,
            "edges": path_edges,
            "visited_order": visited_order,
            "visited_count": len(visited_order),
        }

    # ------------------------------------------------------------------
    # Запрос 3: SPARQL-запрос по образцу с переменными
    # ------------------------------------------------------------------
    def run_sparql(self, query_str: str) -> dict[str, Any]:
        prefix_block = (
            f"PREFIX sn: <{self.SN}>\n"
            f"PREFIX ex: <{self.EX}>\n"
            f"PREFIX rdf: <{RDF}>\n"
            f"PREFIX rdfs: <{RDFS}>\n"
        )
        full_query = query_str if "PREFIX sn:" in query_str else f"{prefix_block}\n{query_str}"
        res = self.graph.query(full_query)
        columns = [str(v) for v in res.vars] if res.vars else []
        rows = []
        for row in res:
            row_dict = {}
            for col, val in zip(columns, row):
                if isinstance(val, URIRef):
                    row_dict[col] = f"{self.store.label(val, ('semantic_net',))} ({self.store.qname(val)})"
                else:
                    row_dict[col] = str(val) if val is not None else ""
            rows.append(row_dict)
        return {"columns": columns, "rows": rows, "count": len(rows)}

    # ------------------------------------------------------------------
    # Запрос 4: Проверка сети на ошибки
    # ------------------------------------------------------------------
    def validate_network(self) -> dict[str, Any]:
        concepts = set(self.graph.subjects(RDF.type, self.SN.Concept))
        rel_types = self._relation_uri_set()

        # 1. Циклы в иерархии sn:isA
        cycles: list[list[str]] = []
        color: dict[URIRef, int] = {c: 0 for c in concepts}  # 0=white, 1=gray, 2=black
        path_stack: list[URIRef] = []

        def dfs_cycle(node: URIRef) -> None:
            color[node] = 1
            path_stack.append(node)
            for parent in self.graph.objects(node, self.SN.isA):
                if parent not in color:
                    continue
                if color[parent] == 1:
                    idx = path_stack.index(parent)
                    cycles.append([self.store.qname(n) for n in path_stack[idx:] + [parent]])
                elif color[parent] == 0:
                    dfs_cycle(parent)
            path_stack.pop()
            color[node] = 2

        for c in sorted(concepts, key=str):
            if color[c] == 0:
                dfs_cycle(c)

        # 2. Нарушения словаря отношений
        dict_violations: list[dict[str, str]] = []
        connected: set[URIRef] = set()
        for s, p, o in self.graph:
            if p in rel_types and s in concepts and o in concepts:
                connected.add(s)
                connected.add(o)
                err = self._check_relation_pair(s, p, o)
                if err:
                    dict_violations.append(
                        {
                            "source": self.store.qname(s),
                            "relation": self.store.qname(p),
                            "target": self.store.qname(o),
                            "message": err,
                        }
                    )

        # 3. Изолированные вершины
        isolated = [
            {"qname": self.store.qname(c), "label": self.store.label(c, ("semantic_net",))}
            for c in sorted(concepts - connected, key=str)
        ]

        # 4. Дубликаты (совпадающие метки понятий)
        label_map: dict[str, list[str]] = {}
        for c in concepts:
            lbl = self.store.label(c, ("semantic_net",)).strip().lower()
            label_map.setdefault(lbl, []).append(self.store.qname(c))
        duplicates = [
            {"label": lbl, "concepts": qnames}
            for lbl, qnames in label_map.items()
            if len(qnames) > 1
        ]

        is_valid = not (cycles or dict_violations or isolated or duplicates)
        return {
            "is_valid": is_valid,
            "cycles": cycles,
            "dictionary_violations": dict_violations,
            "isolated_nodes": isolated,
            "duplicates": duplicates,
        }

    def _check_relation_pair(self, s: URIRef, p: URIRef, o: URIRef) -> str | None:
        if (p, RDF.type, self.SN.RelationType) not in self.graph:
            return f"Отношение {self.store.qname(p)} отсутствует в словаре отношений."
        s_grp = self.graph.value(s, self.SN.inGroup)
        o_grp = self.graph.value(o, self.SN.inGroup)
        same_grp = self.graph.value(p, self.SN.sameGroupOnly)
        if isinstance(same_grp, Literal) and bool(same_grp.toPython()):
            if s_grp != o_grp:
                return (
                    f"Отношение «{self.store.label(p, ('semantic_net',))}» требует совпадения групп понятий "
                    f"({self.store.qname(s_grp)} != {self.store.qname(o_grp)})."
                )
        dom_groups = set(self.graph.objects(p, self.SN.domainGroup))
        if dom_groups and s_grp not in dom_groups:
            allowed = ", ".join(self.store.qname(g) for g in dom_groups)
            return f"Область определения «{self.store.label(p, ('semantic_net',))}» требует группу [{allowed}], получено {self.store.qname(s_grp)}."
        rng_groups = set(self.graph.objects(p, self.SN.rangeGroup))
        if rng_groups and o_grp not in rng_groups:
            allowed = ", ".join(self.store.qname(g) for g in rng_groups)
            return f"Область значений «{self.store.label(p, ('semantic_net',))}» требует группу [{allowed}], получено {self.store.qname(o_grp)}."
        return None

    # ------------------------------------------------------------------
    # Запрос 5: Фильтрация графа по группам понятий и типам отношений
    # ------------------------------------------------------------------
    def filter_graph(
        self,
        groups: list[str] | None = None,
        relations: list[str] | None = None,
    ) -> dict[str, Any]:
        allowed_groups = {self._sn_uri(g) for g in groups} if groups else None
        rel_types = self._relation_uri_set()
        allowed_rels = {self._sn_uri(r) for r in relations} if relations else rel_types

        nodes = []
        included_uris: set[URIRef] = set()
        for c_uri in sorted(self.graph.subjects(RDF.type, self.SN.Concept), key=str):
            grp = self.graph.value(c_uri, self.SN.inGroup)
            if allowed_groups is not None and grp not in allowed_groups:
                continue
            included_uris.add(c_uri)
            nodes.append(
                {
                    "id": self.store.qname(c_uri),
                    "uri": str(c_uri),
                    "label": self.store.label(c_uri, ("semantic_net",)),
                    "group": self.store.qname(grp) if grp else "",
                    "group_label": self.store.label(grp, ("semantic_net",)) if isinstance(grp, URIRef) else "",
                }
            )

        edges = []
        for s, p, o in self.graph:
            if p in allowed_rels and s in included_uris and o in included_uris:
                edges.append(
                    {
                        "source": self.store.qname(s),
                        "target": self.store.qname(o),
                        "relation": self.store.qname(p),
                        "label": self.store.label(p, ("semantic_net",)),
                    }
                )
        return {"nodes": nodes, "edges": edges}

    # ------------------------------------------------------------------
    # Интерактивное добавление понятия и связи с проверкой словаря
    # ------------------------------------------------------------------
    def add_concept(
        self,
        concept_id: str,
        label: str,
        group_id: str,
        comment: str = "",
        properties: list[str] | None = None,
    ) -> dict[str, Any]:
        c_uri = self._sn_uri(concept_id)
        g_uri = self._sn_uri(group_id)
        if (g_uri, RDF.type, self.SN.ConceptGroup) not in self.graph:
            raise ValueError(f"Неизвестная группа понятий: {group_id}")
        if (c_uri, RDF.type, self.SN.Concept) in self.graph:
            raise ValueError(f"Понятие {self.store.qname(c_uri)} уже существует в сети.")

        self.graph.add((c_uri, RDF.type, self.SN.Concept))
        self.graph.add((c_uri, RDFS.label, Literal(label, lang="ru")))
        self.graph.add((c_uri, self.SN.inGroup, g_uri))
        if comment:
            self.graph.add((c_uri, RDFS.comment, Literal(comment, lang="ru")))
        for prop in properties or []:
            if prop.strip():
                self.graph.add((c_uri, self.SN.hasProperty, Literal(prop.strip(), lang="ru")))

        self.store.save("semantic_net")
        return {
            "qname": self.store.qname(c_uri),
            "label": label,
            "group": self.store.qname(g_uri),
            "suggest_frame": True,
        }

    def add_relation(self, source_id: str, relation_id: str, target_id: str) -> dict[str, Any]:
        s_uri = self._sn_uri(source_id)
        p_uri = self._sn_uri(relation_id)
        o_uri = self._sn_uri(target_id)

        if (s_uri, RDF.type, self.SN.Concept) not in self.graph:
            raise ValueError(f"Исходное понятие не найдено: {source_id}")
        if (o_uri, RDF.type, self.SN.Concept) not in self.graph:
            raise ValueError(f"Целевое понятие не найдено: {target_id}")

        err = self._check_relation_pair(s_uri, p_uri, o_uri)
        if err:
            raise ValueError(err)

        # Проверка на цикл при добавлении sn:isA
        if p_uri == self.SN.isA:
            if s_uri == o_uri or s_uri in self.get_isa_ancestors(o_uri):
                raise ValueError(
                    f"Добавление связи {self.store.qname(s_uri)} sn:isA {self.store.qname(o_uri)} создаёт цикл в иерархии."
                )

        self.graph.add((s_uri, p_uri, o_uri))
        self.store.save("semantic_net")
        return {
            "source": self.store.qname(s_uri),
            "relation": self.store.qname(p_uri),
            "target": self.store.qname(o_uri),
        }
