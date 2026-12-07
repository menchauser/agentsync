from agentsync.web.snippets import make_snippets


def test_snippet_marks_accented_word():
    assert "<mark>ἀλλά</mark>" in make_snippets("δέ και ἀλλά τι", "αλλα")[0]


def test_snippet_escapes_html_and_windows():
    text = "<b>" + "word " * 100 + "AnkiConnect here " + "tail " * 100
    s = make_snippets(text, "ankiconnect", width=60)[0]
    assert "<mark>AnkiConnect</mark>" in s and "<b>" not in s and s.startswith("…") and s.endswith("…")
    assert len(s) < 200


def test_snippet_partial_word_and_phrase():
    assert "<mark>AnkiConnect</mark>" in make_snippets("use AnkiConnect now", "ankiconn")[0]
    s = make_snippets("make anki cards today", '"anki cards"')[0]
    assert "<mark>anki</mark> <mark>cards</mark>" in s


def test_snippet_excluded_term_not_marked():
    s = make_snippets("anki and hyper", "anki -hyper")[0]
    assert "<mark>anki</mark>" in s and "<mark>hyper</mark>" not in s


def test_snippet_multiple_and_no_match():
    text = "alpha " + "x " * 200 + "alpha " + "y " * 200 + "alpha"
    assert len(make_snippets(text, "alpha", width=40, max_snippets=2)) == 2
    assert make_snippets("nothing here", "%_%") == ["nothing here"]


def test_snippet_collapses_blank_lines():
    assert make_snippets("a\n\n\nalpha\n\nb", "alpha")[0] == "a\n<mark>alpha</mark>\nb"
