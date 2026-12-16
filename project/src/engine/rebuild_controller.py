"""Единый контроллер перестроения базы знаний (6 случаев раздела 7 и 7-шаговый протокол раздела 11)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rdflib import Literal, XSD

from engine.frame_engine import FrameEngine
from engine.inference_engine import InferenceEngine
from engine.kb_store import KBStore
from engine.scenario_runner import ScenarioRunner
from engine.semantic_net import SemanticNetEngine


class RebuildController:
    """Единый фасад движка для UI: 6 случаев перестроения и структурированный diff-отчёт «Что изменилось»."""

    def __init__(self, kb_dir: str | Path) -> None:
        self.store = KBStore(kb_dir)
        self.sn = SemanticNetEngine(self.store)
        self.frames = FrameEngine(self.store)
        self.inference = InferenceEngine(self.store)
        self.scenarios = ScenarioRunner(self.store, self.frames, self.inference)
        self.last_report: dict[str, Any] | None = None
        # Первичный прямой вывод при загрузке для заполнения провенанса (без перезаписи kb/*.ttl)
        self.inference.forward_chain(reset_previous=True, save=False)

    def _diff_triples(self, before: set[tuple], after: set[tuple]) -> tuple[list[str], list[str]]:
        added = [self.store.format_triple(t) for t in sorted(after - before, key=str)]
        removed = [self.store.format_triple(t) for t in sorted(before - after, key=str)]
        return added, removed

    def _make_report(
        self,
        *,
        ok: bool,
        action: str,
        message: str,
        added_triples: list[str] | None = None,
        removed_triples: list[str] | None = None,
        shacl: dict[str, Any] | None = None,
        reasoner: list[dict[str, str]] | None = None,
        demons: list[dict[str, str]] | None = None,
        inference: dict[str, Any] | None = None,
        scenario_transition: dict[str, Any] | None = None,
        suggest_frame: dict[str, str] | None = None,
        dangling_references: list[dict[str, str]] | None = None,
        conflicts: list[dict[str, Any]] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        added = added_triples or []
        removed = removed_triples or []
        audit_event = None
        if ok:
            audit_event = self.store.log_audit(
                action=action,
                summary=message,
                actor=actor,
                added_count=len(added),
                removed_count=len(removed),
            )
        report = {
            "ok": ok,
            "action": action,
            "message": message,
            "added_triples": added,
            "removed_triples": removed,
            "shacl": shacl or {"conforms": True, "violations": []},
            "reasoner": reasoner or [],
            "demons": demons or [],
            "inference": inference or {"added_conclusions": [], "removed_conclusions": [], "fired_rules": [], "conflicts": []},
            "scenario_transition": scenario_transition,
            "suggest_frame": suggest_frame,
            "dangling_references": dangling_references or [],
            "rule_conflicts": conflicts or [],
            "audit_event": audit_event,
        }
        self.last_report = report
        return report

    # ------------------------------------------------------------------
    # Случай 1: Добавлены вершина и связь в семантической сети
    # ------------------------------------------------------------------
    def add_concept_and_relations(
        self,
        concept_id: str,
        label: str,
        group_id: str,
        comment: str = "",
        properties: list[str] | None = None,
        relations: list[tuple[str, str]] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        before = self.store.snapshot("semantic_net")
        try:
            self.sn.add_concept(concept_id, label, group_id, comment=comment, properties=properties)
            c_uri = self.sn._sn_uri(concept_id)
            self.store.get_graph("semantic_net").add((c_uri, self.store.EX.userOrigin, Literal("manual")))
            self.store.save("semantic_net")
            for rel_id, target_id in relations or []:
                self.sn.add_relation(concept_id, rel_id, target_id)
        except ValueError as exc:
            self.store.restore("semantic_net", before)
            return self._make_report(
                ok=False,
                action="add_concept",
                message=f"Отклонено проверкой словаря отношений: {exc}",
            )

        after = self.store.snapshot("semantic_net")
        added, removed = self._diff_triples(before, after)
        return self._make_report(
            ok=True,
            action="add_concept",
            message=f"Добавлено понятие «{label}» ({concept_id}) и проверено по словарю отношений.",
            added_triples=added,
            removed_triples=removed,
            suggest_frame={
                "concept_id": self.store.qname(self.sn._sn_uri(concept_id)),
                "suggested_frame_id": f"ex:{concept_id.split(':')[-1]}",
                "suggested_label": label,
            },
            actor=actor,
        )

    def add_semantic_relation(self, source_id: str, relation_id: str, target_id: str, actor: str = "user") -> dict[str, Any]:
        before = self.store.snapshot("semantic_net")
        try:
            self.sn.add_relation(source_id, relation_id, target_id)
        except ValueError as exc:
            self.store.restore("semantic_net", before)
            return self._make_report(ok=False, action="add_relation", message=str(exc))
        after = self.store.snapshot("semantic_net")
        added, removed = self._diff_triples(before, after)
        return self._make_report(
            ok=True,
            action="add_relation",
            message=f"Добавлена связь {source_id} —[{relation_id}]→ {target_id}.",
            added_triples=added,
            removed_triples=removed,
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Случай 2: Добавлен фрейм-экземпляр
    # ------------------------------------------------------------------
    def add_frame_instance(
        self,
        instance_id: str,
        class_id: str,
        label: str,
        slot_values: dict[str, Any],
        maps_to_concept: str | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        before = self.store.snapshot("frames")
        res = self.frames.add_instance(
            instance_id=instance_id,
            class_id=class_id,
            label=label,
            slot_values=slot_values,
            maps_to_concept=maps_to_concept,
            actor=actor,
        )
        if not res["ok"]:
            msgs = "; ".join(v["message"] for v in res["shacl"]["violations"])
            return self._make_report(
                ok=False,
                action="add_instance",
                message=f"Нарушение SHACL (изменение не сохранено): {msgs}",
                shacl=res["shacl"],
            )

        inst_uri = self.store.uri(res["qname"])
        self.store.get_graph("frames").add((inst_uri, self.store.EX.userOrigin, Literal("manual")))
        self.store.save("frames")

        inf_res = self.inference.forward_chain(reset_previous=True)
        sc_tr = self.scenarios.recalculate_branching()
        after = self.store.snapshot("frames")
        added, removed = self._diff_triples(before, after)
        inst_inferred = [item for item in res["inferred"] if item["instance"] == res["qname"]]

        return self._make_report(
            ok=True,
            action="add_instance",
            message=f"Добавлен экземпляр «{label}» ({res['qname']}), SHACL пройден, вывод пересчитан.",
            added_triples=added,
            removed_triples=removed,
            shacl=res["shacl"],
            reasoner=inst_inferred,
            demons=res["demons"],
            inference=inf_res,
            scenario_transition=sc_tr,
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Случай 3: Вставлен фрейм-прототип в середину иерархии AKO
    # ------------------------------------------------------------------
    def insert_frame_prototype(
        self,
        class_id: str,
        label: str,
        parent_id: str,
        child_ids: list[str] | None = None,
        frame_kind: str = "prototype_object",
        maps_to_concept: str | None = None,
        default_slots: dict[str, Any] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        before = self.store.snapshot("frames")
        if child_ids:
            res = self.frames.insert_prototype_in_hierarchy(
                class_id=class_id,
                label=label,
                parent_id=parent_id,
                child_ids=child_ids,
                frame_kind=frame_kind,
                maps_to_concept=maps_to_concept,
                default_slots=default_slots,
                actor=actor,
            )
        else:
            res = self.frames.add_prototype(
                class_id=class_id,
                label=label,
                parent_id=parent_id,
                frame_kind=frame_kind,
                maps_to_concept=maps_to_concept,
                default_slots=default_slots,
                actor=actor,
            )

        if not res["ok"]:
            msgs = "; ".join(v["message"] for v in res["shacl"]["violations"])
            return self._make_report(
                ok=False,
                action="insert_prototype",
                message=f"Нарушение SHACL: {msgs}",
                shacl=res["shacl"],
            )

        cls_uri = self.store.uri(res["qname"])
        self.store.get_graph("frames").add((cls_uri, self.store.EX.userOrigin, Literal("manual")))
        self.store.save("frames")

        inf_res = self.inference.forward_chain(reset_previous=True)
        after = self.store.snapshot("frames")
        added, removed = self._diff_triples(before, after)
        reparented = res.get("reparented", [])
        msg = (
            f"Прототип «{label}» ({res['qname']}) вставлен в иерархию AKO под {parent_id}; "
            f"переподчинены потомки: {', '.join(reparented) if reparented else 'нет'}."
        )
        return self._make_report(
            ok=True,
            action="insert_prototype",
            message=msg,
            added_triples=added,
            removed_triples=removed,
            shacl=res["shacl"],
            reasoner=res["inferred"][:20],
            inference=inf_res,
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Случай 4: Изменено значение слота
    # ------------------------------------------------------------------
    def update_frame_slot(
        self,
        instance_id: str,
        slot_id: str,
        value: Any,
        actor: str = "user",
    ) -> dict[str, Any]:
        before = self.store.snapshot("frames")
        res = self.frames.update_slot(instance_id, slot_id, value, actor=actor)
        if not res["ok"]:
            msgs = "; ".join(v["message"] for v in res["shacl"]["violations"])
            return self._make_report(
                ok=False,
                action="update_slot",
                message=f"Нарушение SHACL (значение не сохранено): {msgs}",
                shacl=res["shacl"],
            )

        inst_uri = self.store.uri(res["qname"])
        self.store.get_graph("frames").add((inst_uri, self.store.EX.userOrigin, Literal("manual")))
        self.store.save("frames")

        inf_res = self.inference.forward_chain(reset_previous=True)
        sc_tr = self.scenarios.recalculate_branching()
        after = self.store.snapshot("frames")
        added, removed = self._diff_triples(before, after)

        return self._make_report(
            ok=True,
            action="update_slot",
            message=f"Слот {res['slot']} фрейма {res['qname']} обновлён; SHACL пройден, вывод и сценарий пересчитаны.",
            added_triples=added,
            removed_triples=removed,
            shacl=res["shacl"],
            demons=res["demons"],
            inference=inf_res,
            scenario_transition=sc_tr,
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Случай 5: Удалена сущность (IF-REMOVED, отказ или каскадное удаление)
    # ------------------------------------------------------------------
    def delete_frame(self, frame_id: str, cascade: bool = False, actor: str = "user") -> dict[str, Any]:
        before = self.store.snapshot("frames")
        res = self.frames.delete_frame(frame_id, cascade=cascade, actor=actor)
        if not res["ok"]:
            return self._make_report(
                ok=False,
                action="delete_frame",
                message=f"Демон IF-REMOVED заблокировал удаление {frame_id}: найдено {len(res['dangling_references'])} висячих ссылок.",
                demons=res["demons"],
                dangling_references=res["dangling_references"],
            )

        f_uri = self.store.uri(frame_id)
        self.store.get_graph("audit_log").add((f_uri, self.store.EX.userDeleted, Literal(True, datatype=XSD.boolean)))
        self.store.save("audit_log")

        inf_res = self.inference.forward_chain(reset_previous=True)
        sc_tr = self.scenarios.recalculate_branching()
        after = self.store.snapshot("frames")
        added, removed = self._diff_triples(before, after)

        return self._make_report(
            ok=True,
            action="delete_frame",
            message=f"Фрейм {frame_id} удалён (каскад={cascade}), вывод пересчитан.",
            added_triples=added,
            removed_triples=removed,
            demons=res["demons"],
            dangling_references=res["dangling_references"],
            inference=inf_res,
            scenario_transition=sc_tr,
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Случай 6: Добавлено или изменено продукционное правило
    # ------------------------------------------------------------------
    def add_or_update_rule(
        self,
        rule_id: str,
        title: str,
        scope_id: str,
        precondition: str,
        core_sparql: str,
        post_action: str,
        priority: int,
        source_id: str,
        actor: str = "user",
    ) -> dict[str, Any]:
        before_rules = self.store.snapshot("rules")
        before_frames = self.store.snapshot("frames")
        res = self.inference.add_or_update_rule(
            rule_id=rule_id,
            title=title,
            scope_id=scope_id,
            precondition=precondition,
            core_sparql=core_sparql,
            post_action=post_action,
            priority=priority,
            source_id=source_id,
        )
        if not res["ok"]:
            errs = "; ".join(res["validation"]["errors"])
            return self._make_report(
                ok=False,
                action="add_rule",
                message=f"Ошибка синтаксиса SPARQL Update: {errs}",
            )

        r_uri = self.store.uri(res["qname"])
        self.store.get_graph("rules").add((r_uri, self.store.EX.userOrigin, Literal("manual")))
        self.store.save("rules")

        inf_res = self.inference.forward_chain(reset_previous=True)
        sc_tr = self.scenarios.recalculate_branching()
        after_rules = self.store.snapshot("rules")
        after_frames = self.store.snapshot("frames")
        add_r, rem_r = self._diff_triples(before_rules, after_rules)
        add_f, rem_f = self._diff_triples(before_frames, after_frames)

        return self._make_report(
            ok=True,
            action="add_rule",
            message=f"Правило {rule_id} сохранено (конфликтов по слотам: {len(res['conflicts'])}), вывод пересчитан.",
            added_triples=add_r + add_f,
            removed_triples=rem_r + rem_f,
            inference=inf_res,
            scenario_transition=sc_tr,
            conflicts=res["conflicts"],
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Идемпотентный сброс всех ручных правок к эталонной базе знаний
    # ------------------------------------------------------------------
    def reset_manual_changes(self, actor: str = "user") -> dict[str, Any]:
        """Откатывает все ручные правки к чистому эталонному состоянию kb/*.ttl."""
        before_sn = self.store.snapshot("semantic_net")
        before_fr = self.store.snapshot("frames")
        before_ru = self.store.snapshot("rules")

        restored_files = self.store.restore_baseline()
        self.frames.run_reasoner()
        inf_res = self.inference.forward_chain(reset_previous=True, save=False)
        self.scenarios.reset()

        after_sn = self.store.snapshot("semantic_net")
        after_fr = self.store.snapshot("frames")
        after_ru = self.store.snapshot("rules")

        add_sn, rem_sn = self._diff_triples(before_sn, after_sn)
        add_fr, rem_fr = self._diff_triples(before_fr, after_fr)
        add_ru, rem_ru = self._diff_triples(before_ru, after_ru)

        return self._make_report(
            ok=True,
            action="reset_manual",
            message=f"Ручные правки сброшены, восстановлено эталонных файлов: {len(restored_files)}.",
            added_triples=add_sn + add_fr + add_ru,
            removed_triples=rem_sn + rem_fr + rem_ru,
            inference=inf_res,
            actor=actor,
        )
