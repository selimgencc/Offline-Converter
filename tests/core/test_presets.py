"""Preset tests (DESIGN 4.8 / 6.7 / 9.2): the built-in file, user overrides, validation, import/export."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from offconv.core import formats as F
from offconv.core.formats import FOLDER, Category
from offconv.core.naming import Collision, OutputMode, OutputPolicy
from offconv.core.options import SHARED_KEYS, OptionSpec, OptionsSchema
from offconv.core.presets import BUILTIN_FILE, Preset, PresetError, PresetStore, load_builtin
from offconv.core.registry import ConverterRegistry

# The converter modules of DESIGN section 3; a preset may only mention these ids.
CONVERTER_IDS = frozenset({
    "office_word", "office_powerpoint", "office_excel", "office_mupdf",
    "pdf_ops", "pdf_render", "pdf_text", "pdf_from",
    "images", "media_video", "media_audio", "media_subtitles",
    "text_markup", "data_tabular", "data_tree", "archives", "fonts",
})

# Section 6.7 display order.
BUILTIN_ORDER = [
    "lecture-pdf", "handout-6", "notes-pdf", "avi-mp4", "heic-jpg", "word-pdf", "excel-pdf",
    "pdf-email", "images-one-pdf", "pdf-png-200", "web-image", "whatsapp-video", "telegram-video",
    "web-video", "archive-video", "remux-mp4", "gif-from-video", "extract-mp3", "voice-memo",
    "csv-xlsx", "json-yaml", "md-pdf", "zip-it", "extract-here", "epub-pdf", "srt-vtt",
]

# Shared vocabulary of Section 4.2: whenever a preset uses one of these keys the value must stay
# inside the documented domain, and a synonym of a shared key is never acceptable.
SHARED_DOMAINS: dict[str, object] = {
    "quality": lambda v: isinstance(v, int) and 1 <= v <= 100,
    "lossless": lambda v: isinstance(v, bool),
    "dpi": lambda v: isinstance(v, int) and v > 0,
    "pages": lambda v: isinstance(v, str),
    "resize_mode": lambda v: v in ("none", "fit", "percent", "exact", "long_edge"),
    "width": lambda v: isinstance(v, int) and v > 0,
    "height": lambda v: isinstance(v, int) and v > 0,
    "percent": lambda v: isinstance(v, (int, float)) and v > 0,
    "keep_metadata": lambda v: isinstance(v, bool),
    "grayscale": lambda v: isinstance(v, bool),
    "page_size": lambda v: v in ("auto", "a4", "letter", "a5"),
    "orientation": lambda v: v in ("auto", "portrait", "landscape"),
    "margin_mm": lambda v: isinstance(v, (int, float)) and v >= 0,
    "mode": lambda v: v in ("crf", "bitrate", "size"),
    "crf": lambda v: isinstance(v, int) and 0 <= v <= 63,
    "bitrate_kbps": lambda v: isinstance(v, int) and v > 0,
    "target_size_mb": lambda v: isinstance(v, (int, float)) and v > 0,
    "resolution": lambda v: str(v) in ("keep", "2160", "1080", "720", "480", "custom"),
    "fps": lambda v: isinstance(v, (int, float)) and v > 0,
    "audio_bitrate_kbps": lambda v: isinstance(v, int) and v > 0,
    "sample_rate": lambda v: isinstance(v, int) and v > 0,
    "channels": lambda v: v in ("mono", "stereo", "keep", 1, 2),
    "normalize": lambda v: isinstance(v, bool),
    "header": lambda v: isinstance(v, bool),
    "sort_keys": lambda v: isinstance(v, bool),
    "level": lambda v: isinstance(v, (int, str)),
}

# A preset must never invent a private name for something the shared vocabulary already covers.
FORBIDDEN_SYNONYMS = {
    "jpeg_quality": "quality", "compression": "quality", "q": "quality",
    "resolution_dpi": "dpi", "page_range": "pages", "res": "resolution",
    "audio_bitrate": "audio_bitrate_kbps", "bitrate": "bitrate_kbps", "vbitrate": "bitrate_kbps",
    "charset": "encoding", "enc": "encoding", "pwd": "password", "passwd": "password",
    "size_mb": "target_size_mb", "framerate": "fps", "keep_exif": "keep_metadata",
}

_KEY_RE = re.compile(r"[a-z][a-z0-9_]*")


@pytest.fixture(scope="module")
def builtins() -> list[Preset]:
    return load_builtin()


@pytest.fixture
def registry(fake_backends, fake_converters) -> ConverterRegistry:
    """A registry whose ``images`` converter has a small, real-looking schema."""
    reg = ConverterRegistry(fake_backends)
    schema = OptionsSchema([
        OptionSpec("quality", "int", 85, "opt.quality", min=1, max=100),
        OptionSpec("keep_metadata", "bool", True, "opt.keep_metadata"),
    ])
    reg.register(fake_converters.make("images", ["heic", "png"], "jpg", options=schema))
    reg.register(fake_converters.make("pdf_render", ["pdf"], "png",
                                      options=OptionsSchema([OptionSpec("dpi", "int", 150, "opt.dpi",
                                                                        min=12, max=1200)])))
    return reg


def user_preset(path: Path, **fields) -> Path:
    data = {"id": "web-image", "name": {"en": "My web image", "tr": "Web görselim"},
            "target": "webp", "options": {"images": {"quality": 55}}}
    data.update(fields)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# The built-in file
# --------------------------------------------------------------------------- #

def test_the_builtin_file_ships_with_the_package() -> None:
    assert BUILTIN_FILE.is_file()
    data = json.loads(BUILTIN_FILE.read_text(encoding="utf-8"))
    assert data["schema"] == 1
    assert isinstance(data["presets"], list) and data["presets"]


def test_the_builtin_file_loads_in_display_order(builtins) -> None:
    assert [p.id for p in builtins] == BUILTIN_ORDER


def test_builtin_ids_are_unique(builtins) -> None:
    ids = [p.id for p in builtins]
    assert len(ids) == len(set(ids))


def test_builtin_hotkeys_are_unique_and_within_one_to_nine(builtins) -> None:
    hotkeys = [p.hotkey for p in builtins if p.hotkey is not None]
    assert hotkeys == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert [p.hotkey for p in builtins[:9]] == list(range(1, 10))
    assert all(p.hotkey is None for p in builtins[9:])


def test_builtins_are_flagged_and_pinned_as_designed(builtins) -> None:
    assert all(p.builtin for p in builtins)
    assert [p.id for p in builtins if p.pinned] == ["lecture-pdf", "handout-6", "avi-mp4", "heic-jpg"]


def test_every_builtin_targets_a_known_format(builtins) -> None:
    for preset in builtins:
        assert F.is_known(preset.target) or preset.target == FOLDER, preset.id


def test_every_builtin_category_is_a_real_category(builtins) -> None:
    valid = {c.value for c in Category}
    for preset in builtins:
        assert set(preset.categories) <= valid, preset.id


def test_every_builtin_has_both_languages(builtins) -> None:
    for preset in builtins:
        assert set(preset.name) >= {"tr", "en"}, preset.id
        assert preset.name["tr"] and preset.name["en"]
        assert preset.icon, preset.id


def test_builtin_options_only_reference_the_designed_converters(builtins) -> None:
    for preset in builtins:
        for cid in preset.options:
            assert cid in CONVERTER_IDS, f"{preset.id} references unknown converter {cid!r}"


def test_builtin_option_keys_use_the_shared_vocabulary(builtins) -> None:
    """Keys are snake_case, shared keys keep their documented domain and synonyms are refused."""
    for preset in builtins:
        for cid, values in preset.options.items():
            for key, value in values.items():
                assert _KEY_RE.fullmatch(key), f"{preset.id}/{cid}: {key!r} is not snake_case"
                assert key not in FORBIDDEN_SYNONYMS, (
                    f"{preset.id}/{cid}: use the shared key {FORBIDDEN_SYNONYMS[key]!r} instead of {key!r}")
                check = SHARED_DOMAINS.get(key)
                if check is not None:
                    assert check(value), f"{preset.id}/{cid}: {key}={value!r} is outside the 4.2 domain"


def test_the_shared_domains_cover_the_shared_keys() -> None:
    """Guard the guard: every key we constrain really is part of the Section 4.2 vocabulary."""
    assert set(SHARED_DOMAINS) <= set(SHARED_KEYS)
    assert set(FORBIDDEN_SYNONYMS.values()) <= set(SHARED_KEYS)


def test_a_few_named_builtins_carry_their_designed_options(builtins) -> None:
    by_id = {p.id: p for p in builtins}
    assert by_id["handout-6"].options["office_powerpoint"]["handout_slides"] == 6
    assert by_id["heic-jpg"].options["images"]["quality"] == 90
    assert by_id["avi-mp4"].options["media_video"]["crf"] == 23
    assert by_id["pdf-email"].op == "compress"
    assert by_id["images-one-pdf"].combine is True
    assert by_id["zip-it"].combine is True
    assert by_id["extract-here"].target == FOLDER and by_id["extract-here"].op == "extract"
    assert by_id["images-one-pdf"].applies_to(Category.IMAGE)
    assert by_id["zip-it"].applies_to(Category.VIDEO)   # no categories == every category


def test_validating_the_builtins_keeps_options_of_converters_that_are_not_loaded(registry) -> None:
    """Validation never raises, and a preset survives a build where its converter is missing."""
    for preset in load_builtin():            # a fresh copy: validate() rewrites options in place
        before = {cid: dict(values) for cid, values in preset.options.items()}
        warnings = PresetStore.validate(preset, registry)
        for cid, values in before.items():
            if registry.has(cid):
                continue
            assert preset.options[cid] == values
            assert any(f"converter {cid!r} is not loaded" in w for w in warnings)


# --------------------------------------------------------------------------- #
# Preset.from_dict
# --------------------------------------------------------------------------- #

def test_a_minimal_preset_is_accepted() -> None:
    preset = Preset.from_dict({"id": "my-preset", "name": "Benim ayarım", "target": "pdf"})
    assert preset.name == {"en": "Benim ayarım", "tr": "Benim ayarım"}
    assert preset.display_name("en") == "Benim ayarım"
    assert preset.op is None and preset.options == {} and preset.output is None
    assert preset.builtin is False and preset.hotkey is None


@pytest.mark.parametrize("data", [
    {"name": "x", "target": "pdf"},                                   # no id
    {"id": "Bad Id", "name": "x", "target": "pdf"},                   # not slug-shaped
    {"id": "ok", "target": "pdf"},                                    # no name
    {"id": "ok", "name": "x"},                                        # no target
    {"id": "ok", "name": "x", "target": "not-a-format"},              # unknown target
    {"id": "ok", "name": "x", "target": "pdf", "categories": "image"},   # not a list
    {"id": "ok", "name": "x", "target": "pdf", "categories": ["nope"]},  # unknown category
    {"id": "ok", "name": "x", "target": "pdf", "options": {"images": 1}},  # options not objects
    {"id": "ok", "name": "x", "target": "pdf", "options": ["images"]},     # options not a mapping
])
def test_malformed_presets_are_rejected(data) -> None:
    with pytest.raises(PresetError):
        Preset.from_dict(data)


def test_a_non_object_preset_is_rejected() -> None:
    with pytest.raises(PresetError):
        Preset.from_dict(["not", "a", "preset"])  # type: ignore[arg-type]


def test_an_out_of_range_hotkey_is_dropped() -> None:
    assert Preset.from_dict({"id": "a", "name": "x", "target": "pdf", "hotkey": 12}).hotkey is None
    assert Preset.from_dict({"id": "a", "name": "x", "target": "pdf", "hotkey": 0}).hotkey is None
    assert Preset.from_dict({"id": "a", "name": "x", "target": "pdf", "hotkey": 3}).hotkey == 3


def test_to_dict_round_trip() -> None:
    original = Preset.from_dict({
        "id": "my-preset", "name": {"tr": "Benim", "en": "Mine"}, "icon": "image",
        "categories": ["image"], "target": "webp", "op": None,
        "options": {"images": {"quality": 70}},
        "output": {"mode": "subdir", "subdir_name": "çıktı", "collision": "overwrite"},
        "combine": False, "builtin": False, "pinned": True, "hotkey": 4,
    })
    clone = Preset.from_dict(original.to_dict())
    assert clone.to_dict() == original.to_dict()
    assert clone.output.mode is OutputMode.SUBDIR
    assert clone.output.collision is Collision.OVERWRITE
    assert clone.output.subdir_name == "çıktı"


def test_display_name_falls_back_to_english() -> None:
    preset = Preset(id="a", name={"en": "Only English"}, target="pdf")
    assert preset.display_name("tr") == "Only English"
    assert preset.display_name("en") == "Only English"


def test_applies_to_accepts_strings_and_enums() -> None:
    preset = Preset(id="a", name={"en": "x"}, target="pdf", categories=["image"])
    assert preset.applies_to(Category.IMAGE) is True
    assert preset.applies_to("image") is True
    assert preset.applies_to(Category.VIDEO) is False


# --------------------------------------------------------------------------- #
# PresetStore
# --------------------------------------------------------------------------- #

def test_the_store_serves_the_builtins_without_a_user_directory(tmp_path, registry) -> None:
    store = PresetStore(registry, user_dir=tmp_path / "presets")
    assert [p.id for p in store.all()] == BUILTIN_ORDER
    assert store.get("lecture-pdf").builtin is True
    assert "lecture-pdf" in store
    assert store.get("nope") is None
    assert store.by_hotkey(1).id == "lecture-pdf"
    assert store.by_hotkey(9).id == "images-one-pdf"
    assert store.by_hotkey(0) is None


def test_the_store_uses_the_config_directory_by_default(settings_path, registry) -> None:
    from offconv import paths

    store = PresetStore(registry)
    assert store.user_dir == paths.presets_dir()
    assert store.all()


def test_a_user_file_overrides_a_builtin_and_keeps_its_place(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    user_preset(presets_dir / "web-image.json")
    store = PresetStore(registry, user_dir=presets_dir)
    assert [p.id for p in store.all()] == BUILTIN_ORDER          # order preserved
    override = store.get("web-image")
    assert override.builtin is False
    assert override.display_name("tr") == "Web görselim"
    assert override.options["images"] == {"quality": 55}


def test_a_user_override_inherits_the_builtin_hotkey(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    user_preset(presets_dir / "lecture-pdf.json", id="lecture-pdf", target="pdf")
    store = PresetStore(registry, user_dir=presets_dir)
    assert store.get("lecture-pdf").hotkey == 1
    assert store.get("lecture-pdf").builtin is False


def test_a_new_user_preset_is_appended(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    user_preset(presets_dir / "my-own.json", id="my-own", target="png")
    store = PresetStore(registry, user_dir=presets_dir)
    assert [p.id for p in store.all()][-1] == "my-own"
    assert store.get("my-own").builtin is False


def test_a_broken_user_file_is_reported_and_skipped(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    presets_dir.mkdir(parents=True)
    (presets_dir / "broken.json").write_text("{not json", encoding="utf-8")
    (presets_dir / "no-target.json").write_text('{"id": "x", "name": "x"}', encoding="utf-8")
    store = PresetStore(registry, user_dir=presets_dir)
    assert len(store.warnings) >= 2
    assert any("broken.json" in w for w in store.warnings)
    assert any("no-target.json" in w for w in store.warnings)
    assert [p.id for p in store.all()] == BUILTIN_ORDER


def test_pinned_and_for_category(tmp_path, registry) -> None:
    store = PresetStore(registry, user_dir=tmp_path / "presets")
    assert [p.id for p in store.pinned()] == ["lecture-pdf", "handout-6", "avi-mp4", "heic-jpg"]
    assert [p.id for p in store.pinned(["heic-jpg", "nope", "web-image"])] == ["heic-jpg", "web-image"]
    video = {p.id for p in store.for_category(Category.VIDEO)}
    assert "avi-mp4" in video and "zip-it" in video and "heic-jpg" not in video


def test_saving_a_preset_writes_a_user_file(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    store = PresetStore(registry, user_dir=presets_dir)
    preset = Preset(id="my-own", name={"tr": "Benim", "en": "Mine"}, target="png", builtin=True)
    path = store.save(preset)
    assert path == presets_dir / "my-own.json"
    assert preset.builtin is False, "a saved preset is never a builtin"
    assert json.loads(path.read_text(encoding="utf-8"))["id"] == "my-own"
    assert store.get("my-own") is preset


def test_deleting_a_user_override_restores_the_builtin(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    user_preset(presets_dir / "web-image.json")
    store = PresetStore(registry, user_dir=presets_dir)
    assert store.get("web-image").builtin is False
    assert store.delete("web-image") is True
    assert store.get("web-image").builtin is True
    assert not (presets_dir / "web-image.json").exists()


def test_deleting_a_pure_user_preset_removes_it(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    user_preset(presets_dir / "my-own.json", id="my-own", target="png")
    store = PresetStore(registry, user_dir=presets_dir)
    assert store.delete("my-own") is True
    assert store.get("my-own") is None
    assert "my-own" not in [p.id for p in store.all()]
    assert store.delete("my-own") is False


# --------------------------------------------------------------------------- #
# Validation against the converter schemas
# --------------------------------------------------------------------------- #

def test_an_obsolete_option_key_is_dropped_with_a_warning(registry) -> None:
    preset = Preset(id="old", name={"en": "Old"}, target="jpg",
                    options={"images": {"quality": 70, "obsolete_key": "gone"}})
    warnings = PresetStore.validate(preset, registry)
    assert preset.options["images"] == {"quality": 70}
    assert any("obsolete_key" in w for w in warnings)
    assert all(w.startswith("preset old") for w in warnings)


def test_an_invalid_value_falls_back_to_the_default_with_a_warning(registry) -> None:
    preset = Preset(id="bad", name={"en": "Bad"}, target="jpg",
                    options={"images": {"quality": 5000}})
    warnings = PresetStore.validate(preset, registry)
    assert preset.options["images"]["quality"] == 85     # the schema default
    assert any("quality" in w for w in warnings)


def test_options_of_an_unknown_converter_are_kept(registry) -> None:
    preset = Preset(id="future", name={"en": "Future"}, target="pdf",
                    options={"office_word": {"bookmarks": "headings"}})
    warnings = PresetStore.validate(preset, registry)
    assert preset.options["office_word"] == {"bookmarks": "headings"}
    assert any("is not loaded" in w for w in warnings)


def test_validation_runs_while_loading(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    user_preset(presets_dir / "web-image.json",
                options={"images": {"quality": 55, "obsolete_key": 1}})
    store = PresetStore(registry, user_dir=presets_dir)
    assert store.get("web-image").options["images"] == {"quality": 55}
    assert any("obsolete_key" in w for w in store.warnings)


def test_options_for_route_narrows_to_the_converters_that_run(registry) -> None:
    preset = Preset(id="mix", name={"en": "Mix"}, target="png",
                    options={"images": {"quality": 70}, "pdf_render": {"dpi": 200}})
    store = PresetStore(registry, user_dir=Path("nonexistent"))
    assert store.options_for_route(preset, ["pdf_render"]) == {"pdf_render": {"dpi": 200}}
    assert store.options_for_route(preset, []) == {}


# --------------------------------------------------------------------------- #
# Import / export
# --------------------------------------------------------------------------- #

def test_export_import_round_trip(tmp_path, registry) -> None:
    presets_dir = tmp_path / "presets"
    store = PresetStore(registry, user_dir=presets_dir)
    exported = store.export_json("handout-6", tmp_path / "handout-6.json")
    assert exported.is_file()

    other_dir = tmp_path / "other"
    other = PresetStore(registry, user_dir=other_dir)
    imported = other.import_json(exported)
    assert imported.id == "handout-6"
    assert imported.builtin is False
    assert imported.options == store.get("handout-6").options
    assert (other_dir / "handout-6.json").is_file()
    assert other.get("handout-6").options["office_powerpoint"]["handout_slides"] == 6


def test_export_keeps_the_output_policy(tmp_path, registry) -> None:
    store = PresetStore(registry, user_dir=tmp_path / "presets")
    preset = Preset(id="with-output", name={"en": "With output"}, target="png",
                    output=OutputPolicy(mode=OutputMode.SUBDIR, subdir_name="çıktı"))
    store.save(preset)
    path = store.export_json("with-output", tmp_path / "exported.json")
    reloaded = Preset.from_dict(json.loads(path.read_text(encoding="utf-8")))
    assert reloaded.output.mode is OutputMode.SUBDIR
    assert reloaded.output.subdir_name == "çıktı"


def test_importing_a_broken_file_raises(tmp_path, registry) -> None:
    store = PresetStore(registry, user_dir=tmp_path / "presets")
    path = tmp_path / "broken.json"
    path.write_text('{"id": "x"}', encoding="utf-8")
    with pytest.raises(PresetError):
        store.import_json(path)


def test_importing_drops_obsolete_keys(tmp_path, registry) -> None:
    store = PresetStore(registry, user_dir=tmp_path / "presets")
    path = tmp_path / "incoming.json"
    path.write_text(json.dumps({"id": "incoming", "name": "Incoming", "target": "jpg",
                                "options": {"images": {"quality": 60, "gone": True}}}), encoding="utf-8")
    imported = store.import_json(path)
    assert imported.options["images"] == {"quality": 60}
    assert any("gone" in w for w in store.warnings)


def test_a_duplicate_builtin_id_is_rejected(tmp_path) -> None:
    path = tmp_path / "builtin.json"
    entry = {"id": "twice", "name": "Twice", "target": "pdf"}
    path.write_text(json.dumps({"schema": 1, "presets": [entry, entry]}), encoding="utf-8")
    with pytest.raises(PresetError, match="duplicate builtin preset id"):
        load_builtin(path)


def test_a_bare_list_of_presets_is_accepted(tmp_path) -> None:
    path = tmp_path / "builtin.json"
    path.write_text(json.dumps([{"id": "solo", "name": "Solo", "target": "pdf"}]), encoding="utf-8")
    presets = load_builtin(path)
    assert [p.id for p in presets] == ["solo"]
    assert presets[0].hotkey == 1
