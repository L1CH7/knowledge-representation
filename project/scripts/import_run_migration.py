#!/usr/bin/env python3
"""Генератор инкрементальных RDF-миграций (kb/migrations/*.ttl) из JSON-отчётов simulation_benchmark."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def next_migration_number(migrations_dir: Path) -> int:
    nums = []
    for p in migrations_dir.glob("*.ttl"):
        prefix = p.name.split("_", 1)[0]
        if prefix.isdigit():
            nums.append(int(prefix))
    return max(nums, default=0) + 1


def build_ttl(
    run_id: str,
    label: str,
    data: dict,
    policy: str,
    demand_tape: str,
    polygon: str,
    router: str,
    role: str,
    routing_mode: str,
) -> str:
    finished = int(data.get("finished_count", data.get("routes_completed", 0)))
    ttt = float(data.get("sum_travel_time", 0.0))
    mean_t_kin = float(data.get("mean_t_kin_sec", 540.0)) or 540.0
    od_tti = max(1.0, round((ttt / max(finished, 1)) / mean_t_kin, 3))
    elapsed = float(data.get("elapsed_sec", data.get("runtime", {}).get("simulation_wall_sec", 1000.0))) or 1000.0
    steps = float(data.get("steps_run", 86400.0))
    avg_tps = max(0.1, round(steps / elapsed, 2))
    teleports = int(data.get("teleported_jam_count", data.get("teleports", 0)))
    routes_failed = int(data.get("routes_failed", 0))
    err_sec = max(0.0, float(data.get("time_accounting_error_sec", 0.0)))
    agents = int(data.get("total_requests", data.get("agents_configured", 70000)))
    wardrop = float(data.get("wardrop_relative_gap", 0.0))
    scc_det = float(data.get("scc_detected", 0.0))
    scc_ratio = min(1.0, round(scc_det / max(finished, 1), 4))
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    return f"""@prefix ex:   <http://traffic-core.bmstu.ru/kb#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .

ex:{run_id} a ex:SimulationRun ;
    rdfs:label "{label}"@ru ;
    skos:hiddenLabel "{run_id}" ;
    ex:usesPolygon ex:{polygon} ;
    ex:usesDemandTape ex:{demand_tape} ;
    ex:usesPolicy ex:{policy} ;
    ex:usesRouter ex:{router} ;
    ex:activeAgentsPool {agents} ;
    ex:finishedCount {finished} ;
    ex:tttSec {ttt:.1f} ;
    ex:odTti {od_tti:.3f} ;
    ex:sccRatio {scc_ratio:.4f} ;
    ex:wardropGap {wardrop:.4f} ;
    ex:avgTps {avg_tps:.2f} ;
    ex:teleports {teleports} ;
    ex:routesFailed {routes_failed} ;
    ex:timeAccountingErrorSec {err_sec:.4f} ;
    ex:ramHeadroomGb 8.0 ;
    ex:experimentRole "{role}" ;
    ex:routingMode "{routing_mode}" ;
    ex:createdAt "{now_iso}"^^xsd:dateTime ;
    ex:modifiedBy "import_run_migration" .
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Импорт JSON-прогона simulation_benchmark в kb/migrations/*.ttl")
    parser.add_argument("json_path", type=Path, help="Путь к JSON-отчёту прогона")
    parser.add_argument("--run-id", required=True, help="Идентификатор сущности ex:<run_id>")
    parser.add_argument("--label", required=True, help="Человекочитаемое название прогона на русском")
    parser.add_argument("--policy", default="Policy_HYP2")
    parser.add_argument("--demand-tape", default="DemandTape_Kazan_H3_680k_OpenLoop")
    parser.add_argument("--polygon", default="KazanPolygon1x1")
    parser.add_argument("--router", default="Router_CchElimTree")
    parser.add_argument("--role", default="diplom_experiment")
    parser.add_argument("--routing-mode", default="online_so_vdf6")
    args = parser.parse_args()

    kb_dir = Path(__file__).resolve().parent.parent.parent / "data"
    mig_dir = kb_dir / "migrations"
    mig_dir.mkdir(parents=True, exist_ok=True)

    data = json.loads(args.json_path.read_text(encoding="utf-8"))
    num = next_migration_number(mig_dir)
    out_path = mig_dir / f"{num:03d}_{args.run_id.lower()}.ttl"
    out_path.write_text(
        build_ttl(
            args.run_id,
            args.label,
            data,
            args.policy,
            args.demand_tape,
            args.polygon,
            args.router,
            args.role,
            args.routing_mode,
        ),
        encoding="utf-8",
    )
    print(f"Миграция создана: {out_path}")


if __name__ == "__main__":
    main()
