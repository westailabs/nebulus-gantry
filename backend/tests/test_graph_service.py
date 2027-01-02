"""
Tests for the Graph Service (NetworkX-based associative memory).

Tests cover:
- Entity extraction from message content
- Adding facts/relationships to the graph
- Querying related entities
- Persistence (save/load)
"""
import json
import os
from datetime import datetime
from pathlib import Path
import pytest
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import backend.models  # noqa: F401
from backend.database import Base
from backend.models.user import User
import backend.services.graph_service as graph_service_module
from backend.services.graph_service import GraphService


@pytest.fixture(autouse=True)
def graph_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(graph_service_module, "_open_session", factory)
    with factory() as db:
        for user_id in (1, 2, 42):
            db.add(User(
                id=user_id, email=f"user{user_id}@example.com", display_name="Test",
                password_hash="test", created_at=datetime(2024, 1, 1),
            ))
        db.commit()
    yield factory
    engine.dispose()


@pytest.fixture
def temp_data_dir(tmp_path, monkeypatch):
    """Create a temporary directory and patch DATA_DIR to use it."""
    monkeypatch.setattr(graph_service_module, "DATA_DIR", str(tmp_path))
    return str(tmp_path)


class TestGraphServiceInit:
    """Tests for GraphService initialization."""

    def test_init_creates_empty_graph_for_new_user(self, temp_data_dir):
        """Test that initialization creates an empty graph for new user."""
        service = GraphService(user_id=42)

        assert service.graph is not None
        assert service.graph.number_of_nodes() == 0
        assert service.graph.number_of_edges() == 0

    def test_init_loads_existing_graph(self, temp_data_dir):
        """Test that initialization loads existing graph from file."""
        # Create a graph file using the current NetworkX node_link format
        graph_data = {
            "directed": True,
            "multigraph": False,
            "graph": {"account_identity": GraphService(42)._account_identity},
            "nodes": [
                {"id": "Alice", "type": "person"},
                {"id": "Project X", "type": "project"}
            ],
            "edges": [
                {"source": "Alice", "target": "Project X", "relationship": "works_on"}
            ]
        }
        graph_file = os.path.join(temp_data_dir, "user_42_graph.json")
        with open(graph_file, "w") as f:
            json.dump(graph_data, f)

        service = GraphService(user_id=42)

        assert service.graph.number_of_nodes() == 2
        assert service.graph.number_of_edges() == 1
        assert "Alice" in service.graph.nodes
        assert "Project X" in service.graph.nodes

    def test_init_creates_data_directory_if_missing(self, temp_data_dir, monkeypatch):
        """Test that initialization creates the data directory if it doesn't exist."""
        data_dir = os.path.join(temp_data_dir, "nonexistent_data")
        monkeypatch.setattr(graph_service_module, "DATA_DIR", data_dir)
        GraphService(user_id=42)
        assert os.path.exists(data_dir)


class TestExtractEntities:
    """Tests for entity extraction from text."""

    def test_extract_capitalized_words(self, temp_data_dir):
        """Test extraction of capitalized words (potential names/entities)."""
        service = GraphService(user_id=1)
        entities = service.extract_entities(
            "I met with Alice and Bob yesterday to discuss the project."
        )

        entity_values = [e["value"] for e in entities]
        assert "Alice" in entity_values
        assert "Bob" in entity_values

    def test_extract_email_addresses(self, temp_data_dir):
        """Test extraction of email addresses."""
        service = GraphService(user_id=1)
        entities = service.extract_entities(
            "Contact me at john.doe@example.com for more info."
        )

        email_entities = [e for e in entities if e["type"] == "email"]
        assert len(email_entities) == 1
        assert email_entities[0]["value"] == "john.doe@example.com"

    def test_extract_urls(self, temp_data_dir):
        """Test extraction of URLs."""
        service = GraphService(user_id=1)
        entities = service.extract_entities(
            "Check out https://github.com/example/repo for the code."
        )

        url_entities = [e for e in entities if e["type"] == "url"]
        assert len(url_entities) == 1
        assert url_entities[0]["value"] == "https://github.com/example/repo"

    def test_extract_multi_word_entities(self, temp_data_dir):
        """Test extraction of multi-word capitalized entities."""
        service = GraphService(user_id=1)
        entities = service.extract_entities(
            "We are working on Project Alpha with the New York team."
        )

        entity_values = [e["value"] for e in entities]
        # Should capture multi-word entities
        assert "Project Alpha" in entity_values or (
            "Project" in entity_values and "Alpha" in entity_values
        )

    def test_extract_ignores_sentence_start_capitalization(self, temp_data_dir):
        """Test that sentence-starting words aren't always extracted as entities."""
        service = GraphService(user_id=1)
        entities = service.extract_entities(
            "The meeting was great. It went well."
        )

        # Common words at sentence start shouldn't be entities
        entity_values = [e["value"] for e in entities]
        assert "The" not in entity_values
        assert "It" not in entity_values

    def test_extract_empty_string(self, temp_data_dir):
        """Test that empty string returns empty list."""
        service = GraphService(user_id=1)
        entities = service.extract_entities("")

        assert entities == []


class TestAddFact:
    """Tests for adding facts/relationships."""

    def test_add_fact_creates_nodes_and_edge(self, temp_data_dir):
        """Test that add_fact creates both nodes and edge."""
        service = GraphService(user_id=1)
        service.add_fact("Alice", "works_with", "Bob")

        assert "Alice" in service.graph.nodes
        assert "Bob" in service.graph.nodes
        assert service.graph.has_edge("Alice", "Bob")

    def test_add_fact_stores_relationship_type(self, temp_data_dir):
        """Test that add_fact stores the relationship type on the edge."""
        service = GraphService(user_id=1)
        service.add_fact("Alice", "manages", "Project X")

        edge_data = service.graph.get_edge_data("Alice", "Project X")
        assert edge_data["relationship"] == "manages"

    def test_add_fact_with_metadata(self, temp_data_dir):
        """Test that add_fact stores metadata on the edge."""
        service = GraphService(user_id=1)
        service.add_fact(
            "Alice", "emailed", "Bob",
            metadata={"timestamp": "2024-01-01", "subject": "Hello"}
        )

        edge_data = service.graph.get_edge_data("Alice", "Bob")
        assert edge_data["timestamp"] == "2024-01-01"
        assert edge_data["subject"] == "Hello"

    def test_add_fact_multiple_relationships(self, temp_data_dir):
        """Test adding multiple facts between same entities updates edge."""
        service = GraphService(user_id=1)
        service.add_fact("Alice", "knows", "Bob")
        service.add_fact("Alice", "works_with", "Bob")

        # Should have edge (latest relationship wins or stored as list)
        assert service.graph.has_edge("Alice", "Bob")


class TestGetRelated:
    """Tests for querying related entities."""

    def test_get_related_returns_direct_connections(self, temp_data_dir):
        """Test that get_related returns directly connected entities."""
        service = GraphService(user_id=1)
        service.add_fact("Alice", "knows", "Bob")
        service.add_fact("Alice", "knows", "Charlie")

        related = service.get_related("Alice")

        assert len(related) == 2
        connected = [r["connected_entity"] for r in related]
        assert "Bob" in connected
        assert "Charlie" in connected

    def test_get_related_includes_relationship_type(self, temp_data_dir):
        """Test that get_related includes relationship type."""
        service = GraphService(user_id=1)
        service.add_fact("Alice", "manages", "Project X")

        related = service.get_related("Alice")

        assert len(related) == 1
        assert related[0]["relationship"] == "manages"
        assert related[0]["connected_entity"] == "Project X"

    def test_get_related_multi_hop(self, temp_data_dir):
        """Test that get_related can traverse multiple hops."""
        service = GraphService(user_id=1)
        service.add_fact("Alice", "knows", "Bob")
        service.add_fact("Bob", "knows", "Charlie")

        # 1 hop should only get Bob
        related_1hop = service.get_related("Alice", hops=1)
        connected_1hop = [r["connected_entity"] for r in related_1hop]
        assert "Bob" in connected_1hop
        assert "Charlie" not in connected_1hop

        # 2 hops should get both Bob and Charlie
        related_2hop = service.get_related("Alice", hops=2)
        connected_2hop = [r["connected_entity"] for r in related_2hop]
        assert "Bob" in connected_2hop
        assert "Charlie" in connected_2hop

    def test_get_related_returns_incoming_edges(self, temp_data_dir):
        """Test that get_related returns entities that point to the entity."""
        service = GraphService(user_id=1)
        service.add_fact("Bob", "reports_to", "Alice")

        related = service.get_related("Alice")

        # Should find Bob even though Alice doesn't point to Bob
        connected = [r["connected_entity"] for r in related]
        assert "Bob" in connected

    def test_get_related_unknown_entity(self, temp_data_dir):
        """Test that get_related returns empty for unknown entity."""
        service = GraphService(user_id=1)

        related = service.get_related("NonExistent")

        assert related == []


class TestSaveLoad:
    """Tests for persistence (save/load)."""

    def test_save_creates_file(self, temp_data_dir):
        """Test that save creates the graph file."""
        service = GraphService(user_id=42)
        service.add_fact("Alice", "knows", "Bob")
        service.save()

        graph_file = os.path.join(temp_data_dir, "user_42_graph.json")
        assert os.path.exists(graph_file)

    def test_save_persists_graph_data(self, temp_data_dir):
        """Test that saved data can be reloaded."""
        # Create and save a graph
        service1 = GraphService(user_id=42)
        service1.add_fact("Alice", "knows", "Bob")
        service1.add_fact("Alice", "manages", "Project X")
        service1.save()

        # Load in a new instance
        service2 = GraphService(user_id=42)

        assert service2.graph.number_of_nodes() == 3
        assert service2.graph.number_of_edges() == 2
        assert "Alice" in service2.graph.nodes
        assert "Bob" in service2.graph.nodes
        assert "Project X" in service2.graph.nodes

    def test_different_users_have_separate_graphs(self, temp_data_dir):
        """Test that different users have isolated graphs."""
        # User 1's graph
        service1 = GraphService(user_id=1)
        service1.add_fact("Alice", "knows", "Bob")
        service1.save()

        # User 2's graph
        service2 = GraphService(user_id=2)
        service2.add_fact("Charlie", "knows", "Dave")
        service2.save()

        # Reload and verify isolation
        reload1 = GraphService(user_id=1)
        reload2 = GraphService(user_id=2)

        assert "Alice" in reload1.graph.nodes
        assert "Charlie" not in reload1.graph.nodes

        assert "Charlie" in reload2.graph.nodes
        assert "Alice" not in reload2.graph.nodes

    @pytest.mark.parametrize("marker", [None, 42, "42", "unrelated-account"])
    def test_legacy_or_wrong_identity_graph_is_not_adopted(self, temp_data_dir, marker):
        graph_file = os.path.join(temp_data_dir, "user_42_graph.json")
        with open(graph_file, "w") as f:
            json.dump({
                "directed": True, "multigraph": False,
                "graph": {} if marker is None else {"account_identity": marker},
                "nodes": [{"id": "Previous owner's secret"}], "edges": [],
            }, f)
        original_bytes = Path(graph_file).read_bytes()
        service = GraphService(42)
        assert service.graph.number_of_nodes() == 0
        # Saving new facts must not stamp or adopt the old file's contents.
        service.add_fact("New", "knows", "Account")
        service.save()
        assert set(GraphService(42).graph.nodes) == {"New", "Account"}
        quarantined = list(Path(temp_data_dir).glob("user_42_graph.json.quarantine-*"))
        assert len(quarantined) == 1
        assert quarantined[0].read_bytes() == original_bytes

    def test_account_id_reuse_rejects_preexisting_verified_graph(self, temp_data_dir, graph_db):
        original = GraphService(42)
        original.add_fact("Previous", "owns", "Secret")
        original.save()
        with graph_db() as db:
            db.delete(db.get(User, 42))
            db.flush()
            db.add(User(
                id=42, email="replacement@example.com", display_name="Replacement",
                password_hash="test", created_at=datetime(2024, 1, 2),
            ))
            db.commit()
        replacement = GraphService(42)
        assert replacement._account_identity != original._account_identity
        assert replacement.get_related("Previous") == []
        with pytest.raises(ValueError, match="unverified account"):
            original.save()

    def test_corrupt_graph_is_preserved_before_new_save(self, temp_data_dir):
        graph_file = Path(temp_data_dir) / "user_42_graph.json"
        graph_file.write_text("unreadable legacy graph")
        service = GraphService(42)
        service.add_fact("New", "knows", "Account")
        service.save()
        quarantined = list(Path(temp_data_dir).glob("user_42_graph.json.quarantine-*"))
        assert quarantined[0].read_text() == "unreadable legacy graph"
        assert set(GraphService(42).graph.nodes) == {"New", "Account"}

    def test_failed_quarantine_does_not_overwrite_legacy_graph(self, temp_data_dir, monkeypatch):
        graph_file = Path(temp_data_dir) / "user_42_graph.json"
        graph_file.write_text("unreadable legacy graph")
        service = GraphService(42)
        monkeypatch.setattr(graph_service_module.os, "rename", MagicMock(side_effect=OSError("Denied")))
        with pytest.raises(OSError, match="Denied"):
            service.save()
        assert graph_file.read_text() == "unreadable legacy graph"

    def test_identity_is_stable_across_profile_and_password_changes(self, temp_data_dir, graph_db):
        service = GraphService(42)
        service.add_fact("Alice", "knows", "Bob")
        service.save()
        with graph_db() as db:
            user = db.get(User, 42)
            user.email = "changed@example.com"
            user.password_hash = "changed"
            user.display_name = "Renamed"
            db.commit()
        assert GraphService(42).get_related("Alice")[0]["connected_entity"] == "Bob"

    @pytest.mark.parametrize("missing_user", [True, False])
    def test_missing_account_or_creation_time_cannot_load_or_save(self, temp_data_dir, graph_db, missing_user):
        service = GraphService(42)
        service.add_fact("Private", "knows", "Data")
        service.save()
        with graph_db() as db:
            user = db.get(User, 42)
            if missing_user:
                db.delete(user)
            else:
                user.created_at = None
            db.commit()
        with patch("backend.services.graph_service.open", create=True) as file_open:
            unverified = GraphService(42)
            assert unverified.graph.number_of_nodes() == 0
            with pytest.raises(ValueError, match="unverified account"):
                unverified.save()
            file_open.assert_not_called()

    def test_sql_error_does_not_read_or_overwrite_existing_graph(self, temp_data_dir, monkeypatch):
        service = GraphService(42)
        service.add_fact("Private", "knows", "Data")
        service.save()
        monkeypatch.setattr(
            graph_service_module, "_open_session",
            MagicMock(side_effect=RuntimeError("SQL unavailable")),
        )
        with patch("backend.services.graph_service.open", create=True) as file_open:
            unverified = GraphService(42)
            assert unverified.get_related("Private") == []
            with pytest.raises(ValueError, match="unverified account"):
                unverified.save()
            file_open.assert_not_called()

    def test_graph_copied_between_accounts_is_rejected(self, temp_data_dir):
        source = GraphService(1)
        source.add_fact("Private", "knows", "Data")
        source.save()
        with open(source._get_graph_path()) as f:
            data = json.load(f)
        with open(os.path.join(temp_data_dir, "user_2_graph.json"), "w") as f:
            json.dump(data, f)
        assert GraphService(2).graph.number_of_nodes() == 0


class TestEntityTypes:
    """Tests for entity type handling."""

    def test_add_fact_sets_entity_types(self, temp_data_dir):
        """Test that entity types can be set when adding facts."""
        service = GraphService(user_id=1)
        service.add_fact(
            "Alice", "works_on", "Project X",
            metadata={"entity1_type": "person", "entity2_type": "project"}
        )

        assert service.graph.nodes["Alice"].get("type") == "person"
        assert service.graph.nodes["Project X"].get("type") == "project"
