"""Screenshot every screen of Offline Converter into <out_dir> (isolated settings).

usage: python scripts/screenshots.py <out_dir> [--lang tr|en]
"""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

OUT = Path(sys.argv[1]).resolve()
LANG = sys.argv[sys.argv.index("--lang") + 1] if "--lang" in sys.argv else "tr"
REPO = Path(__file__).resolve().parent.parent
OUT.mkdir(parents=True, exist_ok=True)
root = OUT / "_profile"
shutil.rmtree(root, ignore_errors=True)

from offconv import i18n, paths  # noqa: E402

paths.set_override_root(root)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from offconv.gui import app as gui_app  # noqa: E402
from offconv.gui import theme  # noqa: E402
from offconv.gui.bridge import EngineBridge  # noqa: E402
from offconv.gui.main_window import DIALOG_CLASSES, load_widget_class  # noqa: E402

qapp = QApplication.instance() or QApplication([])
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
try:
    window.set_theme("light")
except Exception:
    pass
pump(0.4)

for name, (mod, cls_name) in DIALOG_CLASSES.items():
    if name == "job_details":   # needs a finished job
        continue
    cls = load_widget_class(mod, cls_name)
    if cls is None:
        print("no dialog", name)
        continue
    try:
        dialog = cls(window, session)
    except Exception as exc:
        print("dialog", name, "failed:", exc)
        continue
    dialog.show()
    pump(0.5)
    grab(dialog, f"10_dialog_{name}")
    if name == "settings" and hasattr(dialog, "tabs"):
        for i in range(dialog.tabs.count()):
            dialog.tabs.setCurrentIndex(i)
            grab(dialog, f"11_settings_tab{i}")
    dialog.close()
    dialog.deleteLater()

QTimer.singleShot(0, window.close)
pump(0.5)
bridge.stop()
session.close()
print("done")
