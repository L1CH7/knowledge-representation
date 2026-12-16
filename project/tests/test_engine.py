"""Комплексные тесты движка базы знаний Traffic Core (Navigation MAS)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from engine.rebuild_controller import RebuildController

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
KB_SRC_DIR = PROJECT_ROOT / "data"


@pytest.fixture()
def ctrl(tmp_path: Path) -> RebuildController:
    kb_copy = tmp_path / "kb"
    shutil.copytree(KB_SRC_DIR, kb_copy)
    return RebuildController(kb_copy)


# ------------------------------------------------------------------
# 1. Загрузка хранилища и базовые инварианты БЗ
# ------------------------------------------------------------------
def test_store_loads_all_named_graphs(ctrl: RebuildController) -> None:
    stats = ctrl.store.stats()
    assert stats["semantic_net"] > 400
    assert stats["frames"] > 500
    assert stats["shacl"] > 100
    assert stats["rules"] > 200
    assert stats["scenarios"] > 80
    assert ctrl.frames.validate_shacl()["conforms"] is True


# ------------------------------------------------------------------
# 2. Семантическая сеть: все 5 видов запросов
# ------------------------------------------------------------------
def test_semantic_net_five_queries(ctrl: RebuildController) -> None:
    # Запрос 1: карточка понятия с унаследованными по sn:isA свойствами
    card = ctrl.sn.get_concept_card("sn:CchElimTreeRouter")
    assert card["label"]
    assert len(card["ancestors"]) >= 2
    assert len(card["inherited_properties"]) >= 1

    # Запрос 2: собственные BFS и DFS с порядком обхода и путём
    bfs = ctrl.sn.bfs_path("sn:TrafficResearcher", "sn:MetricTTT")
    dfs = ctrl.sn.dfs_path("sn:TrafficResearcher", "sn:MetricTTT")
    assert bfs["found"] is True
    assert dfs["found"] is True
    assert bfs["visited_count"] > 0
    assert dfs["visited_count"] > 0
    assert len(bfs["path"]) >= 2
    assert len(bfs["edges"]) == len(bfs["path"]) - 1

    # Запрос 3: SPARQL по образцу с переменными
    sparql_res = ctrl.sn.run_sparql(
        """
        SELECT ?role ?proc WHERE {
            ?role sn:performs ?proc .
        }
        """
    )
    assert sparql_res["count"] >= 3

    # Запрос 4: проверка сети на ошибки
    val = ctrl.sn.validate_network()
    assert val["is_valid"] is True
    assert val["cycles"] == []
    assert val["dictionary_violations"] == []
    assert val["isolated_nodes"] == []

    # Запрос 5: фильтрация графа по группам и отношениям
    filt = ctrl.sn.filter_graph(groups=["sn:GroupProcess"], relations=["sn:precedes"])
    assert len(filt["nodes"]) >= 3
    assert len(filt["edges"]) >= 1


# ------------------------------------------------------------------
# 3. Фреймы: owlrl, pySHACL, наследование, IF-NEEDED, IF-ADDED, IF-REMOVED
# ------------------------------------------------------------------
def test_frame_reasoner_inheritance_and_if_needed(ctrl: RebuildController) -> None:
    inferred = ctrl.frames.run_reasoner()
    assert len(inferred) > 0

    # Проверяем IF-NEEDED (compute_mcf_gap и compute_completion_rate) на основном результате 70k
    card = ctrl.frames.get_frame_card("ex:Run_Kazan_70k_UE", trigger_if_needed=True)
    slots_by_name = {s["slot"]: s for s in card["slots"]}
    assert slots_by_name["ex:mcfGapPercent"]["value"] is not None
    assert slots_by_name["ex:completionRate"]["value"] is not None
    assert any(d["demon"] == "IF-NEEDED" for d in card["triggered_demons"])

    # Проверяем наследование у подкласса CchElimTreeRouter (от CoreModule / SystemComponent)
    router_card = ctrl.frames.get_frame_card("ex:Router_CchElimTree", trigger_if_needed=False)
    r_slots = {s["slot"]: s for s in router_card["slots"]}
    assert r_slots["ex:languageStd"]["source"] == "inherited"
    assert r_slots["ex:languageStd"]["inherited_from"] != ""


def test_shacl_rejects_invalid_slot_and_preserves_state(ctrl: RebuildController) -> None:
    # Нарушение SHACL: odTti > 20.0 не должно сохраняться
    rep = ctrl.update_frame_slot("ex:Run_Kazan_70k_HYP2", "ex:odTti", 99.5)
    assert rep["ok"] is False
    assert rep["shacl"]["conforms"] is False
    assert len(rep["shacl"]["violations"]) >= 1
    # Значение в графе осталось прежним
    val = float(ctrl.store.get_graph("frames").value(ctrl.store.uri("ex:Run_Kazan_70k_HYP2"), ctrl.store.EX.odTti).toPython())
    assert val < 20.0


# ------------------------------------------------------------------
# 4. Прямой вывод, конфликты по приоритету, обратный вывод, объяснение и трасса
# ------------------------------------------------------------------
def test_inference_forward_backward_explain_and_trace(ctrl: RebuildController, tmp_path: Path) -> None:
    fwd = ctrl.inference.forward_chain(reset_previous=True)
    assert fwd["cycles"] >= 5
    assert fwd["total_derived"] >= 10
    assert len(fwd["conflicts"]) >= 1  # R08 vs R09 или R13 vs R14

    # Объяснение «Как получено?» для основного результата 70k и отклонённого TD-ALT
    expl = ctrl.inference.explain_fact("ex:Run_Kazan_70k_HYP2", "ex:auditVerdict")
    assert expl["found"] is True
    assert expl["is_base_fact"] is False
    assert len(expl["chain"]) >= 1

    # Обратный вывод от гипотезы
    bw = ctrl.inference.backward_chain("ex:Run_Kazan_70k_HYP2", "ex:auditVerdict", "approved_optimal")
    assert bw["proved"] is True

    # Выгрузка трассы в файл
    trace_file = tmp_path / "trace.md"
    txt = ctrl.inference.export_trace(trace_file)
    assert trace_file.exists()
    assert "Трасса продукционного вывода" in txt


# ------------------------------------------------------------------
# 5. Сценарий: нормальный прогон и нетипичная сцена нарушения инвариантов
# ------------------------------------------------------------------
def test_scenario_normal_and_atypical_branches(ctrl: RebuildController) -> None:
    # Нормальный прогон 70k HYP2 -> должен пройти через Scene_05a_MCFBenchmark и Scene_06_PublishReport
    ctrl.scenarios.start_scenario("ex:Scenario_KazanPolicyAudit", "ex:Run_Kazan_70k_HYP2")
    sess = ctrl.scenarios.run_to_end()
    assert sess["finished"] is True
    assert "ex:Scene_05a_MCFBenchmark" in sess["visited_scenes"]
    assert "ex:Scene_06_PublishReport" in sess["visited_scenes"]

    # Живой прогон с нарушением инвариантов (TD-ALT: teleports=1480200) -> уходит в нетипичную сцену Scene_07_InvariantViolation
    ctrl.scenarios.start_scenario("ex:Scenario_KazanPolicyAudit", "ex:Run_Kazan_70k_TDALT")
    sess_atyp = ctrl.scenarios.run_to_end()
    assert sess_atyp["finished"] is True
    assert "ex:Scene_07_InvariantViolation" in sess_atyp["visited_scenes"]


# ------------------------------------------------------------------
# 6. Все 6 случаев интерактивного перестроения (раздел 7) + сохранение
# ------------------------------------------------------------------
def test_all_six_rebuild_cases_and_persistence(ctrl: RebuildController) -> None:
    # Случай 1: добавление вершины и связи в семантической сети
    r1 = ctrl.add_concept_and_relations(
        concept_id="sn:AdaptivePigouController",
        label="Адаптивный контроллер Пигу",
        group_id="sn:GroupSystemModule",
        comment="Динамически регулирует TRAFFIC_B3_PIGOU_MULT.",
        relations=[("sn:isA", "sn:CoreEngineModule")],
    )
    assert r1["ok"] is True
    assert r1["suggest_frame"] is not None
    assert len(r1["added_triples"]) > 0

    # Случай 2: добавление фрейма-экземпляра с SHACL, owlrl, IF-ADDED и выводом
    r2 = ctrl.add_frame_instance(
        instance_id="ex:Run_Kazan_70k_Test",
        class_id="ex:SimulationRun",
        label="Тестовый прогон Казань 70k",
        slot_values={
            "ex:usesPolygon": "ex:KazanPolygon1x1",
            "ex:usesDemandTape": "ex:DemandTape_Kazan_70k",
            "ex:usesPolicy": "ex:Policy_HYP2",
            "ex:usesRouter": "ex:Router_CchElimTree",
            "ex:finishedCount": 2030000,
            "ex:tttSec": 1950000000.0,
            "ex:odTti": 1.38,
            "ex:sccRatio": 0.015,
            "ex:spillbackRatio": 0.04,
            "ex:hitJamRate": 0.06,
            "ex:wardropGap": 0.03,
            "ex:avgTps": 44.0,
            "ex:teleports": 0,
            "ex:routesFailed": 0,
            "ex:timeAccountingErrorSec": 0.0,
            "ex:ramHeadroomGb": 16.0,
        },
    )
    assert r2["ok"] is True
    assert r2["shacl"]["conforms"] is True
    assert len(r2["reasoner"]) > 0
    assert any(d["demon"] == "IF-ADDED" for d in r2["demons"])

    # Случай 3: вставка фрейма-прототипа в середину иерархии AKO
    r3 = ctrl.insert_frame_prototype(
        class_id="ex:DynamicRoutingModule",
        label="Модуль динамической маршрутизации",
        parent_id="ex:CoreModule",
        child_ids=["ex:RouterModule"],
    )
    assert r3["ok"] is True
    assert "ex:RouterModule" in r3["message"]

    # Случай 4: изменение значения слота + пересчёт ветвления в активном сценарии
    ctrl.scenarios.start_scenario("ex:Scenario_KazanPolicyAudit", "ex:Run_Kazan_70k_Test")
    ctrl.scenarios.step()  # Scene_01 -> Scene_02
    ctrl.scenarios.step()  # Scene_02 -> Scene_03_InvariantAudit
    r4 = ctrl.update_frame_slot("ex:Run_Kazan_70k_Test", "ex:teleports", 3)
    assert r4["ok"] is True
    assert r4["scenario_transition"] is not None
    assert r4["scenario_transition"]["predicted_next_scene"] == "ex:Scene_07_InvariantViolation"

    # Случай 5: удаление сущности (сначала отказ по IF-REMOVED, затем каскадное удаление)
    r5_blocked = ctrl.delete_frame("ex:Policy_OnlineUE", cascade=False)
    assert r5_blocked["ok"] is False
    assert len(r5_blocked["dangling_references"]) >= 1

    r5_ok = ctrl.delete_frame("ex:Run_Kazan_70k_Test", cascade=True)
    assert r5_ok["ok"] is True

    # Случай 6: добавление нового правила с проверкой синтаксиса, конфликтов и пересчётом вывода
    r6 = ctrl.add_or_update_rule(
        rule_id="ex:R99",
        title="Экстренная проверка перегрузки по OD-TTI",
        scope_id="ex:Scene_04_CongestionAnalysis",
        precondition="OD-TTI превышает критический порог",
        core_sparql=(
            "PREFIX ex: <http://traffic-core.bmstu.ru/kb#>\n"
            "INSERT { ?run ex:congestionLevel \"extreme\" }\n"
            "WHERE { ?run a ex:SimulationRun ; ex:odTti ?tti . FILTER (?tti > 5.0) }"
        ),
        post_action="flag_extreme_congestion",
        priority=15,
        source_id="sn:RuleZeroTeleports",
    )
    assert r6["ok"] is True
    assert len(r6["rule_conflicts"]) >= 1  # конфликт по ex:congestionLevel с R08/R09/R10

    # Проверка сохранения на диск после перезагрузки KBStore
    reloaded = RebuildController(ctrl.store.kb_dir)
    assert reloaded.inference.get_rule("ex:R99") is not None
    assert len(reloaded.store.get_audit_log()) >= 5

    # Проверка метки ex:userOrigin "manual" и идемпотентного сброса reset_manual_changes()
    assert reloaded.sn.get_concept_card("sn:AdaptivePigouController")["user_origin"] == "manual"
    assert reloaded.frames.get_frame_card("ex:DynamicRoutingModule", trigger_if_needed=False)["user_origin"] == "manual"
    reset_rep = reloaded.reset_manual_changes()
    assert reset_rep["ok"] is True
    assert len(reset_rep["removed_triples"]) > 0
    assert reloaded.inference.get_rule("ex:R99") is None
    with pytest.raises(KeyError):
        reloaded.sn.get_concept_card("sn:AdaptivePigouController")
