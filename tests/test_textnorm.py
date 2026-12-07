from agentsync.textnorm import cap_text, normalize_text


def test_normalize_strips_diacritics_all_scripts():
    assert normalize_text("Ἀλλά  δέ") == "αλλα δε"
    assert normalize_text("Hrvatske RIJEČI") == "hrvatske rijeci"
    assert normalize_text("Словарь Дворецкого") == "словарь дворецкого"
    assert normalize_text("йод ёж") == normalize_text("ЙОД ЁЖ")


def test_cap_text():
    assert cap_text("abc", 10) == "abc"
    assert cap_text("x" * 25, 10).startswith("x" * 10) and "truncated 15" in cap_text("x" * 25, 10)
