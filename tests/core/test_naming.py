"""Output naming: templates, collisions, temp siblings (Section 4.7)."""
from __future__ import annotations

from pathlib import Path

import pytest

from offconv.core import naming
from offconv.core.converter import Arity
from offconv.core.naming import Collision, OutputMode, OutputPolicy, PlanContext


def plan(inputs, target, policy=None, arity=Arity.ONE_TO_ONE, reserved=(), roots=None, **kw):
    ctx = PlanContext(inputs=[Path(p) for p in inputs], source_format="txt", target=target, op=None, arity=arity,
                      policy=policy or OutputPolicy(), reserved=set(reserved), roots=roots or [], **kw)
    return naming.plan_outputs(ctx)


def test_expand_template_fields_and_formatting():
    fields = naming.template_fields([Path("C:/x/Ders 1.PPTX")], "pdf", preset="lecture-pdf", n=3)
    assert fields["stem"] == "Ders 1" and fields["ext"] == "pdf" and fields["src_ext"] == "PPTX"
    assert fields["parent"] == "x" and fields["count"] == 1 and fields["n"] == 3
    assert naming.expand_template("{stem}_{target}", fields) == "Ders 1_pdf"
    assert naming.expand_template("{stem}_{index:03d}", {**fields, "index": 7}) == "Ders 1_007"
    # unknown placeholders survive (expanded later by the converter)
    assert naming.expand_template("{stem}_{index:03d}", fields) == "Ders 1_{index:03d}"
    assert naming.expand_template("{stem}-{page}", fields) == "Ders 1-{page}"
    assert naming.expand_template("{date}", fields)[:2] == "20"
    assert naming.template_fields([Path("a.tar.gz")], "zip")["stem"] == "a"


def test_sanitize_component():
    assert naming.sanitize_component('a<b>:c"/d\\e|f?g*h') == "a_b__c__d_e_f_g_h"
    assert naming.sanitize_component("  trailing.  ") == "trailing"
    assert naming.sanitize_component("con") == "con_" and naming.sanitize_component("LPT1.txt") == "LPT1.txt_"
    assert naming.sanitize_component("") == "output"
    assert len(naming.sanitize_component("x" * 500)) == 200
    assert naming.sanitize_relative("folder/sub\\file") == Path("folder", "sub", "file")
    assert naming.sanitize_relative("../evil") == Path("evil")


def test_same_dir_plan_and_rename_against_disk(tmp_path):
    src = tmp_path / "notes.txt"
    src.write_text("x", encoding="utf-8")
    p = plan([src], "pdf")
    assert p.outputs == (tmp_path / "notes.pdf",) and not p.skipped and p.extension == ".pdf"
    (tmp_path / "notes.pdf").write_bytes(b"%PDF")
    (tmp_path / "notes (1).pdf").write_bytes(b"%PDF")
    assert plan([src], "pdf").primary == tmp_path / "notes (2).pdf"


def test_rename_against_batch_reservations(tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("x", encoding="utf-8")
    first = plan([src], "md")
    second = plan([src], "md", reserved=first.outputs)
    assert first.primary == tmp_path / "a.md"
    assert second.primary == tmp_path / "a (1).md"


def test_overwrite_and_skip_policies(tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("x", encoding="utf-8")
    (tmp_path / "a.md").write_text("old", encoding="utf-8")
    assert plan([src], "md", OutputPolicy(collision=Collision.OVERWRITE)).primary == tmp_path / "a.md"
    skipped = plan([src], "md", OutputPolicy(collision=Collision.SKIP))
    assert skipped.skipped and skipped.reason == "job.output_exists" and skipped.primary == tmp_path / "a.md"
    assert not plan([src], "pdf", OutputPolicy(collision=Collision.SKIP)).skipped


def test_never_overwrite_an_input(tmp_path):
    src = tmp_path / "photo.jpg"
    src.write_bytes(b"\xff\xd8\xff")
    p = plan([src], "jpg", OutputPolicy(collision=Collision.OVERWRITE))
    assert p.primary == tmp_path / "photo (1).jpg"


def test_subdir_fixed_dir_and_mirror_tree(tmp_path):
    root = tmp_path / "drop"
    src = root / "sub" / "deep" / "file.txt"
    src.parent.mkdir(parents=True)
    src.write_text("x", encoding="utf-8")
    sub = plan([src], "pdf", OutputPolicy(mode=OutputMode.SUBDIR, subdir_name="converted"))
    assert sub.primary == src.parent / "converted" / "file.pdf"
    mirrored = plan([src], "pdf", OutputPolicy(mode=OutputMode.SUBDIR), roots=[root])
    assert mirrored.primary == root / "converted" / "sub" / "deep" / "file.pdf"
    out = tmp_path / "out"
    fixed = plan([src], "pdf", OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=out), roots=[root])
    assert fixed.primary == out / "sub" / "deep" / "file.pdf"
    flat = plan([src], "pdf", OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=out, mirror_tree=False), roots=[root])
    assert flat.primary == out / "file.pdf"
    same = plan([src], "pdf", OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=out))
    assert same.primary == out / "file.pdf"


def test_templates_and_many_to_one(tmp_path):
    a, b = tmp_path / "first.txt", tmp_path / "second.txt"
    a.write_text("a", encoding="utf-8")
    b.write_text("b", encoding="utf-8")
    p = plan([a, b], "pdf", arity=Arity.MANY_TO_ONE)
    assert p.primary == tmp_path / "first_merged.pdf"
    p = plan([a, b], "pdf", OutputPolicy(combine_template="{first_stem}+{count}"), arity=Arity.MANY_TO_ONE)
    assert p.primary == tmp_path / "first+2.pdf"
    p = plan([a], "pdf", OutputPolicy(template="{parent}-{stem}.{src_ext}"))
    assert p.primary.name == f"{tmp_path.name}-first.txt.pdf"
    p = plan([a], "pdf", OutputPolicy(template="{stem}_{preset}"), preset_id="word-pdf")
    assert p.primary.name == "first_word-pdf.pdf"


def test_one_to_many_plan(tmp_path):
    src = tmp_path / "deck.pdf"
    src.write_bytes(b"%PDF")
    p = plan([src], "png", arity=Arity.ONE_TO_MANY)
    assert p.directory == tmp_path / "deck_png" and p.outputs == (p.directory,)
    assert p.file_template == "{stem}_{index:03d}" and p.extension == ".png"
    assert p.multi_name(3) == "deck_003.png"
    assert p.multi_name(1, page=9) == "deck_001.png"
    # a multi_template without a "/" only renames the files; the folder keeps the default template
    custom = plan([src], "png", OutputPolicy(multi_template="{stem}-p{page}"), arity=Arity.ONE_TO_MANY)
    assert custom.directory == tmp_path / "deck_png" and custom.multi_name(2, page=5) == "deck-p5.png"
    # an explicit folder part is honoured (folder/file, sub-folders allowed)
    both = plan([src], "png", OutputPolicy(multi_template="{stem} pages/{stem}-{index}"), arity=Arity.ONE_TO_MANY)
    assert both.directory == tmp_path / "deck pages" and both.multi_name(4) == "deck-4.png"


def test_one_to_many_folder_collisions(tmp_path):
    """4.7: the collision policy applies to the output folder exactly like to a file, whatever the template."""
    src = tmp_path / "deck.pdf"
    src.write_bytes(b"%PDF")
    (tmp_path / "deck_png").mkdir()
    assert plan([src], "png", arity=Arity.ONE_TO_MANY).directory == tmp_path / "deck_png (1)"
    custom = plan([src], "png", OutputPolicy(multi_template="{stem}-p{page}"), arity=Arity.ONE_TO_MANY)
    assert custom.directory == tmp_path / "deck_png (1)"      # same folder name -> same collision decision
    assert custom.file_template == "{stem}-p{page}"
    skipped = plan([src], "png", OutputPolicy(collision=Collision.SKIP), arity=Arity.ONE_TO_MANY)
    assert skipped.skipped and skipped.reason == "job.output_exists"
    assert skipped.directory == tmp_path / "deck_png"
    over = plan([src], "png", OutputPolicy(collision=Collision.OVERWRITE), arity=Arity.ONE_TO_MANY)
    assert not over.skipped and over.directory == tmp_path / "deck_png"
    reserved = plan([src], "png", arity=Arity.ONE_TO_MANY, reserved={tmp_path / "deck_png (1)"})
    assert reserved.directory == tmp_path / "deck_png (2)"


def test_unicode_and_long_paths(tmp_path):
    folder = tmp_path / "İnsan-Bilgisayar Etkileşimi"
    folder.mkdir()
    src = folder / "ders 1 (kopya).pptx"
    src.write_bytes(b"PK")
    p = plan([src], "pdf")
    assert p.primary == folder / "ders 1 (kopya).pdf"
    deep = Path("C:/" + "/".join(["ç" * 60] * 5)) / ("ş" * 80 + ".docx")
    assert len(str(deep)) > 260
    p = plan([deep], "pdf", exists=lambda _p: False)
    assert p.primary.parent == deep.parent and p.primary.name == "ş" * 80 + ".pdf"


def test_temp_siblings():
    final = Path("C:/out/Report v2.pdf")
    temp = naming.temp_sibling(final, "ab12cd34")
    assert temp == Path("C:/out/Report v2.offconv-tmp-ab12cd34.pdf")
    assert naming.is_temp_path(temp) and naming.is_temp_path(temp, "ab12cd34") and not naming.is_temp_path(final)
    assert naming.temp_sibling(Path("C:/out/a.tar.gz"), "x1") == Path("C:/out/a.offconv-tmp-x1.gz")
    assert naming.temp_dir_sibling(Path("C:/out/deck_png"), "x1") == Path("C:/out/deck_png.offconv-tmp-x1")
    assert naming.rename_candidate(Path("C:/a.tar.gz"), 2) == Path("C:/a (2).tar.gz")


def test_find_temp_paths(tmp_path):
    (tmp_path / "a.offconv-tmp-j1.pdf").write_bytes(b"x")
    (tmp_path / "b.offconv-tmp-j2.pdf").write_bytes(b"x")
    (tmp_path / "keep.pdf").write_bytes(b"x")
    assert {p.name for p in naming.find_temp_paths(tmp_path)} == {"a.offconv-tmp-j1.pdf", "b.offconv-tmp-j2.pdf"}
    assert [p.name for p in naming.find_temp_paths(tmp_path, "j1")] == ["a.offconv-tmp-j1.pdf"]
    assert naming.find_temp_paths(tmp_path / "missing") == []


def test_policy_round_trip():
    policy = OutputPolicy(mode=OutputMode.FIXED_DIR, base_dir=Path("C:/out"), collision=Collision.SKIP)
    again = OutputPolicy.from_dict(policy.to_dict())
    assert again == policy
    assert OutputPolicy.from_dict({"mode": "weird", "collision": "?"}) == OutputPolicy()
    assert OutputPolicy.from_dict(None) == OutputPolicy()


@pytest.mark.parametrize("candidate, n, expected", [
    ("a.pdf", 1, "a (1).pdf"), ("a", 3, "a (3)"), ("archive.tar.gz", 1, "archive (1).tar.gz"),
])
def test_rename_candidate(candidate, n, expected):
    assert naming.rename_candidate(Path(candidate), n).name == expected
