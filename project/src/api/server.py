"""Асинхронный REST API сервер (FastAPI) поверх движка базы знаний Traffic Core."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from engine.rebuild_controller import RebuildController

SRC_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SRC_DIR.parent.parent
KB_DIR = PROJECT_ROOT / "data"
FRONTEND_DIR = SRC_DIR / "frontend"

READ_TIMEOUT = 15.0
WRITE_TIMEOUT = 30.0

_ctrl_lock = asyncio.Lock()
_ctrl: RebuildController | None = None
_kb_version: int = 1
_read_cache: dict[tuple[int, str], Any] = {}


def _invalidate_cache() -> None:
    global _kb_version
    _kb_version += 1
    _read_cache.clear()


def _get_ctrl_sync() -> RebuildController:
    global _ctrl
    if _ctrl is None:
        _ctrl = RebuildController(KB_DIR)
    return _ctrl


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # Предпрогрев БЗ при старте сервера, чтобы первый запрос из браузера был мгновенным
    await asyncio.to_thread(_get_ctrl_sync)
    yield


app = FastAPI(
    title="Traffic Core — Knowledge Base API",
    version="2.0.0",
    description="Асинхронный REST API для семантической сети, фреймов, сценариев и вывода Traffic Core.",
    lifespan=_lifespan,
)

app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


async def _run_cached(cache_key: str, fn: Callable[..., Any], timeout: float = READ_TIMEOUT) -> Any:
    """Возвращает результат из in-memory кэша по (_kb_version, cache_key) или вычисляет в потоке."""
    key = (_kb_version, cache_key)
    if key in _read_cache:
        return _read_cache[key]
    res = await _run_sync(fn, timeout=timeout)
    _read_cache[(_kb_version, cache_key)] = res
    return res


async def _run_sync(fn: Callable[..., Any], *args: Any, timeout: float = READ_TIMEOUT, **kwargs: Any) -> Any:
    """Выполняет синхронный вызов движка в отдельном потоке с блокировкой и явным таймаутом."""
    async with _ctrl_lock:
        try:
            return await asyncio.wait_for(asyncio.to_thread(fn, *args, **kwargs), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=f"Превышен таймаут операции ({timeout:.0f} с). Попробуйте повторить запрос.",
            ) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


# ------------------------------------------------------------------
# Pydantic-модели запросов
# ------------------------------------------------------------------
class SNGraphFilter(BaseModel):
    groups: list[str] | None = None
    relations: list[str] | None = None
    search: str | None = None


class SNPathRequest(BaseModel):
    start_id: str
    end_id: str
    algorithm: str = Field(default="bfs", pattern="^(bfs|dfs)$")
    directed: bool = False


class SparqlRequest(BaseModel):
    query: str


class SNAddConceptRequest(BaseModel):
    concept_id: str
    label: str
    group_id: str
    comment: str = ""
    properties: list[str] = Field(default_factory=list)
    relations: list[list[str]] = Field(default_factory=list)


class SNAddRelationRequest(BaseModel):
    source_id: str
    relation_id: str
    target_id: str


class FrameAddInstanceRequest(BaseModel):
    instance_id: str
    class_id: str
    label: str
    slot_values: dict[str, Any] = Field(default_factory=dict)
    maps_to_concept: str | None = None


class FrameAddPrototypeRequest(BaseModel):
    class_id: str
    label: str
    parent_id: str
    child_ids: list[str] = Field(default_factory=list)
    frame_kind: str = "prototype_object"
    maps_to_concept: str | None = None
    default_slots: dict[str, Any] = Field(default_factory=dict)


class FrameUpdateSlotRequest(BaseModel):
    instance_id: str
    slot_id: str
    value: Any


class ScenarioStartRequest(BaseModel):
    scenario_id: str
    run_id: str


class ScenarioStepRequest(BaseModel):
    dialog_answer: str | None = None


class RuleBackwardRequest(BaseModel):
    subject_id: str
    predicate_id: str
    target_value: str | None = None


class RuleExplainRequest(BaseModel):
    subject_id: str
    predicate_id: str
    value: str | None = None


class RuleSaveRequest(BaseModel):
    rule_id: str
    title: str
    scope_id: str
    precondition: str
    core_sparql: str
    post_action: str
    priority: int = 10
    source_id: str = ""


# ------------------------------------------------------------------
# Вспомогательные функции обогащения данных для UI
# ------------------------------------------------------------------
def _classify_status_tone(text: str) -> str:
    """Определяет семантический цвет бейджа по тексту статуса (RU + EN)."""
    low = text.lower()
    if any(k in low for k in (
        "violated", "rejected", "invalid", "fail", "defect", "blocked", "error",
        "наруш", "отклон", "крит", "дефект", "невал", "ошиб",
    )):
        return "red"
    if any(k in low for k in (
        "warn", "risk", "caution", "partial", "degrad",
        "вниман", "риск", "предупр", "огранич",
    )):
        return "amber"
    return "green"


def _enrich_instances(ctrl: RebuildController, instances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Добавляет краткие теги/бейджи ключевых слотов к карточкам экземпляров."""
    g = ctrl.frames.graph
    EX = ctrl.store.EX
    enriched = []
    for inst in instances:
        u = ctrl.store.uri(inst["qname"])
        badges: list[dict[str, str]] = []

        # Масштаб агентов (activeAgentsPool / agentCount)
        agent_count = g.value(u, EX.activeAgentsPool) or g.value(u, EX.agentCount)
        if agent_count is not None:
            val = int(agent_count.toPython())
            badges.append({"label": f"{val // 1000}k" if val >= 1000 else str(val), "tone": "blue"})

        # Режим маршрутизации (EX.routingMode)
        routing_mode = g.value(u, EX.routingMode)
        if routing_mode is not None:
            badges.append({"label": str(routing_mode.toPython()), "tone": "indigo"})

        # Политика дедлоков (EX.deadlockPolicy)
        deadlock_policy = g.value(u, EX.deadlockPolicy)
        if deadlock_policy is not None:
            dp_s = str(deadlock_policy.toPython())
            dp_tone = "red" if "teleport" in dp_s.lower() else "teal"
            badges.append({"label": dp_s, "tone": dp_tone})

        # Физический режим (EX.physicsMode)
        physics_mode = g.value(u, EX.physicsMode)
        if physics_mode is not None:
            badges.append({"label": str(physics_mode.toPython()), "tone": "slate"})

        # Статус инвариантов (EX.invariantStatus)
        inv = g.value(u, EX.invariantStatus)
        if inv is not None:
            inv_s = str(inv.toPython())
            badges.append({"label": inv_s, "tone": _classify_status_tone(inv_s)})

        # Наличие дефекта (EX.hasDefect)
        defects = list(g.objects(u, EX.hasDefect))
        if defects:
            badges.append({"label": f"дефект ({len(defects)})", "tone": "red"})

        # Аудиторский вердикт (EX.auditVerdict)
        verdict = g.value(u, EX.auditVerdict)
        if verdict is not None:
            v_s = str(verdict.toPython())
            badges.append({"label": v_s, "tone": _classify_status_tone(v_s)})

        # Завершённые поездки (если нет agent_count)
        finished = g.value(u, EX.finishedCount)
        if finished is not None and not agent_count:
            badges.append({"label": f"finished: {finished.toPython()}", "tone": "slate"})

        # Метка ручного добавления (EX.userOrigin == "manual")
        user_origin = g.value(u, EX.userOrigin)
        if user_origin is not None and str(user_origin.toPython()).lower() == "manual":
            badges.insert(0, {"label": "добавлено вручную", "tone": "amber"})

        item = dict(inst)
        item["badges"] = badges[:5]
        enriched.append(item)
    return enriched


# ------------------------------------------------------------------
# Системные ручки
# ------------------------------------------------------------------
@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return {
            "status": "ok",
            "kb_dir": str(KB_DIR),
            "counts": {
                "concepts": len(ctrl.sn.list_concepts()),
                "classes": len(ctrl.frames.list_classes()),
                "instances": len(ctrl.frames.list_instances()),
                "rules": len(ctrl.inference.list_rules()),
                "scenarios": len(ctrl.scenarios.list_scenarios()),
            },
        }

    return await _run_cached("health", _work, timeout=READ_TIMEOUT)


@app.post("/api/reload")
async def api_reload() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        global _ctrl
        _ctrl = RebuildController(KB_DIR)
        _invalidate_cache()
        return {
            "ok": True,
            "message": "База знаний перезагружена из kb/*.ttl",
        }

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/reset-manual")
async def api_reset_manual() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        global _ctrl
        ctrl = _get_ctrl_sync()
        _invalidate_cache()
        if hasattr(ctrl, "reset_manual_changes"):
            return ctrl.reset_manual_changes()
        _ctrl = RebuildController(KB_DIR)
        return {
            "ok": True,
            "action": "reset_manual",
            "message": "Ручные правки сброшены, база знаний восстановлена к эталонному состоянию.",
            "added_triples": [],
            "removed_triples": [],
        }

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.get("/api/audit")
async def api_audit() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return {
            "last_report": ctrl.last_report,
            "audit_log": ctrl.store.get_audit_log() if hasattr(ctrl.store, "get_audit_log") else [],
        }

    return await _run_sync(_work, timeout=READ_TIMEOUT)


# ------------------------------------------------------------------
# Экран 1: Семантическая сеть
# ------------------------------------------------------------------
@app.get("/api/sn/meta")
async def api_sn_meta() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return {
            "groups": ctrl.sn.list_groups(),
            "relations": ctrl.sn.list_relation_types(),
            "concepts": ctrl.sn.list_concepts(),
        }

    return await _run_cached("sn_meta", _work, timeout=READ_TIMEOUT)


@app.post("/api/sn/graph")
async def api_sn_graph(req: SNGraphFilter) -> dict[str, Any]:
    cache_key = f"sn_graph:{sorted(req.groups or [])}:{sorted(req.relations or [])}:{req.search or ''}"

    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        data = ctrl.sn.filter_graph(
            groups=req.groups or None,
            relations=req.relations or None,
        )
        if req.search:
            q = req.search.strip().lower()
            nodes = [
                n for n in data.get("nodes", [])
                if q in str(n.get("label", "")).lower() or q in str(n.get("id", "")).lower()
            ]
            keep = {n["id"] for n in nodes}
            edges = [
                e for e in data.get("edges", [])
                if e.get("source") in keep and e.get("target") in keep
            ]
            return {"nodes": nodes, "edges": edges}
        return data

    return await _run_cached(cache_key, _work, timeout=READ_TIMEOUT)


@app.get("/api/sn/concept/{concept_id:path}")
async def api_sn_concept(concept_id: str) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.sn.get_concept_card(concept_id)

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/sn/path")
async def api_sn_path(req: SNPathRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        if req.algorithm == "dfs":
            return ctrl.sn.dfs_path(req.start_id, req.end_id, directed=req.directed)
        return ctrl.sn.bfs_path(req.start_id, req.end_id, directed=req.directed)

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/sn/sparql")
async def api_sn_sparql(req: SparqlRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.sn.run_sparql(req.query)

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.get("/api/sn/validate")
async def api_sn_validate() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.sn.validate_network()

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/sn/concept")
async def api_sn_add_concept(req: SNAddConceptRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        rels = [(r[0], r[1]) for r in req.relations if len(r) == 2]
        res = ctrl.add_concept_and_relations(
            concept_id=req.concept_id,
            label=req.label,
            group_id=req.group_id,
            comment=req.comment,
            properties=req.properties,
            relations=rels,
        )
        if res.get("ok"):
            _invalidate_cache()
        return res

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/sn/relation")
async def api_sn_add_relation(req: SNAddRelationRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        res = ctrl.add_semantic_relation(req.source_id, req.relation_id, req.target_id)
        if res.get("ok"):
            _invalidate_cache()
        return res

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


# ------------------------------------------------------------------
# Экран 2: Фреймы
# ------------------------------------------------------------------
@app.get("/api/frames/meta")
async def api_frames_meta(class_id: str | None = Query(default=None)) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        classes = ctrl.frames.list_classes()
        instances = _enrich_instances(ctrl, ctrl.frames.list_instances(class_id=class_id, include_inferred=True))
        slots = ctrl.frames.list_slots()
        return {
            "classes": classes,
            "instances": instances,
            "slots": slots,
        }

    return await _run_cached(f"frames_meta:{class_id or ''}", _work, timeout=READ_TIMEOUT)


@app.get("/api/frames/graph")
async def api_frames_graph() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.frames.get_frame_graph()

    return await _run_cached("frames_graph", _work, timeout=READ_TIMEOUT)


@app.get("/api/frames/card/{frame_id:path}")
async def api_frames_card(frame_id: str) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.frames.get_frame_card(frame_id, trigger_if_needed=True)

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.get("/api/frames/class-schema/{class_id:path}")
async def api_frames_class_schema(class_id: str) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return {"slots": ctrl.frames.get_class_slots_schema(class_id)}

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/frames/instance")
async def api_frames_add_instance(req: FrameAddInstanceRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.add_frame_instance(
            instance_id=req.instance_id,
            class_id=req.class_id,
            label=req.label,
            slot_values=req.slot_values,
            maps_to_concept=req.maps_to_concept,
        )

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/frames/prototype")
async def api_frames_add_prototype(req: FrameAddPrototypeRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.insert_frame_prototype(
            class_id=req.class_id,
            label=req.label,
            parent_id=req.parent_id,
            child_ids=req.child_ids or None,
            frame_kind=req.frame_kind,
            maps_to_concept=req.maps_to_concept,
            default_slots=req.default_slots or None,
        )

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.patch("/api/frames/slot")
async def api_frames_update_slot(req: FrameUpdateSlotRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.update_frame_slot(req.instance_id, req.slot_id, req.value)

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.delete("/api/frames/{frame_id:path}")
async def api_frames_delete(frame_id: str, cascade: bool = Query(default=False)) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.delete_frame(frame_id, cascade=cascade)

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/frames/validate")
async def api_frames_validate() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return {
            "shacl": ctrl.frames.validate_shacl(),
            "discrepancies": ctrl.frames.find_discrepancies(),
        }

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/frames/sparql")
async def api_frames_sparql(req: SparqlRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.frames.run_sparql(req.query)

    return await _run_sync(_work, timeout=READ_TIMEOUT)


# ------------------------------------------------------------------
# Экран 3: Сценарии
# ------------------------------------------------------------------
@app.get("/api/scenarios/list")
async def api_scenarios_list() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        runs = ctrl.frames.list_instances(class_id="ex:SimulationRun", include_inferred=True)
        return {
            "scenarios": ctrl.scenarios.list_scenarios(),
            "runs": _enrich_instances(ctrl, runs),
            "active_session": ctrl.scenarios.active_session,
        }

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.get("/api/scenarios/schema/{scenario_id:path}")
async def api_scenarios_schema(scenario_id: str) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return {
            "schema": ctrl.scenarios.get_scenario_schema(scenario_id),
            "active_session": ctrl.scenarios.active_session,
        }

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/scenarios/start")
async def api_scenarios_start(req: ScenarioStartRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        session = ctrl.scenarios.start_scenario(req.scenario_id, req.run_id)
        return {"session": session}

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/scenarios/step")
async def api_scenarios_step(req: ScenarioStepRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.scenarios.step(dialog_answer=req.dialog_answer)

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/scenarios/run-to-end")
async def api_scenarios_run_to_end() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.scenarios.run_to_end()

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/scenarios/reset")
async def api_scenarios_reset() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        ctrl.scenarios.reset()
        return {"ok": True}

    return await _run_sync(_work, timeout=READ_TIMEOUT)


# ------------------------------------------------------------------
# Экран 4: Правила и вывод
# ------------------------------------------------------------------
@app.get("/api/rules/list")
async def api_rules_list() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return {
            "rules": ctrl.inference.list_rules(),
            "last_trace": ctrl.inference.last_trace,
            "last_conflicts": ctrl.inference.last_conflicts,
        }

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/rules/forward")
async def api_rules_forward() -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        res = ctrl.inference.forward_chain(reset_previous=True, save=True)
        sc_tr = ctrl.scenarios.recalculate_branching()
        report = ctrl._make_report(
            ok=True,
            action="forward_chain",
            message=f"Прямой вывод выполнен: сработало правил {len(res.get('fired_rules', []))}, новых фактов {len(res.get('added_conclusions', []))}.",
            inference=res,
            scenario_transition=sc_tr,
            conflicts=res.get("conflicts", []),
        )
        return {"inference": res, "report": report}

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/rules/backward")
async def api_rules_backward(req: RuleBackwardRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.inference.backward_chain(
            subject_id=req.subject_id,
            predicate_id=req.predicate_id,
            target_value=req.target_value or None,
        )

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.post("/api/rules/explain")
async def api_rules_explain(req: RuleExplainRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.inference.explain_fact(
            subject_id=req.subject_id,
            predicate_id=req.predicate_id,
            value=req.value or None,
        )

    return await _run_sync(_work, timeout=READ_TIMEOUT)


@app.post("/api/rules/save")
async def api_rules_save(req: RuleSaveRequest) -> dict[str, Any]:
    def _work() -> dict[str, Any]:
        ctrl = _get_ctrl_sync()
        return ctrl.add_or_update_rule(
            rule_id=req.rule_id,
            title=req.title,
            scope_id=req.scope_id,
            precondition=req.precondition,
            core_sparql=req.core_sparql,
            post_action=req.post_action,
            priority=req.priority,
            source_id=req.source_id,
        )

    return await _run_sync(_work, timeout=WRITE_TIMEOUT)


@app.get("/api/rules/trace/export", response_class=PlainTextResponse)
async def api_rules_trace_export() -> str:
    def _work() -> str:
        ctrl = _get_ctrl_sync()
        return ctrl.inference.export_trace()

    return await _run_sync(_work, timeout=READ_TIMEOUT)


# ------------------------------------------------------------------
# Раздача SPA-фронтенда (полное разделение от API)
# ------------------------------------------------------------------
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def serve_index() -> FileResponse:
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Фронтенд не найден (app/frontend/index.html).")
    return FileResponse(str(index_path))
