from pa_lang.lsp_server import DocAnalysis, build_server


def test_hints_and_hover(tmp_path):
    (tmp_path / "np_ops.paw").write_text("def sum_array(arr: span[f64]) -> f64:\n    return 0.0\n")
    src = ("import np_ops\n\ndef main():\n    arr = [0.0] * 16\n    x = np_ops.sum_array(arr)\n"
           "    res = []\n    for i in range(8):\n        res.append(i)\n    return 0\n")
    simple = [t for _, _, t in DocAnalysis(src, str(tmp_path / "main.pa")).hints()]
    assert ": list[float]" in simple and ": float" in simple and ": list[int]" in simple
    assert any("[🌉 .paw → float]" in t for t in simple)
    assert not any("flat" in t or "Zero-Heap" in t or "RAII" in t or "memcpy" in t for t in simple)
    da = DocAnalysis(src, str(tmp_path / "main.pa"), detail="detailed")
    labels = [t for _, _, t in da.hints()]
    assert ": list[float, 16] (128B flat)" in labels
    assert any("[🌉 .paw FFI -> float]" in t for t in labels)
    assert any("Zero-Heap" in t for t in labels)
    md = da.hover(3, 5)   # 'arr'
    assert "128 B" in md and "[16 x double]" in md and "complexity" in md
    assert "list[float, 16] (list[f64, 16], 128B, stack)" in md
    scalar = da.hover(4, 4)                  # 'x' (float result of the .paw call)
    assert "float (f64, 8B, stack)" in scalar


def test_server_builds():
    assert build_server() is not None


def test_goto_definition_same_file_and_cross_module(tmp_path):
    fetcher_paw = tmp_path / "data_fetcher.paw"
    fetcher_paw.write_text(
        "def helper() -> int:\n"
        "    return 1\n\n"
        "def fetch_series(n: int) -> list[f64]:\n"
        "    return [0.0] * n\n"
    )
    stats_pa = tmp_path / "stats.pa"
    stats_pa.write_text(
        "SCALE = 2.0\n\n"
        "def mean(xs):\n"
        "    return 0.0\n\n"
        "def median(xs):\n"
        "    return 0.0\n"
    )
    main_pa = tmp_path / "main.pa"
    src = (
        "import data_fetcher\n"                      # 0
        "import stats as st\n"                       # 1
        "from stats import median as med\n"          # 2
        "\n"                                         # 3
        "N = 64\n"                                   # 4
        "WINDOW = 4\n"                               # 5
        "\n"                                         # 6
        "@struct\n"                                  # 7
        "class Sample:\n"                            # 8
        "    val: f64\n"                             # 9
        "\n"                                         # 10
        "def moving_average(xs, w):\n"               # 11
        "    total = 0.0\n"                          # 12
        "    for i in range(w):\n"                   # 13
        "        total += xs[i]\n"                   # 14
        "    return total / w\n"                     # 15
        "\n"                                         # 16
        "def main():\n"                              # 17
        "    data = data_fetcher.fetch_series(N)\n"  # 18
        "    avg = moving_average(data, WINDOW)\n"   # 19
        "    m1 = st.mean(data)\n"                   # 20
        "    m2 = med(data)\n"                       # 21
        "    s = Sample(avg + m1 + m2 + st.SCALE)\n" # 22
        "    # comment with moving_average\n"        # 23
        "    return int(s.val)\n"                    # 24
    )
    main_pa.write_text(src)
    da = DocAnalysis(src, str(main_pa))

    # Same-file function call: `moving_average` on line 19
    loc = da.definition(19, 12)
    assert loc == (str(main_pa), 11, 4, 11, 18)

    # Same-file module constants: `N` (line 18) and `WINDOW` (line 19)
    assert da.definition(18, 38) == (str(main_pa), 4, 0, 4, 1)
    assert da.definition(19, 34) == (str(main_pa), 5, 0, 5, 6)

    # Same-file @struct class: `Sample` on line 22, and struct field `s.val` on line 24
    assert da.definition(22, 10) == (str(main_pa), 8, 6, 8, 12)
    assert da.definition(24, 19) == (str(main_pa), 9, 4, 9, 7)

    # Same-file local variable & parameter inside `moving_average`
    assert da.definition(14, 10) == (str(main_pa), 12, 4, 12, 9)   # `total`
    assert da.definition(15, 20) == (str(main_pa), 11, 23, 11, 24) # param `w`

    # Cross-file .paw function call: `data_fetcher.fetch_series` on line 18
    loc_paw = da.definition(18, 28)
    assert loc_paw == (str(fetcher_paw), 3, 4, 3, 16)

    # Clicking module name `data_fetcher` on call site or `import` line -> line 1 of .paw
    assert da.definition(18, 14) == (str(fetcher_paw), 0, 0, 0, 0)
    assert da.definition(0, 10) == (str(fetcher_paw), 0, 0, 0, 0)

    # Cross-file .pa module via `import stats as st`: `st.mean` & `st.SCALE`
    assert da.definition(20, 13) == (str(stats_pa), 2, 4, 2, 8)
    assert da.definition(22, 36) == (str(stats_pa), 0, 0, 0, 5)
    assert da.definition(1, 10) == (str(stats_pa), 0, 0, 0, 0)

    # Cross-file .pa symbol via `from stats import median as med`
    assert da.definition(21, 10) == (str(stats_pa), 5, 4, 5, 10)
    assert da.definition(2, 7) == (str(stats_pa), 0, 0, 0, 0)     # `stats` in `from stats ...`
    assert da.definition(2, 20) == (str(stats_pa), 5, 4, 5, 10)   # `median` in `from stats import median`

    # Edge cases: builtins, blank lines, comments, out-of-range -> safely return None
    assert da.definition(13, 15) is None  # `range`
    assert da.definition(3, 0) is None    # blank line
    assert da.definition(23, 22) is None  # inside comment
    assert da.definition(999, 0) is None  # out-of-range line


def _labels(items):
    return {label for label, _, _ in items}


def test_completion_scopes_and_members(tmp_path):
    (tmp_path / "stats.pa").write_text(
        "SCALE = 2.0\n\ndef mean(xs, n: int) -> float:\n    return 0.0\n\ndef _hidden():\n    return 0\n")
    (tmp_path / "np_ops.paw").write_text("def sum_array(arr: span[f64]) -> f64:\n    return 0.0\n")
    main = tmp_path / "main.pa"
    src = (
        "import stats\n"                       # 0
        "from stats import mean\n"             # 1
        "\n"                                   # 2
        "@struct\n"                            # 3
        "class Sample:\n"                      # 4
        "    val: f64\n"                       # 5
        "    idx: i32\n"                       # 6
        "\n"                                   # 7
        "LIMIT = 8\n"                          # 8
        "\n"                                   # 9
        "def helper(a, b):\n"                  # 10
        "    return a + b\n"                   # 11
        "\n"                                   # 12
        "def main():\n"                        # 13
        "    s = Sample(1.0, 2)\n"             # 14
        "    count = 0\n"                      # 15
        "    x = st\n"                         # 16
        "    y = stats.\n"                     # 17
        "    z = s.\n"                         # 18
        "    # stats.\n"                       # 19
        "    return 0\n"                       # 20
    )
    main.write_text(src)
    da = DocAnalysis(src, str(main))

    general = da.completions(16, 10)               # `    x = st|`
    kinds = {label: kind for label, kind, _ in general}
    assert kinds["def"] == "keyword" and kinds["float64"] == "type"
    assert kinds["zeroize"] == "intrinsic" and kinds["ct_eq"] == "intrinsic" and kinds["parallel"] == "intrinsic"
    assert kinds["sqrt"] == "builtin" and kinds["range"] == "builtin"
    assert kinds["helper"] == "function" and kinds["Sample"] == "struct" and kinds["LIMIT"] == "constant"
    assert kinds["count"] == "variable" and kinds["s"] == "variable"      # locals of enclosing function
    assert kinds["stats"] == "module" and kinds["mean"] == "function"     # imports

    members = da.completions(17, 14)               # `    y = stats.|`
    assert _labels(members) == {"SCALE", "mean"}                          # private `_hidden` is filtered
    assert dict((l, d) for l, _, d in members)["mean"] == "(xs, n: int) -> float"

    fields = da.completions(18, 10)                # `    z = s.|`
    assert fields == [("val", "field", "f64"), ("idx", "field", "i32")]

    assert da.completions(19, 12) == []            # inside a comment
    assert da.completions(999, 0) == []            # out of range


def test_completion_import_and_decorator_contexts(tmp_path):
    (tmp_path / "stats.pa").write_text("def mean(xs):\n    return 0.0\n\ndef median(xs):\n    return 0.0\n")
    (tmp_path / "np_ops.paw").write_text("def sum_array(arr: span[f64]) -> f64:\n    return 0.0\n")
    main = tmp_path / "main.pa"
    src = "import \nfrom stats import \n@\ndef main():\n    return 0\n"
    da = DocAnalysis(src, str(main))                # syntax-invalid on purpose: completion must still work
    assert da.tree is None

    assert _labels(da.completions(0, 7)) == {"stats", "np_ops", "libpa"} # `import |` -> project + bundled stdlib modules
    assert _labels(da.completions(1, 18)) == {"mean", "median"}          # `from stats import |`
    assert _labels(da.completions(2, 1)) == {"export", "struct", "parallel", "allow_nan"}         # `@|`


def test_completion_recovers_mid_edit_with_half_typed_member(tmp_path):
    (tmp_path / "stats.pa").write_text("def mean(xs):\n    return 0.0\n")
    main = tmp_path / "main.pa"
    src = "import stats\n\ndef main():\n    v = stats.\n    return 0\n"
    da = DocAnalysis(src, str(main))
    assert da.tree is None                          # `stats.` alone is a SyntaxError
    assert _labels(da.completions(3, 14)) == {"mean"}


def test_document_symbols_outline(tmp_path):
    main = tmp_path / "main.pa"
    src = (
        "N = 64\n"                                 # 0
        "RATE: f64 = 0.5\n"                        # 1
        "\n"                                       # 2
        "@struct\n"                                # 3
        "class Sample:\n"                          # 4
        "    val: f64\n"                           # 5
        "    idx: i32\n"                           # 6
        "\n"                                       # 7
        "@export\n"                                # 8
        "def scale(x: f64, k: f64) -> f64:\n"      # 9
        "    return x * k\n"                       # 10
    )
    da = DocAnalysis(src, str(main))
    syms = {s["name"]: s for s in da.symbols()}
    assert list(syms) == ["N", "RATE", "Sample", "scale"]
    assert syms["N"]["kind"] == "constant" and syms["N"]["sel"] == (0, 0, 0, 1)
    assert syms["RATE"]["detail"] == "" and syms["RATE"]["sel"] == (1, 0, 1, 4)
    sample = syms["Sample"]
    assert sample["kind"] == "struct" and sample["sel"] == (4, 6, 4, 12)
    assert [(c["name"], c["detail"], c["kind"]) for c in sample["children"]] == [("val", "f64", "field"), ("idx", "i32", "field")]
    scale = syms["scale"]
    assert scale["kind"] == "function" and scale["detail"] == "(x: f64, k: f64) -> f64"
    assert scale["sel"] == (9, 4, 9, 9) and scale["range"][0] == 9 and scale["range"][2] == 10
    assert DocAnalysis("def broken(:\n", str(main)).symbols() == []


def test_semantic_tokens_distinguish_user_builtin_paw_and_modules(tmp_path):
    from pa_lang.lsp_server import SEM_DECL, SEM_DEFLIB, SEM_MODIFIERS, SEM_PAW, SEM_TYPES
    (tmp_path / "data_fetcher.paw").write_text("def fetch(n: int) -> list[f64]:\n    return [0.0] * n\n")
    (tmp_path / "stats.pa").write_text(
        "@struct\nclass Box:\n    v: f64\n\ndef mean(xs):\n    return 0.0\n")
    main = tmp_path / "main.pa"
    src = (
        "import data_fetcher\n"                          # 0
        "import stats as st\n"                           # 1
        "from stats import mean, Box\n"                  # 2
        "\n"                                             # 3
        "@struct\n"                                      # 4
        "class Sample:\n"                                # 5
        "    val: f64\n"                                 # 6
        "\n"                                             # 7
        "def helper(x):\n"                               # 8
        "    return x\n"                                 # 9
        "\n"                                             # 10
        "def main():\n"                                  # 11
        "    d = data_fetcher.fetch(4)\n"                # 12
        "    a = helper(1)\n"                            # 13
        "    b = st.mean(d)\n"                           # 14
        "    c = mean(d)\n"                              # 15
        "    s = Sample(1.0)\n"                          # 16
        "    n = len(d) + int(a)\n"                      # 17
        "    z = span(d, 0, 2)\n"                        # 18
        "    return 0\n"                                 # 19
    )
    main.write_text(src)
    da = DocAnalysis(src, str(main))
    toks = {(l, c): (SEM_TYPES[t], m) for l, c, _, t, m in da.semantic_tokens()}

    def at(line, needle, nth=0):
        col = -1
        for _ in range(nth + 1):
            col = src.splitlines()[line].index(needle, col + 1)
        return toks.get((line, col))

    assert at(0, "data_fetcher") == ("namespace", 0)
    assert at(1, "stats") == ("namespace", 0)
    assert at(2, "stats") == ("namespace", 0)
    assert at(2, "mean") == ("function", 0)
    assert at(2, "Box") == ("class", 0)
    assert at(5, "Sample") == ("class", SEM_DECL)
    assert at(8, "helper") == ("function", SEM_DECL)
    assert at(11, "main") == ("function", SEM_DECL)
    assert at(12, "data_fetcher") == ("namespace", 0)
    assert at(12, "fetch", 1) == ("function", SEM_PAW)              # .paw bridge call
    assert at(13, "helper") == ("function", 0)                   # same-file user function
    assert at(14, "st") == ("namespace", 0)
    assert at(14, "mean") == ("function", 0)                     # cross-file .pa function
    assert at(15, "mean") == ("function", 0)                     # `from stats import mean`
    assert at(16, "Sample") == ("class", 0)
    assert at(17, "len") == ("function", SEM_DEFLIB)
    assert at(17, "int") == ("function", SEM_DEFLIB)
    assert at(18, "span") is None                                # intrinsic: TextMate keeps it orange
    assert at(13, "a") is None                                   # plain variables untouched

    data = da.semantic_data()
    assert len(data) == 5 * len(da.semantic_tokens()) and data[0] == 0 and data[1] == 7   # `data_fetcher` after "import "
    assert SEM_MODIFIERS == ("declaration", "defaultLibrary", "paw")
    assert DocAnalysis("def broken(:\n", str(main)).semantic_tokens() == []


def test_semantic_tokens_use_utf16_columns(tmp_path):
    src = 'def helper():\n    return 0\n\ndef main():\n    s = "😀"; x = helper()\n    return 0\n'
    da = DocAnalysis(src, str(tmp_path / "main.pa"))
    line = src.splitlines()[4]
    expected = len(line[:line.index("helper")].encode("utf-16-le")) // 2
    assert any(l == 4 and c == expected for l, c, *_ in da.semantic_tokens())


def test_hover_demo_example_is_tiny_clean_and_shows_a_memory_card():
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "examples", "hover_demo", "main.pa")
    src = open(path, encoding="utf-8").read()
    assert len(src.splitlines()) <= 12                      # must fit comfortably in one screenshot
    da = DocAnalysis(src, path)
    assert da.diags == []
    lines = src.splitlines()
    hit = next(i for i, t in enumerate(lines) if t.strip().startswith("prices ="))
    card = da.hover(hit, lines[hit].index("prices"))
    assert "list[float, 16] (list[f64, 16], 128B, stack)" in card
    assert "[16 x double]" in card and "Zero-Heap" in card and "complexity" in card


def test_cross_file_definition_and_completion_via_include_dirs_and_pa_path(tmp_path, monkeypatch):
    inc_dir = tmp_path / "inc"
    inc_dir.mkdir()
    ext_mod = inc_dir / "ext_math.pa"
    ext_mod.write_text("def triple(x):\n    return x * 3\n")

    env_dir = tmp_path / "env_libs"
    env_dir.mkdir()
    pkg_dir = env_dir / "my_pkg"
    pkg_dir.mkdir()
    pkg_init = pkg_dir / "__init__.pa"
    pkg_init.write_text("def answer():\n    return 42\n")
    monkeypatch.setenv("PA_PATH", str(env_dir))

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    main = app_dir / "main.pa"
    src = (
        "import ext_math\n"          # 0
        "import my_pkg\n"            # 1
        "\n"                         # 2
        "def main():\n"              # 3
        "    a = ext_math.triple(2)\n"  # 4
        "    b = my_pkg.answer()\n"     # 5
        "    return a + b\n"         # 6
    )
    main.write_text(src)
    da = DocAnalysis(src, str(main), include_dirs=[str(inc_dir)])
    assert da.diags == []
    assert da.definition(4, 19) == (str(ext_mod), 0, 4, 0, 10)
    assert da.definition(5, 17) == (str(pkg_init), 0, 4, 0, 10)

    # Module completion lists both include_dirs and PA_PATH packages
    da_imp = DocAnalysis("import \n", str(main), include_dirs=[str(inc_dir)])
    assert {"ext_math", "my_pkg"} <= _labels(da_imp.completions(0, 7))
    # Member completion works on modules resolved from include_dirs / PA_PATH
    da_mem = DocAnalysis("import ext_math\ndef main():\n    return ext_math.\n", str(main), include_dirs=[str(inc_dir)])
    assert _labels(da_mem.completions(2, 20)) == {"triple"}


def test_relative_import_definition_and_completion(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.pa").write_text("ROOT_K = 7\n")
    helper = pkg / "helper.pa"
    helper.write_text("def bump(n):\n    return n + 1\n")
    main = pkg / "entry.pa"
    src = (
        "from . import helper\n"      # 0
        "from .helper import bump\n"  # 1
        "\n"                          # 2
        "def main():\n"               # 3
        "    a = helper.bump(1)\n"    # 4
        "    b = bump(a)\n"           # 5
        "    return b\n"              # 6
    )
    main.write_text(src)
    da = DocAnalysis(src, str(main))
    assert da.diags == []
    assert da.definition(0, 16) == (str(helper), 0, 0, 0, 0)
    assert da.definition(1, 8) == (str(helper), 0, 0, 0, 0)
    assert da.definition(1, 22) == (str(helper), 0, 4, 0, 8)
    assert da.definition(4, 17) == (str(helper), 0, 4, 0, 8)
    assert da.definition(5, 10) == (str(helper), 0, 4, 0, 8)

    da_rel = DocAnalysis("from . import \nfrom .helper import \n", str(main))
    assert "helper" in _labels(da_rel.completions(0, 14))
    assert "ROOT_K" in _labels(da_rel.completions(0, 14))
    assert _labels(da_rel.completions(1, 20)) == {"bump"}
