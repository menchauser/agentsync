import json

from conftest import FIXTURES, load_fixture

from agentsync.sources.kimi import discover_kimi, parse_kimi
from agentsync.sources.model import NMessage, NToolCall

CONV = "kimi/home/sessions/wd_10-00-00-aaaa_bbbb/conv-1"


def _load():
    records = load_fixture(f"{CONV}/agents/main/wire.jsonl")
    state = json.loads((FIXTURES / CONV / "state.json").read_text())
    titles = json.loads((FIXTURES / "kimi/agent/conversation-titles.json").read_text())
    return records, state, titles


def test_discover_skips_ctitle(roots_fixture):
    specs = discover_kimi(roots_fixture)
    assert {s.session_id for s in specs if s.kind == "lines"} == {"kimi:conv-1"}
    snaps = {(s.path.name, s.session_id) for s in specs if s.kind == "snapshot"}
    assert snaps == {("state.json", "kimi:conv-1"), ("session_index.jsonl", None),
                     ("conversation-titles.json", None)}


def test_parse_kimi():
    records, state, titles = _load()
    p = parse_kimi("kimi:conv-1", records, state, titles)
    msgs = [i for i in p.items if isinstance(i, NMessage)]
    assert msgs[0].role == "user" and not msgs[0].text.startswith("<meta")
    assert msgs[0].text == "Compare Greek grammar books"
    assert [m.role for m in msgs] == ["user", "tool", "assistant"]
    assert msgs[-1].model == "k3d1-agent"
    tools = [i for i in p.items if isinstance(i, NToolCall)]
    assert len(tools) == 1 and tools[0].name == "WebSearch" and "greek grammar" in tools[0].input_summary
    assert p.native_title == "Comparing Grammar Books" and p.llm_calls[0].model == "k3d1-agent"
    assert p.llm_calls[0].input_tokens == 974 and p.llm_calls[0].cache_read_tokens == 20480
    assert p.cwd.endswith("10-00-00-aaaa") and p.agent == "kimi" and p.native_id == "conv-1"


def test_parse_kimi_without_state():
    records, _, _ = _load()
    p = parse_kimi("kimi:conv-1", records, None, None)
    assert p.native_title is None and p.cwd is None and len(p.items) == 4
