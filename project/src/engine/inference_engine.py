"""Механизм вывода: собственный прямой вывод с приоритетами, обратный вывод, объяснение и трасса."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rdflib import Graph, Literal, RDF, RDFS, URIRef, XSD
from rdflib.plugins.sparql.parser import parseUpdate

from engine.kb_store import KBStore

# Слоты, в которых конфликтующие правила конкурируют за единственное значение (по приоритету)
EXCLUSIVE_CONCLUSION_SLOTS = {
    "invariantStatus",
    "congestionLevel",
    "equilibriumStatus",
    "performanceStatus",
    "auditVerdict",
}


def _extract_insert_block(sparql_update: str) -> str:
    m = re.search(r"INSERT\s*\{(.*?)\}\s*WHERE", sparql_update, flags=re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else ""


def _extract_where_block(sparql_update: str) -> str:
    m = re.search(r"WHERE\s*\{(.*)\}\s*$", sparql_update.strip(), flags=re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else ""


def _extract_prefix_block(sparql_update: str) -> str:
    lines = [ln for ln in sparql_update.splitlines() if ln.strip().upper().startswith("PREFIX ")]
    return "\n".join(lines)


def _parse_insert_patterns(insert_block: str) -> list[tuple[str, str, str]]:
    """Извлекает шаблоны триплетов (s, p, o) из блока INSERT."""
    patterns: list[tuple[str, str, str]] = []
    # Разбиваем по точкам вне кавычек
    cleaned = re.sub(r"#[^\n]*", "", insert_block).strip()
    stmts = [s.strip() for s in re.split(r"\s*\.\s*(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", cleaned) if s.strip()]
    for stmt in stmts:
        m = re.match(r"^(\S+)\s+(\S+)\s+(.+)$", stmt)
        if m:
            patterns.append((m.group(1).strip(), m.group(2).strip(), m.group(3).strip()))
    return patterns


class InferenceEngine:
    """Реализует прямой вывод, обратный вывод, объяснение 'как получено?' и управление правилами."""

    def __init__(self, store: KBStore) -> None:
        self.store = store
        # Провенанс: (s, p, o) -> метаданные правила и посылок
        self.provenance: dict[tuple, dict[str, Any]] = {}
        self.last_trace: list[dict[str, Any]] = []
        self.last_conflicts: list[dict[str, Any]] = []

    @property
    def rules_graph(self) -> Graph:
        return self.store.get_graph("rules")

    @property
    def frames_graph(self) -> Graph:
        return self.store.get_graph("frames")

    @property
    def EX(self):
        return self.store.EX

    @property
    def SN(self):
        return self.store.SN

    # ------------------------------------------------------------------
    # Чтение базы правил из kb/rules.ttl
    # ------------------------------------------------------------------
    def list_rules(self) -> list[dict[str, Any]]:
        rules: list[dict[str, Any]] = []
        for r_uri in sorted(self.rules_graph.subjects(RDF.type, self.EX.Rule), key=str):
            scope = self.rules_graph.value(r_uri, self.EX.scope)
            source = self.rules_graph.value(r_uri, self.EX.source)
            prio = self.rules_graph.value(r_uri, self.EX.priority)
            core = str(self.rules_graph.value(r_uri, self.EX.core) or "")
            insert_patterns = _parse_insert_patterns(_extract_insert_block(core))
            target_predicates = [p for _, p, _ in insert_patterns]
            rules.append(
                {
                    "uri": str(r_uri),
                    "qname": self.store.qname(r_uri),
                    "id": str(self.rules_graph.value(r_uri, RDFS.label) or self.store.qname(r_uri)),
                    "title": str(self.rules_graph.value(r_uri, self.EX.title) or ""),
                    "scope": self.store.qname(scope) if isinstance(scope, URIRef) else str(scope or ""),
                    "scope_label": self.store.label(scope, ("scenarios", "frames")) if isinstance(scope, URIRef) else "",
                    "precondition": str(self.rules_graph.value(r_uri, self.EX.precondition) or ""),
                    "core": core,
                    "post_action": str(self.rules_graph.value(r_uri, self.EX.postAction) or ""),
                    "priority": int(prio.toPython()) if isinstance(prio, Literal) else 1,
                    "conflict_strategy": str(self.rules_graph.value(r_uri, self.EX.conflictStrategy) or "priority"),
                    "source": self.store.qname(source) if isinstance(source, URIRef) else "",
                    "source_label": self.store.label(source, ("semantic_net",)) if isinstance(source, URIRef) else "",
                    "target_predicates": target_predicates,
                }
            )
        rules.sort(key=lambda item: (-item["priority"], item["id"]))
        return rules

    def get_rule(self, rule_id: str) -> dict[str, Any] | None:
        target_uri = self.store.uri(rule_id)
        for r in self.list_rules():
            if r["uri"] == str(target_uri) or r["id"] == rule_id or r["qname"] == rule_id:
                return r
        return None

    # ------------------------------------------------------------------
    # Проверка синтаксиса SPARQL Update и поиск конфликтов правил
    # ------------------------------------------------------------------
    def validate_rule_sparql(self, core_sparql: str) -> dict[str, Any]:
        errors: list[str] = []
        warnings: list[str] = []
        try:
            parseUpdate(core_sparql)
        except Exception as exc:
            errors.append(f"Синтаксическая ошибка SPARQL Update: {exc}")
            return {"valid": False, "errors": errors, "warnings": warnings, "referenced_properties": []}

        # Проверяем ссылки на свойства ex:* в графе фреймов
        known_terms = set(self.frames_graph.subjects()) | set(self.frames_graph.predicates()) | set(self.frames_graph.objects())
        refs = sorted(set(re.findall(r"ex:([A-Za-z_][A-Za-z0-9_]*)", core_sparql)))
        unknown = [f"ex:{name}" for name in refs if self.EX[name] not in known_terms]
        if unknown:
            warnings.append(f"Упомянуты термины, отсутствующие в frames.ttl: {', '.join(unknown)}")

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "referenced_properties": [f"ex:{name}" for name in refs],
        }

    def detect_rule_conflicts(self, rule_id: str, core_sparql: str) -> list[dict[str, Any]]:
        """Находит существующие правила, записывающие те же слоты (предикаты INSERT)."""
        new_preds = {p for _, p, _ in _parse_insert_patterns(_extract_insert_block(core_sparql))}
        conflicts: list[dict[str, Any]] = []
        for r in self.list_rules():
            if r["id"] == rule_id or r["qname"] == rule_id:
                continue
            overlap = new_preds & set(r["target_predicates"])
            if overlap:
                conflicts.append(
                    {
                        "other_rule": r["id"],
                        "other_priority": r["priority"],
                        "shared_predicates": sorted(overlap),
                        "message": f"Правило {rule_id} и {r['id']} (приоритет {r['priority']}) записывают общий слот {', '.join(sorted(overlap))}.",
                    }
                )
        return conflicts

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
    ) -> dict[str, Any]:
        val = self.validate_rule_sparql(core_sparql)
        if not val["valid"]:
            return {"ok": False, "validation": val, "conflicts": []}

        conflicts = self.detect_rule_conflicts(rule_id, core_sparql)
        r_uri = self.store.uri(rule_id)
        self.rules_graph.remove((r_uri, None, None))

        label_text = rule_id.split(":")[-1]
        scope_uri = self.store.uri(scope_id)
        source_uri = self.SN[source_id.split(":")[-1]] if not source_id.startswith("http") else URIRef(source_id)

        self.rules_graph.add((r_uri, RDF.type, self.EX.Rule))
        self.rules_graph.add((r_uri, RDFS.label, Literal(label_text)))
        self.rules_graph.add((r_uri, self.EX.title, Literal(title, lang="ru")))
        self.rules_graph.add((r_uri, self.EX.scope, scope_uri))
        self.rules_graph.add((r_uri, self.EX.precondition, Literal(precondition, lang="ru")))
        self.rules_graph.add((r_uri, self.EX.core, Literal(core_sparql)))
        self.rules_graph.add((r_uri, self.EX.postAction, Literal(post_action)))
        self.rules_graph.add((r_uri, self.EX.priority, Literal(int(priority), datatype=XSD.integer)))
        self.rules_graph.add((r_uri, self.EX.conflictStrategy, Literal("priority")))
        self.rules_graph.add((r_uri, self.EX.source, source_uri))

        self.store.save("rules")
        return {
            "ok": True,
            "qname": self.store.qname(r_uri),
            "validation": val,
            "conflicts": conflicts,
        }

    # ------------------------------------------------------------------
    # Собственный цикл прямого вывода (Forward Chaining)
    # ------------------------------------------------------------------
    def _candidate_triples_for_rule(self, rule: dict[str, Any]) -> list[tuple[URIRef, URIRef, Any]]:
        """Вычисляет, какие новые триплеты правило может вывести в текущем состоянии графа."""
        core = rule["core"]
        prefix_block = _extract_prefix_block(core)
        insert_block = _extract_insert_block(core)
        where_block = _extract_where_block(core)
        if not insert_block or not where_block:
            return []

        patterns = _parse_insert_patterns(insert_block)
        if not patterns:
            return []

        select_query = f"{prefix_block}\nSELECT * WHERE {{\n{where_block}\n}}"
        try:
            rows = list(self.frames_graph.query(select_query))
        except Exception:
            return []
        if not rows:
            return []

        var_names = [str(v) for v in rows[0].labels] if hasattr(rows[0], "labels") else []
        candidates: list[tuple[URIRef, URIRef, Any]] = []
        for row in rows:
            bindings = {f"?{name}": row[idx] for idx, name in enumerate(var_names)}
            for s_tok, p_tok, o_tok in patterns:
                s_val = bindings.get(s_tok) if s_tok.startswith("?") else self.store.uri(s_tok)
                p_val = bindings.get(p_tok) if p_tok.startswith("?") else self.store.uri(p_tok)
                if o_tok.startswith("?"):
                    o_val = bindings.get(o_tok)
                elif o_tok.startswith('"'):
                    m_lit = re.match(r'^"(.*)"(?:@([a-zA-Z-]+))?$', o_tok)
                    if m_lit:
                        o_val = Literal(m_lit.group(1), lang=m_lit.group(2)) if m_lit.group(2) else Literal(m_lit.group(1))
                    else:
                        o_val = Literal(o_tok.strip('"'))
                else:
                    o_val = self.store.uri(o_tok)

                if isinstance(s_val, URIRef) and isinstance(p_val, URIRef) and o_val is not None:
                    triple = (s_val, p_val, o_val)
                    if triple not in self.frames_graph:
                        candidates.append(triple)
        return candidates

    def clear_derived_facts(self) -> list[tuple]:
        """Удаляет ранее выведенные правилами триплеты перед повторным прогоном вывода."""
        removed: list[tuple] = []
        derived_preds = {
            self.EX[name]
            for name in (
                "invariantStatus",
                "congestionLevel",
                "equilibriumStatus",
                "performanceStatus",
                "auditVerdict",
                "recommendation",
                "hasSituation",
            )
        }
        to_remove = set(self.provenance.keys())
        for s, p, o in list(self.frames_graph):
            if p in derived_preds:
                to_remove.add((s, p, o))
        for triple in to_remove:
            if triple in self.frames_graph:
                self.frames_graph.remove(triple)
                removed.append(triple)
        self.provenance.clear()
        return removed

    def forward_chain(self, reset_previous: bool = True, max_cycles: int = 30, save: bool = True) -> dict[str, Any]:
        """Собственный цикл прямого вывода с разрешением конфликтов по приоритету."""
        prev_conclusions = set(self.provenance.keys())
        if reset_previous:
            self.clear_derived_facts()

        rules = self.list_rules()
        trace: list[dict[str, Any]] = []
        conflicts_log: list[dict[str, Any]] = []
        # Отслеживаем уже занятые эксклюзивные слоты (s, p) -> (priority, rule_id)
        claimed_slots: dict[tuple[URIRef, URIRef], tuple[int, str]] = {}

        for cycle in range(1, max_cycles + 1):
            applicable: list[tuple[dict[str, Any], list[tuple]]] = []
            for rule in rules:
                cands = self._candidate_triples_for_rule(rule)
                # Отфильтровываем кандидаты, которые уже перебиты более приоритетным правилом по эксклюзивному слоту
                filtered = []
                for s, p, o in cands:
                    p_local = str(p).split("#")[-1]
                    if p_local in EXCLUSIVE_CONCLUSION_SLOTS and (s, p) in claimed_slots:
                        win_prio, win_rule = claimed_slots[(s, p)]
                        if win_prio >= rule["priority"]:
                            conflicts_log.append(
                                {
                                    "cycle": cycle,
                                    "subject": self.store.qname(s),
                                    "slot": self.store.qname(p),
                                    "winner": win_rule,
                                    "winner_priority": win_prio,
                                    "suppressed": rule["id"],
                                    "suppressed_priority": rule["priority"],
                                    "strategy": "priority",
                                }
                            )
                            continue
                    filtered.append((s, p, o))
                if filtered:
                    applicable.append((rule, filtered))

            if not applicable:
                break

            # Разрешение конфликтов: выбираем правило с наивысшим приоритетом
            applicable.sort(key=lambda item: (-item[0]["priority"], item[0]["id"]))
            if len(applicable) > 1:
                competing = [f"{r['id']} (p={r['priority']})" for r, _ in applicable]
            else:
                competing = []

            chosen_rule, new_triples = applicable[0]
            actually_added: list[tuple] = []
            for s, p, o in new_triples:
                p_local = str(p).split("#")[-1]
                if p_local in EXCLUSIVE_CONCLUSION_SLOTS:
                    claimed_slots[(s, p)] = (chosen_rule["priority"], chosen_rule["id"])
                if (s, p, o) not in self.frames_graph:
                    self.frames_graph.add((s, p, o))
                    actually_added.append((s, p, o))
                    self.provenance[(s, p, o)] = {
                        "rule_id": chosen_rule["id"],
                        "rule_title": chosen_rule["title"],
                        "priority": chosen_rule["priority"],
                        "scope": chosen_rule["scope"],
                        "source": chosen_rule["source"],
                        "post_action": chosen_rule["post_action"],
                        "cycle": cycle,
                        "subject": self.store.qname(s),
                        "predicate": self.store.qname(p),
                        "object": self.store.qname(o) if isinstance(o, URIRef) else str(o),
                    }

            if not actually_added:
                break

            trace.append(
                {
                    "cycle": cycle,
                    "rule_id": chosen_rule["id"],
                    "rule_title": chosen_rule["title"],
                    "priority": chosen_rule["priority"],
                    "scope": chosen_rule["scope"],
                    "post_action": chosen_rule["post_action"],
                    "competing_rules": competing,
                    "added_triples": [self.store.format_triple(t) for t in actually_added],
                }
            )

        if save:
            self.store.save("frames")
        self.last_trace = trace
        self.last_conflicts = conflicts_log

        curr_conclusions = set(self.provenance.keys())
        added_conclusions = [self.store.format_triple(t) for t in sorted(curr_conclusions - prev_conclusions, key=str)]
        removed_conclusions = [self.store.format_triple(t) for t in sorted(prev_conclusions - curr_conclusions, key=str)]

        return {
            "cycles": len(trace),
            "fired_rules": [step["rule_id"] for step in trace],
            "trace": trace,
            "conflicts": conflicts_log,
            "total_derived": len(curr_conclusions),
            "added_conclusions": added_conclusions,
            "removed_conclusions": removed_conclusions,
        }

    # ------------------------------------------------------------------
    # Объяснение «Как получено?»
    # ------------------------------------------------------------------
    def explain_fact(self, subject_id: str, predicate_id: str, value: str | None = None) -> dict[str, Any]:
        s_uri = self.store.uri(subject_id)
        p_uri = self.store.uri(predicate_id)

        matches = [
            (t, meta)
            for t, meta in self.provenance.items()
            if t[0] == s_uri and t[1] == p_uri and (value is None or str(t[2]) == str(value) or self.store.qname(t[2]) == value)
        ]
        if not matches:
            # Проверяем, есть ли факт в графе как исходный (не выведенный)
            vals = list(self.frames_graph.objects(s_uri, p_uri))
            if vals:
                return {
                    "found": True,
                    "is_base_fact": True,
                    "fact": self.store.format_triple((s_uri, p_uri, vals[0])),
                    "chain": [],
                    "summary": f"Факт {self.store.format_triple((s_uri, p_uri, vals[0]))} задан непосредственно в базе знаний.",
                }
            return {"found": False, "is_base_fact": False, "fact": "", "chain": [], "summary": "Факт не найден в базе знаний."}

        triple, meta = matches[0]
        chain = self._build_explanation_chain(triple, visited=set())
        return {
            "found": True,
            "is_base_fact": False,
            "fact": self.store.format_triple(triple),
            "rule_id": meta["rule_id"],
            "rule_title": meta["rule_title"],
            "priority": meta["priority"],
            "source": meta["source"],
            "chain": chain,
            "summary": f"Получено правилом {meta['rule_id']} («{meta['rule_title']}», приоритет {meta['priority']}).",
        }

    def _build_explanation_chain(self, triple: tuple, visited: set[tuple]) -> list[dict[str, Any]]:
        if triple in visited or triple not in self.provenance:
            return []
        visited.add(triple)
        meta = self.provenance[triple]
        rule = self.get_rule(meta["rule_id"])
        premises: list[dict[str, Any]] = []
        if rule:
            where_block = _extract_where_block(rule["core"])
            pred_names = sorted(set(re.findall(r"ex:([A-Za-z_][A-Za-z0-9_]*)", where_block)))
            s_uri = triple[0]
            for pname in pred_names:
                p_uri = self.EX[pname]
                if p_uri == triple[1]:
                    continue
                for val in self.frames_graph.objects(s_uri, p_uri):
                    prem_triple = (s_uri, p_uri, val)
                    if prem_triple in self.provenance:
                        premises.append(
                            {
                                "fact": self.store.format_triple(prem_triple),
                                "derived_by": self.provenance[prem_triple]["rule_id"],
                                "sub_chain": self._build_explanation_chain(prem_triple, visited),
                            }
                        )
                    else:
                        premises.append({"fact": self.store.format_triple(prem_triple), "derived_by": "исходный факт", "sub_chain": []})
        return [
            {
                "conclusion": self.store.format_triple(triple),
                "rule_id": meta["rule_id"],
                "rule_title": meta["rule_title"],
                "priority": meta["priority"],
                "source": meta["source"],
                "premises": premises,
            }
        ]

    # ------------------------------------------------------------------
    # Обратный вывод от гипотезы (Backward Chaining) + «Зачем вопрос?»
    # ------------------------------------------------------------------
    def backward_chain(
        self,
        subject_id: str,
        predicate_id: str,
        expected_value: str,
        depth: int = 0,
        visited_goals: set[tuple[str, str, str]] | None = None,
    ) -> dict[str, Any]:
        if visited_goals is None:
            visited_goals = set()
        s_uri = self.store.uri(subject_id)
        p_uri = self.store.uri(predicate_id)
        goal_key = (self.store.qname(s_uri), self.store.qname(p_uri), str(expected_value))
        goal_str = f"{goal_key[0]} {goal_key[1]} = {expected_value}"

        if goal_key in visited_goals or depth > 6:
            return {"proved": False, "goal": goal_str, "proof_tree": [], "missing_questions": [], "rules_considered": []}
        visited_goals.add(goal_key)

        # 1. Проверяем, выполнен ли факт уже в графе
        for obj in self.frames_graph.objects(s_uri, p_uri):
            if str(obj) == str(expected_value) or self.store.qname(obj) == str(expected_value):
                return {
                    "proved": True,
                    "goal": goal_str,
                    "proof_tree": [{"goal": goal_str, "status": "confirmed_in_kb"}],
                    "missing_questions": [],
                    "rules_considered": [],
                }

        # 2. Ищем правила, в INSERT которых есть предикат p_uri и подходящее значение
        matching_rules = []
        p_qn = self.store.qname(p_uri)
        for rule in self.list_rules():
            patterns = _parse_insert_patterns(_extract_insert_block(rule["core"]))
            for _, pat_p, pat_o in patterns:
                if pat_p == p_qn:
                    clean_o = pat_o.strip('"')
                    if clean_o == str(expected_value) or pat_o == str(expected_value):
                        matching_rules.append(rule)

        proof_tree: list[dict[str, Any]] = []
        missing_questions: list[dict[str, str]] = []
        rules_considered: list[str] = []

        for rule in matching_rules:
            rules_considered.append(rule["id"])
            where_block = _extract_where_block(rule["core"])
            # Извлекаем требуемые предикаты субъекта из WHERE
            req_preds = sorted(set(re.findall(r"ex:([a-z][A-Za-z0-9_]*)", where_block)))
            sub_results = []
            all_present = True
            for pname in req_preds:
                req_p_uri = self.EX[pname]
                if req_p_uri == p_uri:
                    continue
                vals = list(self.frames_graph.objects(s_uri, req_p_uri))
                if vals:
                    sub_results.append(
                        {
                            "slot": f"ex:{pname}",
                            "value": str(vals[0]),
                            "status": "known",
                        }
                    )
                else:
                    all_present = False
                    slot_label = self.store.label(req_p_uri, ("frames",))
                    missing_questions.append(
                        {
                            "subject": self.store.qname(s_uri),
                            "slot": f"ex:{pname}",
                            "question": f"Введите значение слота «{slot_label}» (ex:{pname}) для {self.store.label(s_uri, ('frames',))}:",
                            "why": f"Значение нужно для проверки правила {rule['id']} («{rule['title']}»), чтобы подтвердить гипотезу «{goal_str}».",
                        }
                    )

            # Проверяем, выполняется ли правило целиком сейчас
            cands = self._candidate_triples_for_rule(rule)
            matched_now = any(
                c[0] == s_uri and c[1] == p_uri and (str(c[2]) == str(expected_value) or self.store.qname(c[2]) == str(expected_value))
                for c in cands
            )
            proof_tree.append(
                {
                    "rule_id": rule["id"],
                    "rule_title": rule["title"],
                    "priority": rule["priority"],
                    "matched_now": matched_now,
                    "subgoals": sub_results,
                }
            )
            if matched_now:
                return {
                    "proved": True,
                    "goal": goal_str,
                    "proof_tree": proof_tree,
                    "missing_questions": [],
                    "rules_considered": rules_considered,
                }

        return {
            "proved": False,
            "goal": goal_str,
            "proof_tree": proof_tree,
            "missing_questions": missing_questions,
            "rules_considered": rules_considered,
        }

    # ------------------------------------------------------------------
    # Выгрузка трассы вывода в файл
    # ------------------------------------------------------------------
    def export_trace(self, output_path: str | Path | None = None) -> str:
        lines = [
            "# Трасса продукционного вывода Traffic Core (Navigation MAS)",
            f"Дата формирования: {datetime.now(timezone.utc).isoformat()}",
            f"Всего циклов: {len(self.last_trace)}, всего выведенных фактов: {len(self.provenance)}",
            "",
        ]
        for step in self.last_trace:
            lines.append(f"## Цикл {step['cycle']}: правило {step['rule_id']} — {step['rule_title']} (приоритет {step['priority']})")
            if step["competing_rules"]:
                lines.append(f"- Конкурирующие правила в цикле: {', '.join(step['competing_rules'])}")
            lines.append(f"- Постусловие N: `{step['post_action']}`")
            lines.append("- Добавленные триплеты:")
            for t in step["added_triples"]:
                lines.append(f"  - `{t}`")
            lines.append("")

        if self.last_conflicts:
            lines.append("## Разрешённые конфликты правил")
            for c in self.last_conflicts:
                lines.append(
                    f"- Цикл {c['cycle']} ({c['subject']} {c['slot']}): победило {c['winner']} (p={c['winner_priority']}), "
                    f"подавлено {c['suppressed']} (p={c['suppressed_priority']}), стратегия: {c['strategy']}"
                )

        text = "\n".join(lines) + "\n"
        if output_path is not None:
            p = Path(output_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return text
