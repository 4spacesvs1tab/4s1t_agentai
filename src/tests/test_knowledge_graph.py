"""
Tests for kb.knowledge_graph.KnowledgeGraphService (C1 coverage sprint).

All tests use a temporary SQLite file DB — no ChromaDB or network.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from kb.knowledge_graph import KnowledgeGraphService, VALID_RELATION_TYPES


# ---------------------------------------------------------------------------
# DB setup
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE kb_entities (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    entity_type TEXT DEFAULT 'person',
    canonical_name TEXT NOT NULL,
    aliases TEXT DEFAULT '[]',
    first_seen TEXT,
    last_seen TEXT,
    mention_count INTEGER DEFAULT 1
);
CREATE TABLE kb_entity_relations (
    id TEXT PRIMARY KEY,
    source_entity TEXT NOT NULL,
    target_entity TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    weight REAL DEFAULT 1.0,
    evidence_count INTEGER DEFAULT 1,
    first_seen TEXT,
    last_seen TEXT
);
CREATE TABLE kb_accounts (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    user_id TEXT,
    domains TEXT,
    active INTEGER DEFAULT 1
);
"""


def _make_db() -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_DDL)
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# Tests: upsert_entity
# ---------------------------------------------------------------------------

class TestUpsertEntity:
    def test_insert_new_entity(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            eid = svc.upsert_entity("Alice", entity_type="person")
            assert isinstance(eid, str)
            entity = svc.get_entity_by_id(eid)
            assert entity is not None
            assert entity["canonical_name"] == "Alice"
        finally:
            os.unlink(path)

    def test_upsert_increments_mention_count(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Alice")
            svc.upsert_entity("Alice")
            entity = svc.get_entity_by_name("Alice")
            assert entity["mention_count"] == 2
        finally:
            os.unlink(path)

    def test_upsert_merges_aliases(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Alice", aliases=["Al"])
            svc.upsert_entity("Alice", aliases=["A"])
            entity = svc.get_entity_by_name("Alice")
            import json
            aliases = json.loads(entity["aliases"])
            assert "Al" in aliases
            assert "A" in aliases
        finally:
            os.unlink(path)

    def test_canonical_name_used_for_dedup(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Alice Smith", canonical_name="Alice")
            svc.upsert_entity("Alice J. Smith", canonical_name="Alice")
            entity = svc.get_entity_by_name("Alice")
            assert entity["mention_count"] == 2
        finally:
            os.unlink(path)

    def test_different_name_adds_name_as_alias(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Al", canonical_name="Alice")
            entity = svc.get_entity_by_name("Alice")
            import json
            aliases = json.loads(entity["aliases"])
            assert "Al" in aliases
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: get_entity_by_name
# ---------------------------------------------------------------------------

class TestGetEntityByName:
    def test_exact_match(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Bob")
            assert svc.get_entity_by_name("Bob") is not None
        finally:
            os.unlink(path)

    def test_case_insensitive(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Central Bank")
            result = svc.get_entity_by_name("central bank")
            assert result is not None
        finally:
            os.unlink(path)

    def test_alias_lookup(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("The CB", canonical_name="Central Bank")
            result = svc.get_entity_by_name("The CB")
            assert result is not None
        finally:
            os.unlink(path)

    def test_unknown_returns_none(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            assert svc.get_entity_by_name("nonexistent_person_xyz") is None
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: fuzzy_resolve_entity
# ---------------------------------------------------------------------------

class TestFuzzyResolveEntity:
    def test_exact_match_returns_none_label(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Alice")
            entity, label = svc.fuzzy_resolve_entity("Alice")
            assert entity is not None
            assert label is None
        finally:
            os.unlink(path)

    def test_fuzzy_match_returns_label(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Central Bank Office")
            entity, label = svc.fuzzy_resolve_entity("Central Bank")
            assert entity is not None
            assert label is not None
            assert "Central Bank" in label
        finally:
            os.unlink(path)

    def test_no_match_returns_none_both(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            entity, label = svc.fuzzy_resolve_entity("xyzzy_unknown_entity")
            assert entity is None
            assert label is None
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: upsert_relation
# ---------------------------------------------------------------------------

class TestUpsertRelation:
    def test_insert_new_relation(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            rel_id = svc.upsert_relation(e1, e2, "mentioned")
            assert isinstance(rel_id, str)
        finally:
            os.unlink(path)

    def test_upsert_increments_evidence_count(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            svc.upsert_relation(e1, e2, "mentioned")
            rel_id = svc.upsert_relation(e1, e2, "mentioned")

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT evidence_count FROM kb_entity_relations WHERE id = ?", (rel_id,)).fetchone()
            conn.close()
            assert row[0] == 2
        finally:
            os.unlink(path)

    def test_invalid_relation_type_normalised_to_mentioned(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            rel_id = svc.upsert_relation(e1, e2, "unknown_type_xyz")

            conn = sqlite3.connect(path)
            row = conn.execute("SELECT relation_type FROM kb_entity_relations WHERE id = ?", (rel_id,)).fetchone()
            conn.close()
            assert row[0] == "mentioned"
        finally:
            os.unlink(path)

    def test_valid_relation_types_constant(self):
        assert "mentioned" in VALID_RELATION_TYPES
        assert "cited" in VALID_RELATION_TYPES
        assert "works_for" in VALID_RELATION_TYPES


# ---------------------------------------------------------------------------
# Tests: get_relations
# ---------------------------------------------------------------------------

class TestGetRelations:
    def test_returns_outbound_relation(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            svc.upsert_relation(e1, e2, "mentioned")

            rels = svc.get_relations(e1, direction="out")
            assert len(rels) == 1
            assert rels[0]["target_entity"] == e2
        finally:
            os.unlink(path)

    def test_returns_inbound_relation(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            svc.upsert_relation(e1, e2, "mentioned")

            rels = svc.get_relations(e2, direction="in")
            assert len(rels) == 1
        finally:
            os.unlink(path)

    def test_direction_both_returns_all(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            e3 = svc.upsert_entity("Carol")
            svc.upsert_relation(e1, e2, "mentioned")
            svc.upsert_relation(e3, e1, "cited")

            rels = svc.get_relations(e1, direction="both")
            assert len(rels) == 2
        finally:
            os.unlink(path)

    def test_filter_by_relation_type(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            svc.upsert_relation(e1, e2, "mentioned")
            svc.upsert_relation(e1, e2, "cited")

            rels = svc.get_relations(e1, relation_type="cited")
            assert len(rels) == 1
            assert rels[0]["relation_type"] == "cited"
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: ensure_account_entity
# ---------------------------------------------------------------------------

class TestEnsureAccountEntity:
    def test_returns_entity_for_existing_account(self):
        path = _make_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute("INSERT INTO kb_accounts (id, display_name, user_id) VALUES ('acc1', 'Test Source', 'user1')")
            conn.commit()
            conn.close()

            svc = KnowledgeGraphService(db_path=path)
            entity_id = svc.ensure_account_entity("acc1")
            assert entity_id is not None
            entity = svc.get_entity_by_id(entity_id)
            assert entity["canonical_name"] == "Test Source"
        finally:
            os.unlink(path)

    def test_returns_none_for_unknown_account(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            result = svc.ensure_account_entity("nonexistent_acc")
            assert result is None
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# Tests: query_graph
# ---------------------------------------------------------------------------

class TestQueryGraph:
    def test_entity_not_found_returns_error(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            result = svc.query_graph("nonexistent_xyz")
            assert result["error"] is not None
            assert result["root_entity"] is None
        finally:
            os.unlink(path)

    def test_single_entity_no_relations(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            svc.upsert_entity("Alice")
            result = svc.query_graph("Alice")
            assert result["error"] is None
            assert result["root_entity"]["canonical_name"] == "Alice"
            assert result["total_relations"] == 0
        finally:
            os.unlink(path)

    def test_bfs_traversal_follows_edges(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            svc.upsert_relation(e1, e2, "mentioned")

            result = svc.query_graph("Alice", max_hops=1)
            assert result["total_entities"] == 2
            assert result["total_relations"] == 1
        finally:
            os.unlink(path)

    def test_result_includes_source_target_names(self):
        path = _make_db()
        try:
            svc = KnowledgeGraphService(db_path=path)
            e1 = svc.upsert_entity("Alice")
            e2 = svc.upsert_entity("Bob")
            svc.upsert_relation(e1, e2, "mentioned")

            result = svc.query_graph("Alice", max_hops=1)
            rel = result["relations"][0]
            assert "source_name" in rel
            assert "target_name" in rel
        finally:
            os.unlink(path)
