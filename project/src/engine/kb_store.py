"""Хранилище базы знаний на основе rdflib.Dataset с именованными графами."""

from __future__ import annotations

import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from rdflib import Dataset, Graph, Literal, Namespace, RDF, RDFS, OWL, XSD, URIRef
from rdflib.namespace import SH


GRAPH_FILES: dict[str, str] = {
    "semantic_net": "semantic_net.ttl",
    "frames": "frames.ttl",
    "shacl": "shacl.ttl",
    "rules": "rules.ttl",
    "scenarios": "scenarios.ttl",
    "audit_log": "audit_log.ttl",
}

DEFAULT_EX_NS = "http://traffic-core.bmstu.ru/kb#"
DEFAULT_SN_NS = "http://traffic-core.bmstu.ru/sn#"
GRAPH_BASE = "urn:traffic-core:graph:"


class KBStore:
    """Управляет rdflib.Dataset, загрузкой из kb/*.ttl и автосохранением."""

    def __init__(self, kb_dir: str | Path, base_ns: str | None = None, sn_ns: str | None = None) -> None:
        self.kb_dir = Path(kb_dir)
        self.kb_dir.mkdir(parents=True, exist_ok=True)
        self.dataset = Dataset()
        self.graphs: dict[str, Graph] = {}
        self.loaded_migrations: list[str] = []
        self._base_ns_str: str = base_ns or DEFAULT_EX_NS
        self._sn_ns_str: str = sn_ns or DEFAULT_SN_NS
        self._prefix_name: str = "ex"
        self.EX = Namespace(self._base_ns_str)
        self.SN = Namespace(self._sn_ns_str)
        self._ensure_baseline()
        self.load_all()

    @property
    def baseline_dir(self) -> Path:
        return self.kb_dir / ".baseline"

    def _ensure_baseline(self) -> None:
        """Создаёт эталонную копию исходных kb/*.ttl при первом запуске для отката ручных правок."""
        if self.baseline_dir.exists():
            return
        self.baseline_dir.mkdir(parents=True, exist_ok=True)
        for name, filename in GRAPH_FILES.items():
            if name == "audit_log":
                continue
            src = self.kb_dir / filename
            if src.exists():
                shutil.copy2(src, self.baseline_dir / filename)

    def restore_baseline(self) -> list[str]:
        """Откатывает kb/*.ttl к эталонному состоянию из .baseline/ и перезагружает графы."""
        restored: list[str] = []
        if self.baseline_dir.exists():
            for name, filename in GRAPH_FILES.items():
                if name == "audit_log":
                    continue
                src = self.baseline_dir / filename
                if src.exists():
                    shutil.copy2(src, self.kb_dir / filename)
                    restored.append(filename)
        audit_path = self.kb_dir / GRAPH_FILES["audit_log"]
        if audit_path.exists():
            audit_path.unlink()
        self.load_all()
        return restored

    @property
    def base_ns(self) -> str:
        return self._base_ns_str

    @property
    def prefix_name(self) -> str:
        return self._prefix_name

    def graph_uri(self, name: str) -> URIRef:
        return URIRef(f"{GRAPH_BASE}{name}")

    def get_graph(self, name: str) -> Graph:
        if name not in GRAPH_FILES:
            raise KeyError(f"Неизвестный именованный граф: {name}")
        return self.graphs[name]

    def load_all(self) -> None:
        """Загружает все именованные графы из kb/*.ttl."""
        self.dataset = Dataset()
        self.graphs = {}

        # Автоопределение префиксов ex и sn из загружаемых файлов
        for probe in ("frames", "semantic_net"):
            probe_path = self.kb_dir / GRAPH_FILES[probe]
            if probe_path.exists():
                tmp = Graph()
                tmp.parse(probe_path, format="turtle")
                for pfx, ns in tmp.namespace_manager.namespaces():
                    if pfx == "ex":
                        self._base_ns_str = str(ns)
                        self.EX = Namespace(self._base_ns_str)
                    elif pfx == "sn":
                        self._sn_ns_str = str(ns)
                        self.SN = Namespace(self._sn_ns_str)

        self._bind_common_namespaces(self.dataset)

        for name, filename in GRAPH_FILES.items():
            g = self.dataset.graph(self.graph_uri(name))
            self._bind_common_namespaces(g)
            path = self.kb_dir / filename
            if path.exists() and path.stat().st_size > 0:
                g.parse(path, format="turtle")
            self.graphs[name] = g

        # Автозагрузка инкрементальных миграций из kb/migrations/*.ttl поверх графа frames
        self.loaded_migrations = []
        migrations_dir = self.kb_dir / "migrations"
        if migrations_dir.exists() and migrations_dir.is_dir():
            frames_g = self.graphs["frames"]
            for mig_path in sorted(migrations_dir.glob("*.ttl")):
                if mig_path.stat().st_size > 0:
                    frames_g.parse(mig_path, format="turtle")
                    self.loaded_migrations.append(mig_path.name)

    def _bind_common_namespaces(self, target: Graph | Dataset) -> None:
        target.bind("ex", self.EX, override=True)
        target.bind("sn", self.SN, override=True)
        target.bind("rdf", RDF)
        target.bind("rdfs", RDFS)
        target.bind("owl", OWL)
        target.bind("xsd", XSD)
        target.bind("sh", SH)

    def save(self, graph_name: str | None = None) -> list[Path]:
        """Сохраняет указанный именованный граф (или все графы) в kb/*.ttl."""
        names = [graph_name] if graph_name else list(GRAPH_FILES.keys())
        saved: list[Path] = []
        for name in names:
            if name not in GRAPH_FILES:
                raise KeyError(f"Неизвестный именованный граф: {name}")
            g = self.graphs[name]
            self._bind_common_namespaces(g)
            path = self.kb_dir / GRAPH_FILES[name]
            tmp_path = path.with_suffix(".ttl.tmp")
            g.serialize(destination=str(tmp_path), format="turtle")
            tmp_path.replace(path)
            saved.append(path)
        return saved

    def snapshot(self, graph_name: str) -> set[tuple]:
        """Возвращает снимок триплетов именованного графа для отката или diff."""
        return set(self.get_graph(graph_name))

    def restore(self, graph_name: str, triples: Iterable[tuple]) -> None:
        """Восстанавливает содержимое именованного графа из снимка."""
        g = self.get_graph(graph_name)
        g.remove((None, None, None))
        for t in triples:
            g.add(t)

    def uri(self, value: str | URIRef) -> URIRef:
        """Преобразует локальное имя, QName или полный IRI в URIRef."""
        if isinstance(value, URIRef):
            return value
        text = str(value).strip()
        if text.startswith("<") and text.endswith(">"):
            return URIRef(text[1:-1])
        if text.startswith(("http://", "https://", "urn:")):
            return URIRef(text)
        if ":" in text:
            pfx, local = text.split(":", 1)
            for bound_pfx, ns in self.dataset.namespace_manager.namespaces():
                if bound_pfx == pfx:
                    return URIRef(f"{ns}{local}")
            if pfx in ("ex", self._prefix_name):
                return self.EX[local]
        return self.EX[text]

    def qname(self, node: object) -> str:
        """Возвращает компактное представление узла (QName или строку)."""
        if isinstance(node, URIRef):
            s = str(node)
            if s.startswith(self._base_ns_str):
                return f"ex:{s[len(self._base_ns_str):]}"
            if s.startswith(self._sn_ns_str):
                return f"sn:{s[len(self._sn_ns_str):]}"
            try:
                return self.dataset.namespace_manager.qname(node)
            except Exception:
                return s
        if isinstance(node, Literal):
            return str(node)
        return str(node)

    def label(self, node: URIRef, graph_names: tuple[str, ...] = ("frames", "semantic_net", "rules", "scenarios")) -> str:
        """Возвращает человекочитаемую метку rdfs:label (предпочтительно @ru) или QName."""
        for gname in graph_names:
            g = self.graphs.get(gname)
            if g is None:
                continue
            labels = list(g.objects(node, RDFS.label))
            if labels:
                for lbl in labels:
                    if isinstance(lbl, Literal) and lbl.language == "ru":
                        return str(lbl)
                return str(labels[0])
        return self.qname(node)

    def format_triple(self, triple: tuple) -> str:
        s, p, o = triple
        o_str = f'"{o}"' if isinstance(o, Literal) else self.qname(o)
        return f"{self.qname(s)} {self.qname(p)} {o_str}"

    def log_audit(
        self,
        action: str,
        summary: str,
        actor: str = "user",
        added_count: int = 0,
        removed_count: int = 0,
    ) -> dict:
        """Записывает событие изменения в граф audit_log и сохраняет на диск."""
        g = self.get_graph("audit_log")
        event_id = f"AuditEvent_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        event_uri = self.EX[event_id]
        ts = datetime.now(timezone.utc).isoformat()

        g.add((event_uri, RDF.type, self.EX.AuditEvent))
        g.add((event_uri, self.EX.auditAction, Literal(action)))
        g.add((event_uri, self.EX.auditSummary, Literal(summary, lang="ru")))
        g.add((event_uri, self.EX.modifiedBy, Literal(actor)))
        g.add((event_uri, self.EX.createdAt, Literal(ts, datatype=XSD.dateTime)))
        g.add((event_uri, self.EX.addedTriplesCount, Literal(added_count, datatype=XSD.integer)))
        g.add((event_uri, self.EX.removedTriplesCount, Literal(removed_count, datatype=XSD.integer)))

        self.save("audit_log")
        return {
            "id": event_id,
            "action": action,
            "summary": summary,
            "actor": actor,
            "timestamp": ts,
            "added_count": added_count,
            "removed_count": removed_count,
        }

    def get_audit_log(self, limit: int = 50) -> list[dict]:
        """Возвращает последние записи журнала изменений."""
        g = self.get_graph("audit_log")
        events: list[dict] = []
        for s in g.subjects(RDF.type, self.EX.AuditEvent):
            events.append(
                {
                    "id": self.qname(s),
                    "action": str(g.value(s, self.EX.auditAction) or ""),
                    "summary": str(g.value(s, self.EX.auditSummary) or ""),
                    "actor": str(g.value(s, self.EX.modifiedBy) or ""),
                    "timestamp": str(g.value(s, self.EX.createdAt) or ""),
                    "added_count": int(g.value(s, self.EX.addedTriplesCount) or 0),
                    "removed_count": int(g.value(s, self.EX.removedTriplesCount) or 0),
                }
            )
        events.sort(key=lambda item: item["timestamp"], reverse=True)
        return events[:limit]

    def stats(self) -> dict[str, int]:
        """Возвращает количество триплетов в каждом именованном графе."""
        return {name: len(g) for name, g in self.graphs.items()}
