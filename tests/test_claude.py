from conftest import load_fixture

from agentsync.sources.claude import discover_claude, parse_claude
from agentsync.sources.model import NMessage, NToolCall

S1 = "claude/-Users-x-p-demo/s1.jsonl"


def test_discover(roots_fixture):
    specs = {(s.session_id, s.kind) for s in discover_claude(roots_fixture)}
    assert ("claude:s1", "lines") in specs and ("claude:s1/agent-a1", "lines") in specs
    assert ("claude:s1", "snapshot") in specs


def test_parse_messages_and_tools():
    p = parse_claude("claude:s1", load_fixture(S1))
    texts = [(i.role, i.text) for i in p.items if isinstance(i, NMessage)]
    assert texts[0] == ("user", "fix the build") and texts[-1] == ("assistant", "Should I commit?")
    tools = [i for i in p.items if isinstance(i, NToolCall)]
    assert tools[0].name == "Bash" and tools[0].is_error is True
    assert ("tool", "build failed: missing semicolon") in texts
    assert any(r == "summary" for r, _ in texts)
    assert p.native_title == "Demo title" and p.cwd == "/Users/x/p/demo" and p.parent_id is None
    assert p.git_branch == "main" and p.entrypoint == "cli" and p.agent == "claude" and p.native_id == "s1"
    assert all(i.ts is not None for i in p.items)


def test_usage_deduplicated_by_message_id():
    p = parse_claude("claude:s1", load_fixture(S1))
    assert len(p.llm_calls) == 2                       # 2 distinct message ids in fixture
    assert sum(c.output_tokens for c in p.llm_calls) == 70     # 50 counted once + 20
    assert p.llm_calls[0].provider == "anthropic" and p.llm_calls[0].cache_read_tokens == 1000


def test_subagent_parent():
    p = parse_claude("claude:s1/agent-a1", load_fixture("claude/-Users-x-p-demo/s1/subagents/agent-a1.jsonl"))
    assert p.parent_id == "claude:s1" and p.native_id == "s1/agent-a1"


def _rec(t, sid, uuid, text, entrypoint="cli"):
    base = {"type": t, "uuid": uuid, "sessionId": sid, "timestamp": "2026-12-01T10:00:00Z",
            "entrypoint": entrypoint, "cwd": "/x"}
    if t == "user":
        return {**base, "message": {"role": "user", "content": text}}
    return {**base, "message": {"role": "assistant", "id": uuid, "model": "m", "content": [{"type": "text", "text": text}]}}


def test_entrypoint_sdk_ts_if_any_record_has_it():
    # bridged copies start with a few `cli` records, then switch to `sdk-ts`
    recs = [_rec("user", "c1", "u1", "hi"), _rec("assistant", "c1", "a1", "yo", "sdk-ts")]
    assert parse_claude("claude:c1", recs).entrypoint == "sdk-ts"


def test_forked_transcript_skips_inherited_records():
    recs = [_rec("user", "orig", "u1", "old prompt"), _rec("assistant", "orig", "a1", "old reply"),
            _rec("user", "fork", "u2", "new prompt"), _rec("assistant", "fork", "a2", "new reply")]
    p = parse_claude("claude:fork", recs, known_sessions={"orig", "fork"})
    assert [i.text for i in p.items] == ["new prompt", "new reply"]
    # if the original transcript is not known (e.g. deleted before ingest), keep everything
    assert len(parse_claude("claude:fork", recs).items) == 4
