"""Screenshot every screen of Offline Converter into <out_dir> (isolated settings).

usage: python scripts/screenshots.py <out_dir> [--lang tr|en] [--theme light|dark] [--pane-only]

The main window is shot in light and dark; ``--theme`` picks the theme of the dialog shots.
``04_pane_*`` select one queue group per sample source (pptx, png, mp4, csv, pdf ...) and shoot the
right pane (its full scrolled content) in both themes, each output mode, and the window at its
minimum size; ``--pane-only`` stops after those.
``2x_gallery_<theme>.png`` shows every standard control and the ui_kit building blocks in both
themes - check it after any stylesheet change.
"""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

OUT = Path(sys.argv[1]).resolve()
LANG = sys.argv[sys.argv.index("--lang") + 1] if "--lang" in sys.argv else "tr"
THEME = sys.argv[sys.argv.index("--theme") + 1] if "--theme" in sys.argv else "light"
REPO = Path(__file__).resolve().parent.parent
OUT.mkdir(parents=True, exist_ok=True)
root = OUT / "_profile"
shutil.rmtree(root, ignore_errors=True)

from offconv import i18n, paths  # noqa: E402

paths.set_override_root(root)

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from offconv.core.formats import CATEGORY_ORDER  # noqa: E402
from offconv.gui import app as gui_app  # noqa: E402
from offconv.gui import theme  # noqa: E402
from offconv.gui.bridge import EngineBridge  # noqa: E402
from offconv.gui.main_window import DIALOG_CLASSES, load_widget_class  # noqa: E402
from offconv.gui.widgets import ui_kit as kit  # noqa: E402

qapp = gui_app.create_application([])
bridge = EngineBridge()
session = gui_app.build_session(bridge)
session.settings.first_run_done = True
session.settings.language = LANG
i18n.set_language(LANG)
tm = theme.ThemeManager(qapp, "light")
theme.set_manager(tm)
tm.apply()
window = gui_app.build_window(session, bridge, tm, None)
bridge.attach_log()
bridge.start()
window.resize(1280, 800)
window.move(40, 40)
window.show()

# Neutral sample inputs, copied under neutral names into a neutral folder.
gen = REPO / "tests" / "fixtures" / "generated"
samples = OUT / "_inputs"
shutil.rmtree(samples, ignore_errors=True)
samples.mkdir(parents=True)
picked = []
for pattern in ("*.pptx", "*.docx", "*.xlsx", "*.png", "*.jpg", "*.pdf", "*.mp4", "*.csv", "*.md"):
    for f in sorted(gen.rglob(pattern))[:2]:
        dst = samples / f.name
        shutil.copy2(f, dst)
        picked.append(dst)


def pump(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        bridge.drain()
        time.sleep(0.02)


def grab(widget, name: str) -> None:
    pump(0.4)
    widget.grab().save(str(OUT / f"{name}.png"))
    print("saved", name)


def build_gallery() -> QWidget:
    """Every standard control plus the ui_kit building blocks, for checking the stylesheet."""
    page = QWidget()
    page.setProperty("role", "page")
    page.resize(1240, 860)
    grid = QGridLayout(page)
    grid.setContentsMargins(16, 16, 16, 16)
    grid.setSpacing(12)

    buttons = kit.Card("Buttons", "primary / secondary / ghost / danger, large and small, disabled")
    row = QHBoxLayout()
    for variant in kit.VARIANTS:
        button = QPushButton(variant.title())
        kit.set_variant(button, variant)
        row.addWidget(button)
    off = QPushButton("Disabled")
    off.setEnabled(False)
    row.addWidget(off)
    off_primary = QPushButton("Primary off")
    kit.set_variant(off_primary, "primary")
    off_primary.setEnabled(False)
    row.addWidget(off_primary)
    row.addStretch(1)
    buttons.body.addLayout(row)
    row = QHBoxLayout()
    big = QPushButton("12 dosyayı dönüştür")
    kit.set_variant(big, "primary", "large")
    theme.set_icon(big, "play", "accent_text", 18)
    row.addWidget(big)
    small = QPushButton("Küçük")
    kit.set_variant(small, "secondary", "small")
    row.addWidget(small)
    tool = QToolButton()
    tool.setText("Araç")
    row.addWidget(tool)
    chip = QToolButton()
    chip.setText("★ Ders slaytları → PDF")
    chip.setProperty("chip", "true")
    chip.setCheckable(True)
    chip.setChecked(True)
    row.addWidget(chip)
    for name in ("history", "settings", "auto", "help"):
        row.addWidget(kit.IconButton(name, name))
    row.addStretch(1)
    buttons.body.addLayout(row)
    grid.addWidget(buttons, 0, 0)

    inputs = kit.Card("Inputs", "line edit, combo, spin boxes, slider")
    form = QGridLayout()
    edit = QLineEdit()
    edit.setPlaceholderText("Hedef ara...")
    form.addWidget(edit, 0, 0)
    combo = QComboBox()
    combo.addItem(theme.file_badge_icon("pdf", 16), "PDF - slayt")
    combo.addItem(theme.file_badge_icon("docx", 16), "Word belgesi")
    form.addWidget(combo, 0, 1)
    spin = QSpinBox()
    spin.setSuffix(" px")
    spin.setRange(0, 4000)
    spin.setValue(1920)
    form.addWidget(spin, 1, 0)
    dspin = QDoubleSpinBox()
    dspin.setValue(2.5)
    form.addWidget(dspin, 1, 1)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setValue(60)
    form.addWidget(slider, 2, 0)
    bad = QLineEdit("geçersiz")
    bad.setProperty("invalid", True)
    form.addWidget(bad, 2, 1)
    dis = QLineEdit("disabled")
    dis.setEnabled(False)
    form.addWidget(dis, 3, 0)
    dcombo = QComboBox()
    dcombo.addItem("disabled")
    dcombo.setEnabled(False)
    form.addWidget(dcombo, 3, 1)
    inputs.body.addLayout(form)
    grid.addWidget(inputs, 0, 1)

    toggles = kit.Card("Choices", "check boxes, radios, toggle switch, segmented control")
    row = QHBoxLayout()
    for text, checked in (("Klasör yapısını koru", True), ("Ses", False)):
        box = QCheckBox(text)
        box.setChecked(checked)
        row.addWidget(box)
    for text, checked in (("Aynı klasör", True), ("Alt klasör", False)):
        radio = QRadioButton(text)
        radio.setChecked(checked)
        row.addWidget(radio)
    row.addStretch(1)
    toggles.body.addLayout(row)
    row = QHBoxLayout()
    row.addWidget(kit.ToggleSwitch("Sağ tık menüsü", checked=True))
    row.addWidget(kit.ToggleSwitch("Masaüstü kısayolu"))
    seg = kit.SegmentedControl()
    for text in ("Aynı klasör", "Klasör seç", "Alt klasör"):
        seg.add_segment(text)
    row.addWidget(seg)
    row.addStretch(1)
    toggles.body.addLayout(row)
    grid.addWidget(toggles, 1, 0)

    labels = kit.Card("Labels", "roles, pills, category chips, file badges")
    labels.body.addWidget(kit.label("Display 20pt", "display"))
    row = QHBoxLayout()
    for role in ("title", "subtitle", "section", "caption", "muted", "faint", "error"):
        row.addWidget(kit.label(role, role))
    row.addStretch(1)
    labels.body.addLayout(row)
    row = QHBoxLayout()
    for state, text in (("queued", "Sırada"), ("running", "Çalışıyor"), ("done", "Bitti"),
                        ("error", "Hata"), ("cancelled", "İptal"), ("warning", "Uyarı")):
        row.addWidget(kit.Pill(text, state))
    row.addStretch(1)
    labels.body.addLayout(row)
    chips = kit.FlowLayout()          # full names, wrapping instead of truncating ("Presen")
    for category in CATEGORY_ORDER:
        chips.addWidget(kit.CategoryChip(i18n.t(category.label_key), category))
    labels.body.addLayout(chips)
    row = QHBoxLayout()
    for fid in ("pdf", "docx", "pptx", "xlsx", "epub", "png", "mp3", "mp4", "srt", "json", "zip", "ttf",
                "folder"):
        row.addWidget(kit.FileBadge(fid, 28))
    for category in CATEGORY_ORDER[:6]:
        row.addWidget(kit.FileBadge(category, 28))
    row.addStretch(1)
    labels.body.addLayout(row)
    row = QHBoxLayout()
    for fid in ("pdf", "docx", "pptx", "xlsx", "png", "mp4", "html"):
        row.addWidget(kit.FileBadge(fid, 16))
    row.addStretch(1)
    labels.body.addLayout(row)
    grid.addWidget(labels, 1, 1)

    tabs = QTabWidget()
    table = QTableWidget(4, 3)
    table.setHorizontalHeaderLabels(["Dosya", "Durum", "Süre"])
    for r, (name, state) in enumerate((("rapor.docx", "Bitti"), ("slayt.pptx", "Sırada"),
                                       ("foto.png", "Hata"), ("video.mp4", "Çalışıyor"))):
        item = QTableWidgetItem(name)
        item.setIcon(theme.file_badge_icon(name.rsplit(".", 1)[1], 18))
        table.setItem(r, 0, item)
        table.setItem(r, 1, QTableWidgetItem(state))
        table.setItem(r, 2, QTableWidgetItem(f"0:0{r}"))
    kit.style_table(table)
    table.horizontalHeader().setStretchLastSection(True)
    table.selectRow(1)
    tabs.addTab(table, "Tablo")
    lst = QListWidget()
    lst.addItems(["Genel", "Çıktı", "Entegrasyon"])
    tabs.addTab(lst, "Liste")
    tabs.addTab(QWidget(), "Boş")
    grid.addWidget(tabs, 2, 0)

    right = QVBoxLayout()
    group = QGroupBox("Group box")
    group_layout = QVBoxLayout(group)
    for value, variant in ((45, None), (100, "success"), (70, "danger")):
        bar = QProgressBar()
        bar.setValue(value)
        if variant:
            bar.setProperty("variant", variant)
        group_layout.addWidget(bar)
    thin = QProgressBar()
    thin.setProperty("variant", "thin")
    thin.setTextVisible(False)
    thin.setValue(30)
    group_layout.addWidget(thin)
    right.addWidget(group)
    right.addWidget(kit.EmptyState("sliders", "", "Bu dönüşümün ayarı yok — doğrudan dönüştürebilirsiniz."))
    right.addWidget(QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
    holder = QWidget()
    holder.setLayout(right)
    grid.addWidget(holder, 2, 1)
    return page


pump(0.5)
grab(window, "01_main_empty_light")
window.add_paths(picked)
pump(1.0)
grab(window, "02_main_queue_light")

try:
    window.set_theme("dark")
except Exception as exc:  # pragma: no cover
    print("dark theme failed:", exc)
pump(0.6)
grab(window, "03_main_queue_dark")


def select_source_group(source: str):
    """Select the queue group that holds a *source* file, as a click on its header would."""
    for node in window.model.groups():
        if source in window.model.source_formats(node):
            window.select_group(node)
            pump(0.3)
            return node
    print("no group for", source)
    return None


def grab_pane(name: str) -> None:
    """The whole pane content, not just the part the scroll area shows."""
    pump(0.3)
    content = window.options_scroll.widget() if hasattr(window, "options_scroll") else window.options_pane
    content.grab().save(str(OUT / f"{name}.png"))
    print("saved", name)


PANE_SOURCES = (("pptx", None), ("png", None), ("mp4", None), ("csv", None), ("pdf", ("pdf", "compress")),
                ("docx", None))
for mode in ("light", "dark"):
    window.set_theme(mode)
    for source, target in PANE_SOURCES:
        node = select_source_group(source)
        if node is None:
            continue
        if target is not None and (node.target, node.op) != target:
            window.model.set_group_target(node.key, target[0], target[1])
            pump(0.3)
            select_source_group(source)
        grab_pane(f"04_pane_{source}_{LANG}_{mode}")
select_source_group("pptx")
window.set_theme("light")
panel = getattr(window, "output_panel", None)
if panel is not None and hasattr(panel, "_modes"):
    for index, mode_name in enumerate(("same", "folder", "subdir")):
        panel._modes.set_current_index(index)
        grab_pane(f"05_pane_output_{mode_name}_{LANG}_light")
    panel._modes.set_current_index(0)
picker = getattr(window, "target_picker", None)
if picker is not None and hasattr(picker, "open_all"):
    picker.open_all()
    pump(0.3)
    grab(picker.popup(), f"06_pane_all_targets_{LANG}_light")
    picker.popup().hide()
window.resize(window.minimumSize())
pump(0.5)
grab(window, f"07_main_minimum_{LANG}_light")
window.set_theme("dark")
grab(window, f"07_main_minimum_{LANG}_dark")
window.resize(1280, 800)
if "--pane-only" in sys.argv:
    QTimer.singleShot(0, window.close)
    pump(0.5)
    bridge.stop()
    session.close()
    print("done")
    sys.exit(0)

try:
    window.set_theme(THEME)
except Exception:
    pass
pump(0.4)

def run_sample_jobs() -> list:
    """A few quick built-in conversions (and one that fails) so History and Job details have data."""
    window.remove_jobs(window.model.job_ids())
    pump(0.3)
    jobs = []
    for pattern, target in (("*.csv", "json"), ("*.md", "html"), ("*.png", "jpg")):
        found = sorted(samples.glob(pattern))
        if found:
            jobs.append((found[0], target))
    broken = samples / "bozuk.png"
    broken.write_bytes(b"this is not a png")
    jobs.append((broken, "jpg"))
    for path, target in jobs:
        window.add_paths([path], target=target)
    pump(0.5)
    window._start_now()
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        pump(0.3)
        if not session.engine.running and not session.engine.batch_active:
            break
    pump(0.5)
    return list(window.model.snapshots())


finished = run_sample_jobs()
failed = next((s for s in finished if s.error is not None), None)
done = next((s for s in finished if s.error is None and s.outputs), None)

for name, (mod, cls_name) in DIALOG_CLASSES.items():
    cls = load_widget_class(mod, cls_name)
    if cls is None:
        print("no dialog", name)
        continue
    variants = [("", {})]
    if name == "job_details":
        variants = [(suffix, {"snapshot": snap}) for suffix, snap in (("_failed", failed), ("_done", done))
                    if snap is not None]
    for suffix, kwargs in variants:
        try:
            dialog = cls(window, session, **kwargs)
        except Exception as exc:
            print("dialog", name, "failed:", exc)
            continue
        if name == "settings":
            window.wire_settings_dialog(dialog)
        dialog.show()
        pump(0.5)
        grab(dialog, f"10_dialog_{name}{suffix}_{THEME}")
        if name == "settings" and hasattr(dialog, "nav"):
            for i in range(dialog.nav.count()):
                dialog.nav.setCurrentRow(i)
                pump(0.2)
                grab(dialog, f"11_settings_{i}_{dialog.page_ids()[i]}_{THEME}")
                page = dialog.pages.currentWidget()
                body = page.widget() if hasattr(page, "widget") else page
                if body.height() > page.viewport().height() + 4:
                    grab(body, f"12_settings_{i}_{dialog.page_ids()[i]}_full_{THEME}")
        if name == "history" and getattr(dialog, "table", None) is not None and dialog.table.rowCount() > 1:
            dialog.table.selectRow(dialog.table.rowCount() - 1)
            grab(dialog, f"10_dialog_{name}_selected_{THEME}")
        dialog.close()
        dialog.deleteLater()

for mode in ("light", "dark"):
    window.set_theme(mode)
    pump(0.3)
    gallery = build_gallery()
    gallery.show()
    grab(gallery, f"2x_gallery_{mode}")
    gallery.close()
    gallery.deleteLater()

QTimer.singleShot(0, window.close)
pump(0.5)
bridge.stop()
session.close()
print("done")
