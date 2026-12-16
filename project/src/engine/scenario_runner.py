"""Исполнитель фреймов-сценариев: пошаговое прохождение, ветвление по правилам, нетипичная сцена и журнал."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from rdflib import Graph, Literal, RDF, URIRef

from engine.frame_engine import FrameEngine
from engine.inference_engine import InferenceEngine
from engine.kb_store import KBStore


class ScenarioRunner:
    """Пошагово исполняет фрейм-сценарий из kb/scenarios.ttl над выбранным прогоном SimulationRun."""

    def __init__(self, store: KBStore, frame_engine: FrameEngine, inference_engine: InferenceEngine) -> None:
        self.store = store
        self.frame_engine = frame_engine
        self.inference_engine = inference_engine
        self.active_session: dict[str, Any] | None = None

    @property
    def graph(self) -> Graph:
        return self.store.get_graph("scenarios")

    @property
    def EX(self):
        return self.store.EX

    def list_scenarios(self) -> list[dict[str, Any]]:
        scenarios = []
        for s_uri in sorted(self.graph.subjects(RDF.type, self.EX.Scenario), key=str):
            first = self.graph.value(s_uri, self.EX.firstScene)
            scenarios.append(
                {
                    "uri": str(s_uri),
                    "qname": self.store.qname(s_uri),
                    "label": self.store.label(s_uri, ("scenarios",)),
                    "first_scene": self.store.qname(first) if isinstance(first, URIRef) else "",
                }
            )
        return scenarios

    def get_scene_info(self, scene_id: str | URIRef) -> dict[str, Any]:
        s_uri = self.store.uri(scene_id)
        order_lit = self.graph.value(s_uri, self.EX.sceneOrder)
        atyp_lit = self.graph.value(s_uri, self.EX.isAtypical)
        next_sc = self.graph.value(s_uri, self.EX.nextScene)

        transitions = []
        for t_node in self.graph.objects(s_uri, self.EX.transition):
            by_rule = self.graph.value(t_node, self.EX.byRule)
            to_scene = self.graph.value(t_node, self.EX.toScene)
            if isinstance(by_rule, URIRef) and isinstance(to_scene, URIRef):
                rule_meta = self.inference_engine.get_rule(self.store.qname(by_rule))
                transitions.append(
                    {
                        "by_rule": self.store.qname(by_rule),
                        "rule_id": rule_meta["id"] if rule_meta else self.store.qname(by_rule),
                        "rule_priority": rule_meta["priority"] if rule_meta else 0,
                        "to_scene": self.store.qname(to_scene),
                        "to_scene_label": self.store.label(to_scene, ("scenarios",)),
                    }
                )
        transitions.sort(key=lambda item: (-item["rule_priority"], item["rule_id"]))

        return {
            "uri": str(s_uri),
            "qname": self.store.qname(s_uri),
            "label": self.store.label(s_uri, ("scenarios",)),
            "order": int(order_lit.toPython()) if isinstance(order_lit, Literal) else 0,
            "is_atypical": bool(atyp_lit.toPython()) if isinstance(atyp_lit, Literal) else False,
            "precondition": str(self.graph.value(s_uri, self.EX.precondition) or ""),
            "action": str(self.graph.value(s_uri, self.EX.action) or ""),
            "result": str(self.graph.value(s_uri, self.EX.result) or ""),
            "dialog_slot": str(self.graph.value(s_uri, self.EX.dialogSlot) or ""),
            "dialog_prompt": str(self.graph.value(s_uri, self.EX.dialogPrompt) or ""),
            "next_scene": self.store.qname(next_sc) if isinstance(next_sc, URIRef) else "",
            "transitions": transitions,
        }

    def get_scenario_schema(self, scenario_id: str) -> dict[str, Any]:
        sc_uri = self.store.uri(scenario_id)
        scenes = [self.get_scene_info(s) for s in self.graph.subjects(RDF.type, self.EX.Scene)]
        scenes.sort(key=lambda x: (x["order"], x["qname"]))
        first = self.graph.value(sc_uri, self.EX.firstScene)
        return {
            "qname": self.store.qname(sc_uri),
            "label": self.store.label(sc_uri, ("scenarios",)),
            "first_scene": self.store.qname(first) if isinstance(first, URIRef) else "",
            "scenes": scenes,
        }

    # ------------------------------------------------------------------
    # Исполнение сценария (экземпляр сценария + журнал шагов)
    # ------------------------------------------------------------------
    def start_scenario(self, scenario_id: str, run_id: str) -> dict[str, Any]:
        sc_uri = self.store.uri(scenario_id)
        first = self.graph.value(sc_uri, self.EX.firstScene)
        if not isinstance(first, URIRef):
            raise ValueError(f"У сценария {scenario_id} не задана начальная сцена ex:firstScene.")

        run_uri = self.store.uri(run_id)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.active_session = {
            "instance_id": f"ex:ScenarioExec_{ts}",
            "scenario_id": self.store.qname(sc_uri),
            "scenario_label": self.store.label(sc_uri, ("scenarios",)),
            "run_id": self.store.qname(run_uri),
            "run_label": self.store.label(run_uri, ("frames",)),
            "current_scene": self.store.qname(first),
            "visited_scenes": [],
            "step_log": [],
            "slots": self._collect_run_slots(run_uri),
            "finished": False,
            "last_transition_rule": None,
        }
        return self.active_session

    def _collect_run_slots(self, run_uri: URIRef) -> dict[str, str]:
        g = self.store.get_graph("frames")
        keys = (
            "usesPolicy",
            "usesDemandTape",
            "teleports",
            "routesFailed",
            "timeAccountingErrorSec",
            "invariantStatus",
            "congestionLevel",
            "equilibriumStatus",
            "performanceStatus",
            "auditVerdict",
            "recommendation",
            "mcfGapPercent",
            "completionRate",
        )
        out: dict[str, str] = {}
        for k in keys:
            val = g.value(run_uri, self.EX[k])
            if val is not None:
                out[k] = self.store.qname(val) if isinstance(val, URIRef) else str(val)
        return out

    def _rules_fired_for_run(self, run_uri: URIRef) -> set[str]:
        fired: set[str] = set()
        for (s, _, _), meta in self.inference_engine.provenance.items():
            if s == run_uri:
                fired.add(meta["rule_id"])
        return fired

    def _choose_next_scene(self, scene: dict[str, Any], run_uri: URIRef) -> tuple[str, str | None]:
        fired_for_run = self._rules_fired_for_run(run_uri)
        for tr in scene["transitions"]:
            if tr["rule_id"] in fired_for_run:
                return tr["to_scene"], tr["rule_id"]
        if scene["next_scene"]:
            return scene["next_scene"], None
        return "", None

    def step(self, dialog_answer: str | None = None) -> dict[str, Any]:
        if not self.active_session:
            raise RuntimeError("Сценарий не запущен. Сначала вызовите start_scenario().")
        sess = self.active_session
        if sess["finished"]:
            return sess

        run_uri = self.store.uri(sess["run_id"])
        scene = self.get_scene_info(sess["current_scene"])
        demons_fired: list[dict[str, str]] = []

        # Если сцена запрашивает слот из диалога и дан ответ — применяем
        if scene["dialog_slot"] and dialog_answer:
            upd = self.frame_engine.update_slot(sess["run_id"], scene["dialog_slot"], dialog_answer)
            if upd.get("ok"):
                demons_fired.extend(upd.get("demons", []))

        # Если сцена использует вычисляемые метрики (MCF gap / completion rate), запускаем IF-NEEDED
        if "MCF" in scene["qname"] or "RunSim" in scene["qname"]:
            card = self.frame_engine.get_frame_card(sess["run_id"], trigger_if_needed=True)
            demons_fired.extend(card.get("triggered_demons", []))

        # Перезапускаем прямой вывод, чтобы актуальные правила выбрали ветвление
        self.inference_engine.forward_chain(reset_previous=True)
        next_scene, chosen_rule = self._choose_next_scene(scene, run_uri)

        sess["visited_scenes"].append(scene["qname"])
        sess["slots"] = self._collect_run_slots(run_uri)
        sess["last_transition_rule"] = chosen_rule

        step_entry = {
            "step_no": len(sess["step_log"]) + 1,
            "scene": scene["qname"],
            "scene_label": scene["label"],
            "is_atypical": scene["is_atypical"],
            "precondition": scene["precondition"],
            "action": scene["action"],
            "result": scene["result"],
            "chosen_rule": chosen_rule or "переход по умолчанию (nextScene)",
            "next_scene": next_scene or "конец сценария",
            "demons": demons_fired,
            "slots_snapshot": dict(sess["slots"]),
        }
        sess["step_log"].append(step_entry)

        if next_scene:
            sess["current_scene"] = next_scene
        else:
            sess["finished"] = True

        return sess

    def run_to_end(self, max_steps: int = 15) -> dict[str, Any]:
        if not self.active_session:
            raise RuntimeError("Сценарий не запущен.")
        for _ in range(max_steps):
            if self.active_session["finished"]:
                break
            self.step()
        return self.active_session

    def recalculate_branching(self) -> dict[str, Any] | None:
        """Пересчитывает ветвление активного сценария при изменении слота."""
        if not self.active_session:
            return None
        sess = self.active_session
        run_uri = self.store.uri(sess["run_id"])
        scene = self.get_scene_info(sess["current_scene"])
        next_scene, chosen_rule = self._choose_next_scene(scene, run_uri)
        sess["slots"] = self._collect_run_slots(run_uri)
        return {
            "scenario_id": sess["scenario_id"],
            "run_id": sess["run_id"],
            "current_scene": scene["qname"],
            "current_scene_label": scene["label"],
            "predicted_next_scene": next_scene or "конец сценария",
            "chosen_rule": chosen_rule or "переход по умолчанию",
        }

    def reset(self) -> None:
        self.active_session = None
