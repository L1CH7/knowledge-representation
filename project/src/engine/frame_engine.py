"""Фреймовый движок: owlrl, pySHACL, наследование U/S/R/O, демоны IF-ADDED/IF-REMOVED/IF-NEEDED и процедуры."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

import owlrl
import pyshacl
from rdflib import Graph, Literal, OWL, RDF, RDFS, URIRef, XSD
from rdflib.namespace import SH

from engine.kb_store import KBStore


# ------------------------------------------------------------------
# Присоединённые процедуры Python (вызываются по имени из аннотаций в графе)
# ------------------------------------------------------------------
def proc_compute_mcf_gap(store: KBStore, instance_uri: URIRef) -> Literal | None:
    """Вычисляет долю достижения верхней границы 24h Lagrangian MCF (finishedCount / mcfUpperBoundTrips * 100, %)."""
    g = store.get_graph("frames")
    EX = store.EX
    bound_uri = g.value(instance_uri, EX.hasBound)
    if not isinstance(bound_uri, URIRef):
        return None
    mcf_trips_lit = g.value(bound_uri, EX.mcfUpperBoundTrips)
    finished_lit = g.value(instance_uri, EX.finishedCount)
    if mcf_trips_lit is not None and finished_lit is not None:
        mcf_trips = float(mcf_trips_lit.toPython())
        finished = float(finished_lit.toPython())
        if mcf_trips > 0:
            pct = round((finished / mcf_trips) * 100.0, 2)
            return Literal(Decimal(str(pct)), datatype=XSD.decimal)
    return None


def proc_compute_completion_rate(store: KBStore, instance_uri: URIRef) -> Literal | None:
    """Вычисляет долю завершённых поездок (%) относительно спроса ленты demand_tape."""
    g = store.get_graph("frames")
    EX = store.EX
    finished_lit = g.value(instance_uri, EX.finishedCount)
    tape_uri = g.value(instance_uri, EX.usesDemandTape)
    if finished_lit is None or not isinstance(tape_uri, URIRef):
        return None
    trips_lit = g.value(tape_uri, EX.tripsPerDay)
    if trips_lit is None:
        return None
    finished = float(finished_lit.toPython())
    trips = float(trips_lit.toPython())
    if trips <= 0:
        return None
    rate = round((finished / trips) * 100.0, 2)
    return Literal(Decimal(str(rate)), datatype=XSD.decimal)


ATTACHED_PROCEDURES: dict[str, Callable[[KBStore, URIRef], Literal | None]] = {
    "compute_mcf_gap": proc_compute_mcf_gap,
    "compute_completion_rate": proc_compute_completion_rate,
}


class FrameEngine:
    """Управляет фреймами в графе RDF: наследование, ризонер, SHACL, демоны и процедуры."""

    def __init__(self, store: KBStore) -> None:
        self.store = store
        self._inferred_types: dict[URIRef, set[URIRef]] = {}
        self.run_reasoner()

    @property
    def graph(self) -> Graph:
        return self.store.get_graph("frames")

    @property
    def shacl_graph(self) -> Graph:
        return self.store.get_graph("shacl")

    @property
    def EX(self):
        return self.store.EX

    @property
    def SN(self):
        return self.store.SN

    # ------------------------------------------------------------------
    # Ризонер owlrl (RDFS + OWL 2 RL)
    # ------------------------------------------------------------------
    def run_reasoner(self) -> list[dict[str, str]]:
        """Запускает ризонер owlrl поверх копии графа фреймов и возвращает выведенные типы."""
        work = Graph()
        for t in self.graph:
            work.add(t)

        owlrl.DeductiveClosure(owlrl.OWLRL_Semantics).expand(work)

        inferred_list: list[dict[str, str]] = []
        new_inferred_map: dict[URIRef, set[URIRef]] = {}
        classes = set(self.graph.subjects(RDF.type, OWL.Class))

        for s, _, o in work.triples((None, RDF.type, None)):
            if isinstance(s, URIRef) and o in classes:
                if (s, RDF.type, o) not in self.graph and s not in classes:
                    new_inferred_map.setdefault(s, set()).add(o)
                    inferred_list.append(
                        {
                            "instance": self.store.qname(s),
                            "instance_label": self.store.label(s, ("frames",)),
                            "inferred_class": self.store.qname(o),
                            "inferred_class_label": self.store.label(o, ("frames",)),
                        }
                    )

        self._inferred_types = new_inferred_map
        return inferred_list

    def get_inferred_classes(self, instance_uri: URIRef) -> list[URIRef]:
        return sorted(self._inferred_types.get(instance_uri, set()), key=str)

    # ------------------------------------------------------------------
    # Валидация pySHACL
    # ------------------------------------------------------------------
    def validate_shacl(self, candidate_graph: Graph | None = None) -> dict[str, Any]:
        """Проверяет граф фреймов по формам SHACL из kb/shacl.ttl."""
        data_g = candidate_graph if candidate_graph is not None else self.graph
        conforms, results_graph, results_text = pyshacl.validate(
            data_graph=data_g,
            shacl_graph=self.shacl_graph,
            inference="rdfs",
            abort_on_first=False,
        )
        violations: list[dict[str, str]] = []
        if not conforms:
            for res in results_graph.subjects(RDF.type, SH.ValidationResult):
                focus = results_graph.value(res, SH.focusNode)
                path = results_graph.value(res, SH.resultPath)
                msg = results_graph.value(res, SH.resultMessage)
                violations.append(
                    {
                        "focus_node": self.store.qname(focus) if focus else "",
                        "path": self.store.qname(path) if path else "",
                        "message": str(msg) if msg else "Нарушение ограничения SHACL",
                    }
                )
        return {
            "conforms": bool(conforms),
            "violations": violations,
            "report_text": results_text,
        }

    # ------------------------------------------------------------------
    # Иерархия классов (AKO / rdfs:subClassOf) и список фреймов
    # ------------------------------------------------------------------
    def get_class_ancestors(self, class_uri: URIRef) -> list[URIRef]:
        """Возвращает цепочку предков класса по rdfs:subClassOf от ближайшего к корню."""
        ancestors: list[URIRef] = []
        visited: set[URIRef] = {class_uri}
        queue: deque[URIRef] = deque([class_uri])
        while queue:
            curr = queue.popleft()
            for parent in self.graph.objects(curr, RDFS.subClassOf):
                if isinstance(parent, URIRef) and parent not in visited:
                    visited.add(parent)
                    ancestors.append(parent)
                    queue.append(parent)
        return ancestors

    def list_classes(self) -> list[dict[str, Any]]:
        classes = []
        for c_uri in sorted(self.graph.subjects(RDF.type, OWL.Class), key=str):
            parents = [self.store.qname(p) for p in self.graph.objects(c_uri, RDFS.subClassOf) if isinstance(p, URIRef)]
            maps_to = self.graph.value(c_uri, self.EX.mapsToConcept)
            classes.append(
                {
                    "uri": str(c_uri),
                    "qname": self.store.qname(c_uri),
                    "label": self.store.label(c_uri, ("frames",)),
                    "parents": parents,
                    "frame_kind": str(self.graph.value(c_uri, self.EX.frameKind) or "prototype_object"),
                    "maps_to_concept": self.store.qname(maps_to) if isinstance(maps_to, URIRef) else "",
                    "created_at": str(self.graph.value(c_uri, self.EX.createdAt) or ""),
                    "modified_by": str(self.graph.value(c_uri, self.EX.modifiedBy) or ""),
                }
            )
        return classes

    def list_instances(self, class_id: str | None = None, include_inferred: bool = True) -> list[dict[str, Any]]:
        classes = set(self.graph.subjects(RDF.type, OWL.Class))
        target_class = self.store.uri(class_id) if class_id else None

        instances_set: set[URIRef] = set()
        for s, _, o in self.graph.triples((None, RDF.type, None)):
            if isinstance(s, URIRef) and o in classes and s not in classes:
                instances_set.add(s)

        result = []
        for inst in sorted(instances_set, key=str):
            direct_types = [o for o in self.graph.objects(inst, RDF.type) if o in classes]
            inferred_types = self.get_inferred_classes(inst)
            all_types = set(direct_types) | (set(inferred_types) if include_inferred else set())
            if target_class is not None and target_class not in all_types:
                continue
            maps_to = self.graph.value(inst, self.EX.mapsToConcept)
            result.append(
                {
                    "uri": str(inst),
                    "qname": self.store.qname(inst),
                    "label": self.store.label(inst, ("frames",)),
                    "direct_classes": [self.store.qname(t) for t in direct_types],
                    "inferred_classes": [self.store.qname(t) for t in inferred_types],
                    "maps_to_concept": self.store.qname(maps_to) if isinstance(maps_to, URIRef) else "",
                    "created_at": str(self.graph.value(inst, self.EX.createdAt) or ""),
                    "modified_by": str(self.graph.value(inst, self.EX.modifiedBy) or ""),
                }
            )
        return result

    def list_slots(self) -> list[dict[str, Any]]:
        slots = []
        prop_uris = set(self.graph.subjects(RDF.type, OWL.DatatypeProperty)) | set(
            self.graph.subjects(RDF.type, OWL.ObjectProperty)
        )
        for p_uri in sorted(prop_uris, key=str):
            is_obj = (p_uri, RDF.type, OWL.ObjectProperty) in self.graph
            dom = self.graph.value(p_uri, RDFS.domain)
            rng = self.graph.value(p_uri, RDFS.range)
            slots.append(
                {
                    "uri": str(p_uri),
                    "qname": self.store.qname(p_uri),
                    "label": self.store.label(p_uri, ("frames",)),
                    "kind": "object" if is_obj else "datatype",
                    "domain": self.store.qname(dom) if isinstance(dom, URIRef) else "",
                    "range": self.store.qname(rng) if isinstance(rng, URIRef) else "",
                    "inheritance": str(self.graph.value(p_uri, self.EX.inheritance) or "U"),
                    "default_value": self.graph.value(p_uri, self.EX.defaultValue),
                    "on_added": str(self.graph.value(p_uri, self.EX.onAdded) or ""),
                    "on_removed": str(self.graph.value(p_uri, self.EX.onRemoved) or ""),
                    "if_needed": str(self.graph.value(p_uri, self.EX.ifNeeded) or ""),
                    "attached_procedure": str(self.graph.value(p_uri, self.EX.attachedProcedure) or ""),
                }
            )
        return slots

    # ------------------------------------------------------------------
    # Схема слотов класса (для генерации формы с учётом SHACL)
    # ------------------------------------------------------------------
    def get_class_slots_schema(self, class_id: str | URIRef) -> list[dict[str, Any]]:
        c_uri = self.store.uri(class_id)
        chain = [c_uri] + self.get_class_ancestors(c_uri)
        chain_set = set(chain)

        # Собираем SHACL-ограничения для всех классов в цепочке
        shacl_constraints: dict[URIRef, dict[str, Any]] = {}
        for shape in self.shacl_graph.subjects(RDF.type, SH.NodeShape):
            target_cls = self.shacl_graph.value(shape, SH.targetClass)
            if target_cls in chain_set:
                for prop_node in self.shacl_graph.objects(shape, SH.property):
                    path = self.shacl_graph.value(prop_node, SH.path)
                    if isinstance(path, URIRef):
                        info = shacl_constraints.setdefault(path, {})
                        for key, pred in (
                            ("min_count", SH.minCount),
                            ("min_inclusive", SH.minInclusive),
                            ("max_inclusive", SH.maxInclusive),
                            ("datatype", SH.datatype),
                            ("sh_class", SH["class"]),
                            ("message", SH.message),
                        ):
                            val = self.shacl_graph.value(prop_node, pred)
                            if val is not None:
                                info[key] = val.toPython() if isinstance(val, Literal) else self.store.qname(val)

        schema: list[dict[str, Any]] = []
        for slot in self.list_slots():
            dom_uri = self.store.uri(slot["domain"]) if slot["domain"] else None
            if dom_uri in chain_set:
                p_uri = URIRef(slot["uri"])
                c_info = shacl_constraints.get(p_uri, {})
                schema.append(
                    {
                        **slot,
                        "required": int(c_info.get("min_count", 0)) >= 1,
                        "min_inclusive": c_info.get("min_inclusive"),
                        "max_inclusive": c_info.get("max_inclusive"),
                        "shacl_class": c_info.get("sh_class"),
                        "shacl_message": c_info.get("message", ""),
                    }
                )
        return schema

    # ------------------------------------------------------------------
    # Карточка фрейма с собственным наследованием U/S/R/O и демоном IF-NEEDED
    # ------------------------------------------------------------------
    def get_frame_card(self, frame_id: str | URIRef, trigger_if_needed: bool = True) -> dict[str, Any]:
        f_uri = self.store.uri(frame_id)
        is_class = (f_uri, RDF.type, OWL.Class) in self.graph
        classes = set(self.graph.subjects(RDF.type, OWL.Class))

        direct_classes = (
            [p for p in self.graph.objects(f_uri, RDFS.subClassOf) if p in classes]
            if is_class
            else [t for t in self.graph.objects(f_uri, RDF.type) if t in classes]
        )
        inferred_classes = [] if is_class else self.get_inferred_classes(f_uri)

        # Цепочка классов от ближайшего к корню
        class_chain: list[URIRef] = []
        seen_c: set[URIRef] = set()
        for c in ([f_uri] if is_class else direct_classes):
            if c not in seen_c:
                seen_c.add(c)
                class_chain.append(c)
            for anc in self.get_class_ancestors(c):
                if anc not in seen_c:
                    seen_c.add(anc)
                    class_chain.append(anc)

        chain_set = set(class_chain)
        triggered_demons: list[dict[str, str]] = []
        rows: list[dict[str, Any]] = []

        for slot in self.list_slots():
            p_uri = URIRef(slot["uri"])
            dom_uri = self.store.uri(slot["domain"]) if slot["domain"] else None
            own_vals = list(self.graph.objects(f_uri, p_uri))
            if not own_vals and dom_uri not in chain_set:
                continue

            inh_mode = slot["inheritance"]  # U / S / R / O
            source = "empty"
            inherited_from = ""
            raw_val: Any = None

            if own_vals:
                raw_val = own_vals[0]
                source = "own"
            elif not is_class and slot["if_needed"] and trigger_if_needed:
                proc_name = slot["attached_procedure"] or slot["if_needed"]
                proc = ATTACHED_PROCEDURES.get(proc_name)
                if proc is not None:
                    computed = proc(self.store, f_uri)
                    if computed is not None:
                        self.graph.add((f_uri, p_uri, computed))
                        self.store.save("frames")
                        raw_val = computed
                        source = "computed_if_needed"
                        triggered_demons.append(
                            {
                                "demon": "IF-NEEDED",
                                "procedure": proc_name,
                                "slot": slot["qname"],
                                "value": str(computed),
                            }
                        )
            if raw_val is None and inh_mode in ("S", "R", "O"):
                # Ищем значение у ближайшего предка (сначала свойство у класса-предка, затем ex:defaultValue слота)
                for anc in class_chain:
                    if anc == f_uri:
                        continue
                    anc_val = self.graph.value(anc, p_uri)
                    if anc_val is not None:
                        raw_val = anc_val
                        source = "inherited"
                        inherited_from = f"{self.store.label(anc, ('frames',))} ({self.store.qname(anc)})"
                        break
                if raw_val is None and slot["default_value"] is not None:
                    raw_val = slot["default_value"]
                    source = "inherited"
                    if dom_uri is not None:
                        inherited_from = f"{self.store.label(dom_uri, ('frames',))} ({self.store.qname(dom_uri)})"

            if isinstance(raw_val, URIRef):
                val_display = f"{self.store.label(raw_val, ('frames',))} ({self.store.qname(raw_val)})"
                val_raw = self.store.qname(raw_val)
            elif isinstance(raw_val, Literal):
                val_display = str(raw_val)
                val_raw = raw_val.toPython()
            else:
                val_display = "—"
                val_raw = None

            demon_tags = []
            if slot["on_added"]:
                demon_tags.append(f"IF-ADDED ({slot['on_added']})")
            if slot["on_removed"]:
                demon_tags.append(f"IF-REMOVED ({slot['on_removed']})")
            if slot["if_needed"]:
                demon_tags.append(f"IF-NEEDED ({slot['if_needed']})")

            rows.append(
                {
                    "slot": slot["qname"],
                    "slot_label": slot["label"],
                    "value": val_raw,
                    "value_display": val_display,
                    "kind": slot["kind"],
                    "range": slot["range"],
                    "inheritance": inh_mode,
                    "source": source,
                    "inherited_from": inherited_from,
                    "demons": ", ".join(demon_tags) if demon_tags else "—",
                    "attached_procedure": slot["attached_procedure"],
                }
            )

        maps_to = self.graph.value(f_uri, self.EX.mapsToConcept)
        return {
            "uri": str(f_uri),
            "qname": self.store.qname(f_uri),
            "label": self.store.label(f_uri, ("frames",)),
            "is_class": is_class,
            "frame_kind": str(self.graph.value(f_uri, self.EX.frameKind) or ("prototype" if is_class else "instance")),
            "direct_classes": [
                {"qname": self.store.qname(c), "label": self.store.label(c, ("frames",))} for c in direct_classes
            ],
            "inferred_classes": [
                {"qname": self.store.qname(c), "label": self.store.label(c, ("frames",))} for c in inferred_classes
            ],
            "maps_to_concept": self.store.qname(maps_to) if isinstance(maps_to, URIRef) else "",
            "created_at": str(self.graph.value(f_uri, self.EX.createdAt) or ""),
            "modified_by": str(self.graph.value(f_uri, self.EX.modifiedBy) or ""),
            "user_origin": str(self.graph.value(f_uri, self.EX.userOrigin) or ""),
            "slots": rows,
            "triggered_demons": triggered_demons,
        }

    # ------------------------------------------------------------------
    # Преобразование значения слота в RDF-терм
    # ------------------------------------------------------------------
    def _coerce_slot_value(self, slot_uri: URIRef, value: Any) -> URIRef | Literal:
        is_obj = (slot_uri, RDF.type, OWL.ObjectProperty) in self.graph
        if is_obj:
            return self.store.uri(str(value))
        rng = self.graph.value(slot_uri, RDFS.range)
        if rng == XSD.integer:
            return Literal(int(value), datatype=XSD.integer)
        if rng == XSD.decimal:
            return Literal(Decimal(str(value)), datatype=XSD.decimal)
        if rng == XSD.boolean:
            b = value if isinstance(value, bool) else str(value).lower() in ("true", "1", "yes", "да")
            return Literal(b, datatype=XSD.boolean)
        return Literal(str(value), datatype=XSD.string)

    # ------------------------------------------------------------------
    # Демон IF-ADDED
    # ------------------------------------------------------------------
    def _fire_if_added(self, instance_uri: URIRef, slot_uri: URIRef) -> tuple[list[dict[str, str]], bool]:
        """Запускает демон IF-ADDED для записанного слота. Возвращает (лог_демонов, нужно_ли_перезапустить_вывод)."""
        demon_name = self.graph.value(slot_uri, self.EX.onAdded)
        if not demon_name:
            return [], False
        name = str(demon_name)
        events: list[dict[str, str]] = []
        need_inference = False

        if name == "recalculate_completion_rate":
            computed = proc_compute_completion_rate(self.store, instance_uri)
            if computed is not None:
                self.graph.remove((instance_uri, self.EX.completionRate, None))
                self.graph.add((instance_uri, self.EX.completionRate, computed))
                events.append(
                    {
                        "demon": "IF-ADDED",
                        "handler": name,
                        "slot": self.store.qname(slot_uri),
                        "effect": f"Пересчитан слот ex:completionRate = {computed}%",
                    }
                )
            need_inference = True
        elif name == "run_inference":
            events.append(
                {
                    "demon": "IF-ADDED",
                    "handler": name,
                    "slot": self.store.qname(slot_uri),
                    "effect": "Инициирован повторный прямой вывод продукционных правил",
                }
            )
            need_inference = True
        else:
            events.append(
                {
                    "demon": "IF-ADDED",
                    "handler": name,
                    "slot": self.store.qname(slot_uri),
                    "effect": f"Выполнен обработчик {name}",
                }
            )
        return events, need_inference

    # ------------------------------------------------------------------
    # Мутации фреймов (с откатом при нарушении SHACL)
    # ------------------------------------------------------------------
    def add_prototype(
        self,
        class_id: str,
        label: str,
        parent_id: str | None = None,
        frame_kind: str = "prototype_object",
        maps_to_concept: str | None = None,
        default_slots: dict[str, Any] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        c_uri = self.store.uri(class_id)
        if (c_uri, RDF.type, OWL.Class) in self.graph:
            raise ValueError(f"Фрейм-прототип {self.store.qname(c_uri)} уже существует.")

        snap = self.store.snapshot("frames")
        ts = datetime.now(timezone.utc).isoformat()
        self.graph.add((c_uri, RDF.type, OWL.Class))
        self.graph.add((c_uri, RDFS.label, Literal(label, lang="ru")))
        self.graph.add((c_uri, self.EX.frameKind, Literal(frame_kind)))
        self.graph.add((c_uri, self.EX.createdAt, Literal(ts, datatype=XSD.dateTime)))
        self.graph.add((c_uri, self.EX.modifiedBy, Literal(actor)))

        if parent_id:
            p_uri = self.store.uri(parent_id)
            self.graph.add((c_uri, RDFS.subClassOf, p_uri))
        if maps_to_concept:
            sn_uri = self.store.SN[maps_to_concept.split(":")[-1]] if ":" not in maps_to_concept else self.store.uri(maps_to_concept)
            self.graph.add((c_uri, self.EX.mapsToConcept, sn_uri))
        for slot_key, val in (default_slots or {}).items():
            s_uri = self.store.uri(slot_key)
            self.graph.add((c_uri, s_uri, self._coerce_slot_value(s_uri, val)))

        shacl_res = self.validate_shacl()
        if not shacl_res["conforms"]:
            self.store.restore("frames", snap)
            return {"ok": False, "shacl": shacl_res, "inferred": [], "demons": []}

        inferred = self.run_reasoner()
        self.store.save("frames")
        return {"ok": True, "qname": self.store.qname(c_uri), "shacl": shacl_res, "inferred": inferred, "demons": []}

    def insert_prototype_in_hierarchy(
        self,
        class_id: str,
        label: str,
        parent_id: str,
        child_ids: list[str],
        frame_kind: str = "prototype_object",
        maps_to_concept: str | None = None,
        default_slots: dict[str, Any] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        """Случай 3 раздела 7: вставка фрейма-прототипа в середину иерархии AKO."""
        snap = self.store.snapshot("frames")
        c_uri = self.store.uri(class_id)
        p_uri = self.store.uri(parent_id)
        ts = datetime.now(timezone.utc).isoformat()

        self.graph.add((c_uri, RDF.type, OWL.Class))
        self.graph.add((c_uri, RDFS.label, Literal(label, lang="ru")))
        self.graph.add((c_uri, RDFS.subClassOf, p_uri))
        self.graph.add((c_uri, self.EX.frameKind, Literal(frame_kind)))
        self.graph.add((c_uri, self.EX.createdAt, Literal(ts, datatype=XSD.dateTime)))
        self.graph.add((c_uri, self.EX.modifiedBy, Literal(actor)))
        if maps_to_concept:
            sn_uri = self.store.SN[maps_to_concept.split(":")[-1]] if ":" not in maps_to_concept else self.store.uri(maps_to_concept)
            self.graph.add((c_uri, self.EX.mapsToConcept, sn_uri))
        for slot_key, val in (default_slots or {}).items():
            s_uri = self.store.uri(slot_key)
            self.graph.add((c_uri, s_uri, self._coerce_slot_value(s_uri, val)))

        reparented: list[str] = []
        for ch_id in child_ids:
            ch_uri = self.store.uri(ch_id)
            self.graph.remove((ch_uri, RDFS.subClassOf, p_uri))
            self.graph.add((ch_uri, RDFS.subClassOf, c_uri))
            self.graph.set((ch_uri, self.EX.modifiedBy, Literal(actor)))
            reparented.append(self.store.qname(ch_uri))

        shacl_res = self.validate_shacl()
        if not shacl_res["conforms"]:
            self.store.restore("frames", snap)
            return {"ok": False, "shacl": shacl_res, "inferred": [], "reparented": []}

        inferred = self.run_reasoner()
        self.store.save("frames")
        return {
            "ok": True,
            "qname": self.store.qname(c_uri),
            "reparented": reparented,
            "shacl": shacl_res,
            "inferred": inferred,
        }

    def add_instance(
        self,
        instance_id: str,
        class_id: str,
        label: str,
        slot_values: dict[str, Any],
        maps_to_concept: str | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        inst_uri = self.store.uri(instance_id)
        cls_uri = self.store.uri(class_id)
        if (cls_uri, RDF.type, OWL.Class) not in self.graph:
            raise ValueError(f"Класс-прототип {class_id} не найден.")

        snap = self.store.snapshot("frames")
        ts = datetime.now(timezone.utc).isoformat()
        self.graph.add((inst_uri, RDF.type, cls_uri))
        self.graph.add((inst_uri, RDFS.label, Literal(label, lang="ru")))
        self.graph.add((inst_uri, self.EX.createdAt, Literal(ts, datatype=XSD.dateTime)))
        self.graph.add((inst_uri, self.EX.modifiedBy, Literal(actor)))
        if maps_to_concept:
            sn_uri = self.store.SN[maps_to_concept.split(":")[-1]] if ":" not in maps_to_concept else self.store.uri(maps_to_concept)
            self.graph.add((inst_uri, self.EX.mapsToConcept, sn_uri))

        written_slots: list[URIRef] = []
        for slot_key, val in slot_values.items():
            if val is None or val == "":
                continue
            s_uri = self.store.uri(slot_key)
            self.graph.add((inst_uri, s_uri, self._coerce_slot_value(s_uri, val)))
            written_slots.append(s_uri)

        shacl_res = self.validate_shacl()
        if not shacl_res["conforms"]:
            self.store.restore("frames", snap)
            return {"ok": False, "shacl": shacl_res, "inferred": [], "demons": [], "need_inference": False}

        inferred = self.run_reasoner()
        demons: list[dict[str, str]] = []
        need_inference = False
        for s_uri in written_slots:
            d_events, need_inf = self._fire_if_added(inst_uri, s_uri)
            demons.extend(d_events)
            need_inference = need_inference or need_inf

        self.store.save("frames")
        return {
            "ok": True,
            "qname": self.store.qname(inst_uri),
            "shacl": shacl_res,
            "inferred": inferred,
            "demons": demons,
            "need_inference": need_inference,
        }

    def update_slot(
        self,
        instance_id: str,
        slot_id: str,
        value: Any,
        actor: str = "user",
    ) -> dict[str, Any]:
        inst_uri = self.store.uri(instance_id)
        slot_uri = self.store.uri(slot_id)
        snap = self.store.snapshot("frames")

        self.graph.remove((inst_uri, slot_uri, None))
        if value is not None and value != "":
            self.graph.add((inst_uri, slot_uri, self._coerce_slot_value(slot_uri, value)))
        self.graph.set((inst_uri, self.EX.modifiedBy, Literal(actor)))

        shacl_res = self.validate_shacl()
        if not shacl_res["conforms"]:
            self.store.restore("frames", snap)
            return {"ok": False, "shacl": shacl_res, "demons": [], "need_inference": False}

        demons, need_inference = self._fire_if_added(inst_uri, slot_uri)
        self.run_reasoner()
        self.store.save("frames")
        return {
            "ok": True,
            "qname": self.store.qname(inst_uri),
            "slot": self.store.qname(slot_uri),
            "shacl": shacl_res,
            "demons": demons,
            "need_inference": need_inference,
        }

    def find_dangling_references(self, frame_id: str | URIRef) -> list[dict[str, str]]:
        """Демон IF-REMOVED: ищет все входящие ссылки на удаляемый фрейм."""
        f_uri = self.store.uri(frame_id)
        refs: list[dict[str, str]] = []
        for s, p, _ in self.graph.triples((None, None, f_uri)):
            if s != f_uri:
                on_rem = str(self.graph.value(p, self.EX.onRemoved) or "")
                refs.append(
                    {
                        "source": self.store.qname(s),
                        "source_label": self.store.label(s, ("frames",)),
                        "predicate": self.store.qname(p),
                        "predicate_label": self.store.label(p, ("frames",)),
                        "demon": on_rem or "IF-REMOVED",
                    }
                )
        return refs

    def delete_frame(self, frame_id: str, cascade: bool = False, actor: str = "user") -> dict[str, Any]:
        """Случай 5 раздела 7: удаление сущности с демоном IF-REMOVED и отказом/каскадом."""
        f_uri = self.store.uri(frame_id)
        dangling = self.find_dangling_references(f_uri)
        if dangling and not cascade:
            return {
                "ok": False,
                "blocked_by_if_removed": True,
                "dangling_references": dangling,
                "demons": [
                    {
                        "demon": "IF-REMOVED",
                        "handler": "check_dependent_runs",
                        "effect": f"Найдено {len(dangling)} зависимых ссылок; удаление отклонено (требуется отмена или каскадное удаление)",
                    }
                ],
            }

        snap = self.store.snapshot("frames")
        removed_refs = 0
        if dangling and cascade:
            for s, p, _ in list(self.graph.triples((None, None, f_uri))):
                self.graph.remove((s, p, f_uri))
                removed_refs += 1
        self.graph.remove((f_uri, None, None))
        self.run_reasoner()
        self.store.save("frames")

        return {
            "ok": True,
            "blocked_by_if_removed": False,
            "dangling_references": dangling,
            "removed_references_count": removed_refs,
            "demons": [
                {
                    "demon": "IF-REMOVED",
                    "handler": "check_dependent_runs",
                    "effect": f"Каскадно удалено ссылок: {removed_refs}, фрейм {self.store.qname(f_uri)} удалён"
                    if cascade and dangling
                    else f"Висячих ссылок не обнаружено, фрейм {self.store.qname(f_uri)} удалён",
                }
            ],
        }

    # ------------------------------------------------------------------
    # SPARQL-запросы к фреймам и граф сети фреймов
    # ------------------------------------------------------------------
    def run_sparql(self, query_str: str) -> dict[str, Any]:
        prefix_block = (
            f"PREFIX ex: <{self.EX}>\n"
            f"PREFIX sn: <{self.SN}>\n"
            f"PREFIX rdf: <{RDF}>\n"
            f"PREFIX rdfs: <{RDFS}>\n"
            f"PREFIX owl: <{OWL}>\n"
        )
        full_query = query_str if "PREFIX ex:" in query_str else f"{prefix_block}\n{query_str}"
        res = self.graph.query(full_query)
        columns = [str(v) for v in res.vars] if res.vars else []
        rows = []
        for row in res:
            row_dict = {}
            for col, val in zip(columns, row):
                if isinstance(val, URIRef):
                    row_dict[col] = f"{self.store.label(val, ('frames',))} ({self.store.qname(val)})"
                else:
                    row_dict[col] = str(val) if val is not None else ""
            rows.append(row_dict)
        return {"columns": columns, "rows": rows, "count": len(rows)}

    def get_frame_graph(self) -> dict[str, Any]:
        """Возвращает узлы и рёбра сети фреймов (rdfs:subClassOf, rdf:type, owl:ObjectProperty)."""
        classes = set(self.graph.subjects(RDF.type, OWL.Class))
        obj_props = set(self.graph.subjects(RDF.type, OWL.ObjectProperty))
        nodes: dict[str, dict[str, str]] = {}
        edges: list[dict[str, str]] = []

        for c in sorted(classes, key=str):
            qn = self.store.qname(c)
            nodes[qn] = {
                "id": qn,
                "label": self.store.label(c, ("frames",)),
                "kind": str(self.graph.value(c, self.EX.frameKind) or "class"),
            }
            for p in self.graph.objects(c, RDFS.subClassOf):
                if p in classes:
                    edges.append({"source": qn, "target": self.store.qname(p), "label": "AKO (subClassOf)", "kind": "ako"})

        for inst in self.list_instances():
            qn = inst["qname"]
            nodes[qn] = {"id": qn, "label": inst["label"], "kind": "instance"}
            for dc in inst["direct_classes"]:
                edges.append({"source": qn, "target": dc, "label": "rdf:type", "kind": "type"})

        for s, p, o in self.graph:
            if p in obj_props and isinstance(s, URIRef) and isinstance(o, URIRef):
                sq, oq = self.store.qname(s), self.store.qname(o)
                if sq in nodes and oq in nodes:
                    edges.append({"source": sq, "target": oq, "label": self.store.label(p, ("frames",)), "kind": "slot"})

        return {"nodes": list(nodes.values()), "edges": edges}

    # ------------------------------------------------------------------
    # Поиск расхождений между семантической сетью, фреймами и правилами
    # ------------------------------------------------------------------
    def find_discrepancies(self) -> dict[str, list[dict[str, str]]]:
        sn_g = self.store.get_graph("semantic_net")
        rules_g = self.store.get_graph("rules")
        sn_concepts = set(sn_g.subjects(RDF.type, self.SN.Concept))

        frames_without_concept: list[dict[str, str]] = []
        linked_concepts: set[URIRef] = set()
        for c in sorted(self.graph.subjects(RDF.type, OWL.Class), key=str):
            m = self.graph.value(c, self.EX.mapsToConcept)
            if not isinstance(m, URIRef) or m not in sn_concepts:
                frames_without_concept.append({"frame": self.store.qname(c), "label": self.store.label(c, ("frames",))})
            else:
                linked_concepts.add(m)

        rules_without_source: list[dict[str, str]] = []
        for r in sorted(rules_g.subjects(RDF.type, self.EX.Rule), key=str):
            src = rules_g.value(r, self.EX.source)
            if not isinstance(src, URIRef) or src not in sn_concepts:
                rules_without_source.append({"rule": self.store.qname(r), "label": self.store.label(r, ("rules",))})

        concepts_without_frame: list[dict[str, str]] = []
        target_groups = {self.SN.GroupRole, self.SN.GroupPhysicalObject, self.SN.GroupSystemModule}
        for c in sorted(sn_concepts, key=str):
            grp = sn_g.value(c, self.SN.inGroup)
            if grp in target_groups and c not in linked_concepts:
                concepts_without_frame.append(
                    {
                        "concept": self.store.qname(c),
                        "label": self.store.label(c, ("semantic_net",)),
                        "group": self.store.label(grp, ("semantic_net",)) if isinstance(grp, URIRef) else "",
                    }
                )

        return {
            "frames_without_concept": frames_without_concept,
            "rules_without_source": rules_without_source,
            "concepts_without_frame": concepts_without_frame,
        }
