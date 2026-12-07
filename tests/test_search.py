from datetime import datetime, timedelta, timezone

from helpers import add_message, add_session

from agentsync.web.queries import SearchParams, search, session_matches

NOW = datetime.now(timezone.utc)
T = NOW - timedelta(days=1)


def ids(res):
    return [h.session_id for h in res.hits]


def test_accent_insensitive(db):
    add_session(db, "pi:g", T, title="Greek")
    add_message(db, "pi:g", 0, "assistant", "Διαφορά δέ και ἀλλά")
    assert ids(search(db, SearchParams(q="αλλα"), NOW)) == ["pi:g"]
    assert ids(search(db, SearchParams(q="ἀλλά"), NOW)) == ["pi:g"]
    add_session(db, "pi:h", T)
    add_message(db, "pi:h", 0, "user", "Hrvatske riječi")
    assert ids(search(db, SearchParams(q="rijeci"), NOW)) == ["pi:h"]


def test_phrase_and_exclusion(db):
    add_session(db, "pi:a", T); add_message(db, "pi:a", 0, "user", "make anki cards")
    add_session(db, "pi:b", T); add_message(db, "pi:b", 0, "user", "cards for anki hyper tts")
    assert ids(search(db, SearchParams(q='"anki cards"'), NOW)) == ["pi:a"]
    assert ids(search(db, SearchParams(q="anki -hyper"), NOW)) == ["pi:a"]


def test_partial_word(db):
    add_session(db, "pi:a", T); add_message(db, "pi:a", 0, "assistant", "AnkiConnect is installed")
    assert ids(search(db, SearchParams(q="ankiconn"), NOW)) == ["pi:a"]


def test_tool_output_off_by_default(db):
    add_session(db, "pi:a", T); add_message(db, "pi:a", 0, "tool", "zebrafish output")
    assert ids(search(db, SearchParams(q="zebrafish"), NOW)) == []
    assert ids(search(db, SearchParams(q="zebrafish", tools=True), NOW)) == ["pi:a"]
    add_message(db, "pi:a", 1, "user", "zebrafish prompt")
    assert ids(search(db, SearchParams(q="zebrafish", prompts=False), NOW)) == []


def test_copies_merged_and_counted_once(db):
    add_session(db, "pi:abc", T, title="Main")
    add_session(db, "claude:copy", T, dup="pi:abc")
    pid = add_message(db, "pi:abc", 0, "assistant", "AnkiConnect cannot edit settings")
    add_message(db, "claude:copy", 0, "assistant", "AnkiConnect cannot edit settings")
    res = search(db, SearchParams(q="ankiconnect"), NOW)
    assert ids(res) == ["pi:abc"] and res.hits[0].match_count == 1 and res.hits[0].agents == ["pi", "claude"]
    assert res.hits[0].snippets[0].message_id == pid          # prefers the primary's own message
    assert res.total_sessions == 1 and res.total_matches == 1


def test_child_hits_attributed_to_parent(db):
    add_session(db, "pi:p", T, title="Parent")
    add_session(db, "pi:p/r/run-0", T, parent="pi:p")
    add_session(db, "claude:cc", T, dup="pi:p/r/run-0")
    add_message(db, "pi:p/r/run-0", 0, "assistant", "found the quokka")
    add_message(db, "claude:cc", 0, "assistant", "another quokka line")
    res = search(db, SearchParams(q="quokka"), NOW)
    assert ids(res) == ["pi:p"] and res.hits[0].match_count == 2


def test_filters_and_sort(db):
    add_session(db, "pi:old", NOW - timedelta(days=10), project="A")
    add_message(db, "pi:old", 0, "user", "llama llama llama")
    add_session(db, "claude:new", NOW - timedelta(hours=1), project="B")
    add_message(db, "claude:new", 0, "user", "one llama")
    assert ids(search(db, SearchParams(q="llama", days=3), NOW)) == ["claude:new"]
    assert ids(search(db, SearchParams(q="llama", agent="pi"), NOW)) == ["pi:old"]
    assert ids(search(db, SearchParams(q="llama", project="B"), NOW)) == ["claude:new"]
    assert ids(search(db, SearchParams(q="llama", sort="date"), NOW)) == ["claude:new", "pi:old"]


def test_excluded_sessions_hidden(db):
    add_session(db, "claude:summ", T, excluded=True)
    add_message(db, "claude:summ", 0, "user", "secretword")
    assert ids(search(db, SearchParams(q="secretword"), NOW)) == []


def test_session_matches_lists_all(db):
    add_session(db, "pi:a", T)
    for i in range(5):
        add_message(db, "pi:a", i, "assistant", f"walrus number {i}")
    res = search(db, SearchParams(q="walrus"), NOW)
    assert res.hits[0].match_count == 5 and len(res.hits[0].snippets) == 2
    assert len(session_matches(db, "pi:a", SearchParams(q="walrus"))) == 5


def test_search_odd_queries(client, db):
    add_session(db, "pi:a", T); add_message(db, "pi:a", 0, "user", "riječi a'b 100% done")
    for q in ['"unbalanced', '!!!', '', '   ', 'riječi', "a'b", '%_%', 'or', '-', '""', "&|!:*"]:
        assert client.get("/search", params={"q": q}).status_code == 200, q
    assert "pi:a" in client.get("/search", params={"q": "riječi"}).text


def test_search_page_and_matches_partial(client, db):
    add_session(db, "pi:a", T, title="Walrus session")
    mid = add_message(db, "pi:a", 0, "assistant", "the walrus sleeps")
    r = client.get("/search", params={"q": "walrus"})
    assert "Walrus session" in r.text and "<mark>walrus</mark>" in r.text and f"/s/pi:a?m={mid}#m{mid}" in r.text
    assert "1 session" in r.text
    p = client.get("/search/matches", params={"session": "pi:a", "q": "walrus"})
    assert p.status_code == 200 and "<mark>walrus</mark>" in p.text


def test_show_all_link_is_swapped_by_htmx_not_removed_inline(client, db):
    # an inline onclick that removes the link detaches it before htmx fires the request
    add_session(db, "pi:a", T)
    for i in range(4):
        add_message(db, "pi:a", i, "assistant", f"walrus number {i}")
    t = client.get("/search", params={"q": "walrus"}).text
    assert "Show all 4 matches" in t and "this.remove()" not in t
    assert 'hx-target="closest .hitbody"' in t and 'class="hitbody"' in t


def test_summary_text_is_searched(db):
    add_session(db, "pi:s", T, summary={"description": "Telegram history import",
                                        "summary": "Recovered chats from a deleted account."})
    add_message(db, "pi:s", 0, "user", "помоги с экспортом")
    res = search(db, SearchParams(q="telegram"), NOW)
    assert ids(res) == ["pi:s"] and res.hits[0].snippets[0].role == "description"
    assert ids(search(db, SearchParams(q="deleted account"), NOW)) == ["pi:s"]
