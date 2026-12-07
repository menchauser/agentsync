import pytest
from conftest import load_fixture

from agentsync.sources.model import NMessage
from agentsync.sources.pi import discover_pi, parse_pi

MAIN = "pi/--Users-x-p-demo--/2026-12-01T10-00-00-000Z_abc.jsonl"


def test_discover_ignores_artifacts(roots_fixture):
    ids = {s.session_id for s in discover_pi(roots_fixture) if s.kind == "lines"}
    # run1 has a run dir -> its artifact copy is ignored; run2 exists only as an artifact
    assert ids == {"pi:abc", "pi:abc/run1/run-0", "pi:artifact/run2_delegate_0"}


def test_discover_bridge_snapshots(roots_fixture):
    snaps = [s for s in discover_pi(roots_fixture) if s.kind == "snapshot"]
    assert {(s.source, s.path.name, s.session_id) for s in snaps} == {
        ("pi_bridge", "s-1.json", None),
        ("pi", "run2_delegate_0_meta.json", "pi:artifact/run2_delegate_0")}


def test_parse_pi():
    p = parse_pi("pi:abc", load_fixture(MAIN))
    assert p.cwd == "/Users/x/p/demo" and p.agent == "pi" and p.native_id == "abc"
    assert [i.role for i in p.items if isinstance(i, NMessage)] == ["user", "tool", "assistant"]
    assert p.llm_calls[0].provider == "kimi-coding" and p.llm_calls[0].cost_usd == pytest.approx(0.0013)
    assert p.llm_calls[0].output_tokens == 40 and p.llm_calls[0].duration_ms == 1500
    assert p.items[1].name == "bash" and p.items[1].is_error is False
    assert all(i.ts is not None for i in p.items)


def test_child_parent():
    p = parse_pi("pi:abc/run1/run-0", load_fixture("pi/--Users-x-p-demo--/2026-12-01T10-00-00-000Z_abc/run1/run-0/session.jsonl"))
    assert p.parent_id == "pi:abc"


def test_artifact_transcript_parsed():
    recs = load_fixture("pi/--Users-x-p-demo--/subagent-artifacts/run2_delegate_0_transcript.jsonl")
    p = parse_pi("pi:artifact/run2_delegate_0", recs, parent_id="pi:abc")
    assert [(i.role, i.text) for i in p.items if isinstance(i, NMessage)] == [
        ("user", "second opinion please"), ("assistant", "Done reviewing.")]
    assert p.parent_id == "pi:abc" and p.cwd == "/Users/x/p/demo"


def test_compaction_and_session_name():
    recs = load_fixture(MAIN) + [
        {"type": "session_info", "id": "i1", "parentId": "e4", "timestamp": "2026-12-01T10:00:07.000Z", "name": "Old name"},
        {"type": "compaction", "id": "k1", "parentId": "i1", "timestamp": "2026-12-01T10:00:08.000Z",
         "summary": "## Goal\nFix things", "firstKeptEntryId": "e3", "tokensBefore": 1000},
        {"type": "session_info", "id": "i2", "parentId": "k1", "timestamp": "2026-12-01T10:00:09.000Z", "name": "Demo session"},
    ]
    p = parse_pi("pi:abc", recs)
    assert p.native_title == "Demo session"
    assert p.items[-1].role == "summary" and p.items[-1].text == "## Goal\nFix things"
