"""Per-user desktop integration: shortcuts, Explorer verbs, App Paths, taskbar (Section 6.10).

Nothing here needs administrator rights: every shortcut is written into the user's own profile and
every registry value lands under ``HKEY_CURRENT_USER``.  What was installed is recorded in
``integration.json`` so that "Remove all" (and ``offconv shell uninstall``) can undo exactly that -
never a key someone else created.

Store-Python rule (verified): under the Microsoft Store interpreter every write below ``%APPDATA%``
is redirected into the package's private ``LocalCache``, so Explorer never sees the ``.lnk`` files.
HKCU registry writes and the Desktop shortcut are unaffected; the Start Menu, Send To and the
per-preset Send To entries are therefore refused with :data:`integration.store_python_notice`.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import winreg
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from offconv import APP_NAME, APP_USER_MODEL_ID, paths
from offconv.i18n import t

log = logging.getLogger("offconv.gui.integration")

ITEM_START_MENU = "start_menu"
ITEM_DESKTOP = "desktop"
ITEM_SEND_TO = "send_to"
ITEM_PRESET_SEND_TO = "preset_send_to"
ITEM_CONTEXT_MENU = "context_menu"
ITEM_APP_PATHS = "app_paths"

ITEMS: tuple[str, ...] = (ITEM_START_MENU, ITEM_DESKTOP, ITEM_SEND_TO, ITEM_PRESET_SEND_TO,
                          ITEM_CONTEXT_MENU, ITEM_APP_PATHS)
ITEM_LABEL_KEYS = {
    ITEM_START_MENU: "gui.integration.start_menu",
    ITEM_DESKTOP: "gui.integration.desktop",
    ITEM_SEND_TO: "gui.integration.send_to",
    ITEM_PRESET_SEND_TO: "gui.integration.preset_send_to",
    ITEM_CONTEXT_MENU: "gui.integration.context_menu",
    ITEM_APP_PATHS: "gui.integration.app_paths",
}
# Items whose files live under %APPDATA% and are therefore invisible to Explorer under Store Python.
APPDATA_ITEMS: frozenset[str] = frozenset({ITEM_START_MENU, ITEM_SEND_TO, ITEM_PRESET_SEND_TO})

SHORTCUT_NAME = f"{APP_NAME}.lnk"
VERB_KEY = "OfflineConverter"
EXE_KEY_NAME = "OfflineConverter.exe"
RECORD_VERSION = 1


# --------------------------------------------------------------------------- #
# Where things go
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Locations:
    """Every filesystem/registry location the installer touches (tests point these at tmp dirs)."""

    start_menu: Path
    desktop: Path
    send_to: Path
    classes_key: str
    app_paths_key: str
    record: Path


def default_locations() -> Locations:
    """The real per-user locations."""
    appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    profile = Path(os.environ.get("USERPROFILE") or Path.home())
    return Locations(
        start_menu=appdata / "Microsoft/Windows/Start Menu/Programs",
        desktop=profile / "Desktop",
        send_to=appdata / "Microsoft/Windows/SendTo",
        classes_key=r"Software\Classes",
        app_paths_key=r"Software\Microsoft\Windows\CurrentVersion\App Paths",
        record=paths.integration_file(),
    )


@dataclass(frozen=True)
class Launcher:
    """What a shortcut or a registry command has to execute."""

    exe: str
    args_prefix: str = ""
    icon: str = ""
    working_dir: str = ""

    def command(self, extra: str = "") -> str:
        """``"C:\\...\\python.exe" -m offconv --to pdf "%1"`` - a full command line."""
        parts = [f'"{self.exe}"']
        if self.args_prefix:
            parts.append(self.args_prefix)
        if extra:
            parts.append(extra)
        return " ".join(parts)

    def arguments(self, extra: str = "") -> str:
        """Just the argument string of a ``.lnk``."""
        parts = [p for p in (self.args_prefix, extra) if p]
        return " ".join(parts)


def current_launcher() -> Launcher:
    """The frozen GUI executable, or ``<python.exe> -m offconv`` when running from source.

    The frozen build ships two executables side by side.  ``offconv shell install`` runs in the
    console one, but every shortcut and verb must start the windowed ``OfflineConverter.exe``:
    the console CLI does not understand ``--to pdf --start "%1"`` and would flash a console.
    """
    if paths.is_frozen():
        current = Path(sys.executable).resolve()
        gui = current.with_name(EXE_KEY_NAME)
        exe = str(gui if gui.is_file() else current)
        return Launcher(exe=exe, icon=exe, working_dir=str(Path(exe).parent))
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw if pythonw.is_file() else Path(sys.executable))
    root = paths.repo_root()
    return Launcher(exe=exe, args_prefix="-m offconv", icon=exe,
                    working_dir=str(root) if root is not None else "")


# --------------------------------------------------------------------------- #
# Store-Python rule
# --------------------------------------------------------------------------- #

def store_python_notice() -> str:
    """The translated explanation shown next to the refused checkboxes."""
    return t("integration.store_python_notice")


def blocked_items() -> tuple[str, ...]:
    """Items that cannot be installed by this interpreter (empty on a normal Python)."""
    return tuple(sorted(APPDATA_ITEMS)) if paths.writes_are_redirected() else ()


def item_label(item: str) -> str:
    """Translated checkbox label for an item id."""
    key = ITEM_LABEL_KEYS.get(item)
    return t(key) if key else item


# --------------------------------------------------------------------------- #
# The record
# --------------------------------------------------------------------------- #

@dataclass
class Record:
    """What this user installed: ``.lnk`` paths and the HKCU keys created for them."""

    version: int = RECORD_VERSION
    items: list[str] = field(default_factory=list)
    shortcuts: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "items": sorted(set(self.items)),
                "shortcuts": sorted(set(self.shortcuts)), "keys": sorted(set(self.keys))}

    @classmethod
    def from_dict(cls, data: Any) -> Record:
        if not isinstance(data, dict):
            return cls()
        return cls(
            version=int(data.get("version") or RECORD_VERSION),
            items=[str(x) for x in data.get("items") or []],
            shortcuts=[str(x) for x in data.get("shortcuts") or []],
            keys=[str(x) for x in data.get("keys") or []],
        )


def load_record(path: Path) -> Record:
    """Read ``integration.json`` (a missing or corrupt file yields an empty record)."""
    try:
        return Record.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        log.debug("no integration record at %s: %s", path, exc)
        return Record()


def save_record(record: Record, path: Path) -> Path:
    """Write ``integration.json`` atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(record.to_dict(), indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)
    return path


# --------------------------------------------------------------------------- #
# Shortcuts (IShellLink)
# --------------------------------------------------------------------------- #

def write_shortcut(path: Path, launcher: Launcher, *, arguments: str = "", description: str = "",
                   app_id: str = APP_USER_MODEL_ID) -> Path:
    """Create one ``.lnk`` through ``IShellLink`` (+ ``IPropertyStore`` for the AppUserModelID).

    ``wscript`` is deliberately not used anywhere in this project.
    """
    import pythoncom
    from win32com.propsys import propsys, pscon
    from win32com.shell import shell

    path.parent.mkdir(parents=True, exist_ok=True)
    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None,
                                          pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        link.SetPath(launcher.exe)
        if arguments:
            link.SetArguments(arguments)
        if description:
            link.SetDescription(description[:260])
        if launcher.working_dir:
            link.SetWorkingDirectory(launcher.working_dir)
        if launcher.icon:
            link.SetIconLocation(launcher.icon, 0)
        if app_id:
            try:
                store = link.QueryInterface(propsys.IID_IPropertyStore)
                store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(app_id))
                store.Commit()
            except Exception as exc:  # the shortcut still works, only grouping suffers
                log.debug("cannot stamp the AppUserModelID on %s: %s", path, exc)
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), 0)
    finally:
        pythoncom.CoUninitialize()
    return path


def remove_shortcut(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("cannot remove %s: %s", path, exc)
        return False
    return True


# --------------------------------------------------------------------------- #
# Registry helpers (HKCU only)
# --------------------------------------------------------------------------- #

def _set_values(subkey: str, values: dict[str, str]) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_WRITE) as key:
        for name, value in values.items():
            winreg.SetValueEx(key, name or None, 0, winreg.REG_SZ, value)


def _delete_tree(subkey: str) -> bool:
    """Recursively delete one ``HKCU`` subkey; ``False`` when it was not there."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                _delete_tree(f"{subkey}\\{child}")
    except FileNotFoundError:
        return False
    except OSError as exc:
        log.warning("cannot open %s for deletion: %s", subkey, exc)
        return False
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
    except OSError as exc:
        log.warning("cannot delete %s: %s", subkey, exc)
        return False
    return True


def key_exists(subkey: str) -> bool:
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey).Close()
    except OSError:
        return False
    return True


# --------------------------------------------------------------------------- #
# Install / remove
# --------------------------------------------------------------------------- #

@dataclass
class InstallReport:
    """Result of :func:`install`: what happened per item."""

    installed: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    shortcuts: list[Path] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed


def _context_root(locations: Locations, scope: str) -> str:
    """``Software\\Classes\\*\\shell\\OfflineConverter`` (scope ``*`` or ``Directory``)."""
    return f"{locations.classes_key}\\{scope}\\shell\\{VERB_KEY}"


def _install_context_menu(locations: Locations, launcher: Launcher,
                          presets: Sequence[Any]) -> list[str]:
    """Cascading verb under ``*`` and ``Directory`` with one sub-command per pinned preset."""
    created: list[str] = []
    for scope in ("*", "Directory"):
        root = _context_root(locations, scope)
        _set_values(root, {
            "MUIVerb": t("gui.integration.verb_open"),
            "Icon": launcher.icon or launcher.exe,
            "MultiSelectModel": "Player",
            "SubCommands": "",
        })
        entries: list[tuple[str, str, str]] = [
            ("010open", t("gui.integration.verb_open"), '"%1"'),
            ("020pdf", t("gui.integration.verb_pdf"), '--to pdf --start "%1"'),
        ]
        for i, preset in enumerate(presets):
            name = preset.display_name() if hasattr(preset, "display_name") else str(preset)
            entries.append((f"{100 + i * 10:03d}{preset.id}",
                            t("gui.integration.verb_preset", name=name),
                            f'--preset {preset.id} --start "%1"'))
        for sub, label, args in entries:
            base = f"{root}\\shell\\{sub}"
            _set_values(base, {"MUIVerb": label, "Icon": launcher.icon or launcher.exe})
            _set_values(f"{base}\\command", {"": launcher.command(args)})
        created.append(root)
    return created


def _install_app_paths(locations: Locations, launcher: Launcher) -> list[str]:
    subkey = f"{locations.app_paths_key}\\{EXE_KEY_NAME}"
    _set_values(subkey, {"": launcher.exe, "Path": launcher.working_dir or str(Path(launcher.exe).parent)})
    return [subkey]


def install(items: Iterable[str], *, presets: Sequence[Any] = (), locations: Locations | None = None,
            launcher: Launcher | None = None, shortcut_writer: Any = None) -> InstallReport:
    """Install *items*; the record is updated so :func:`remove_all` undoes exactly this."""
    locations = locations or default_locations()
    launcher = launcher or current_launcher()
    writer = shortcut_writer or write_shortcut
    blocked = set(blocked_items())
    report = InstallReport()
    record = load_record(locations.record)

    for item in dict.fromkeys(items):
        if item not in ITEMS:
            report.failed[item] = f"unknown item {item!r}"
            continue
        if item in blocked:
            report.refused[item] = store_python_notice()
            continue
        try:
            if item == ITEM_START_MENU:
                report.shortcuts.append(writer(locations.start_menu / SHORTCUT_NAME, launcher,
                                               arguments=launcher.arguments(),
                                               description=APP_NAME))
            elif item == ITEM_DESKTOP:
                report.shortcuts.append(writer(locations.desktop / SHORTCUT_NAME, launcher,
                                               arguments=launcher.arguments(),
                                               description=APP_NAME))
            elif item == ITEM_SEND_TO:
                report.shortcuts.append(writer(locations.send_to / SHORTCUT_NAME, launcher,
                                               arguments=launcher.arguments(),
                                               description=APP_NAME))
            elif item == ITEM_PRESET_SEND_TO:
                for preset in presets:
                    name = preset.display_name() if hasattr(preset, "display_name") else str(preset)
                    target = locations.send_to / f"{APP_NAME} - {_safe(name)}.lnk"
                    report.shortcuts.append(writer(target, launcher,
                                                   arguments=launcher.arguments(
                                                       f"--preset {preset.id} --start"),
                                                   description=name))
            elif item == ITEM_CONTEXT_MENU:
                report.keys.extend(_install_context_menu(locations, launcher, presets))
            elif item == ITEM_APP_PATHS:
                report.keys.extend(_install_app_paths(locations, launcher))
        except Exception as exc:
            log.exception("integration item %s failed", item)
            report.failed[item] = str(exc)
            continue
        report.installed.append(item)

    record.items = sorted(set(record.items) | set(report.installed))
    record.shortcuts = sorted(set(record.shortcuts) | {str(p) for p in report.shortcuts})
    record.keys = sorted(set(record.keys) | set(report.keys))
    save_record(record, locations.record)
    return report


def plan(items: Iterable[str], *, presets: Sequence[Any] = (),
         locations: Locations | None = None) -> dict[str, list[str]]:
    """What :func:`install` would create per item (``.lnk`` paths and ``HKCU\\...`` keys).

    Nothing is written; ``offconv shell install --dry-run`` prints this.  Unknown items map to an
    empty list, exactly like an item that has nothing to create (``preset_send_to`` without presets).
    """
    locations = locations or default_locations()
    planned: dict[str, list[str]] = {}
    for item in dict.fromkeys(items):
        targets: list[str] = []
        if item == ITEM_START_MENU:
            targets.append(str(locations.start_menu / SHORTCUT_NAME))
        elif item == ITEM_DESKTOP:
            targets.append(str(locations.desktop / SHORTCUT_NAME))
        elif item == ITEM_SEND_TO:
            targets.append(str(locations.send_to / SHORTCUT_NAME))
        elif item == ITEM_PRESET_SEND_TO:
            for preset in presets:
                name = preset.display_name() if hasattr(preset, "display_name") else str(preset)
                targets.append(str(locations.send_to / f"{APP_NAME} - {_safe(name)}.lnk"))
        elif item == ITEM_CONTEXT_MENU:
            targets.extend(f"HKCU\\{_context_root(locations, scope)}" for scope in ("*", "Directory"))
        elif item == ITEM_APP_PATHS:
            targets.append(f"HKCU\\{locations.app_paths_key}\\{EXE_KEY_NAME}")
        planned[item] = targets
    return planned


def _safe(name: str) -> str:
    """A ``.lnk``-safe file-name component."""
    cleaned = "".join("-" if ch in '<>:"/\\|?*' else ch for ch in name).strip(" .")
    return cleaned[:60] or "preset"


def remove(items: Iterable[str], *, locations: Locations | None = None) -> list[str]:
    """Remove the recorded artefacts of *items* and return the items actually removed."""
    locations = locations or default_locations()
    record = load_record(locations.record)
    wanted = [i for i in dict.fromkeys(items) if i in ITEMS]
    removed: list[str] = []
    for item in wanted:
        touched = False
        for path in list(record.shortcuts):
            if not _belongs_to(Path(path), item, locations):
                continue
            remove_shortcut(Path(path))
            record.shortcuts.remove(path)
            touched = True
        for key in list(record.keys):
            if not _key_belongs_to(key, item, locations):
                continue
            _delete_tree(key)
            record.keys.remove(key)
            touched = True
        if item in record.items:
            record.items.remove(item)
            touched = True
        if touched:
            removed.append(item)
    save_record(record, locations.record)
    return removed


def _belongs_to(path: Path, item: str, locations: Locations) -> bool:
    parent = path.parent
    if item == ITEM_START_MENU:
        return parent == locations.start_menu and path.name == SHORTCUT_NAME
    if item == ITEM_DESKTOP:
        return parent == locations.desktop and path.name == SHORTCUT_NAME
    if item == ITEM_SEND_TO:
        return parent == locations.send_to and path.name == SHORTCUT_NAME
    if item == ITEM_PRESET_SEND_TO:
        return parent == locations.send_to and path.name != SHORTCUT_NAME
    return False


def _key_belongs_to(key: str, item: str, locations: Locations) -> bool:
    if item == ITEM_CONTEXT_MENU:
        return key.startswith(locations.classes_key)
    if item == ITEM_APP_PATHS:
        return key.startswith(locations.app_paths_key)
    return False


def remove_all(*, locations: Locations | None = None) -> int:
    """Undo every recorded registration; returns how many artefacts were removed."""
    locations = locations or default_locations()
    record = load_record(locations.record)
    count = 0
    for path in record.shortcuts:
        if remove_shortcut(Path(path)):
            count += 1
    for key in record.keys:
        if _delete_tree(key):
            count += 1
    save_record(Record(), locations.record)
    return count


def status(*, locations: Locations | None = None) -> dict[str, bool]:
    """``{item: installed}`` derived from what is actually on disk / in the registry."""
    locations = locations or default_locations()
    record = load_record(locations.record)
    shortcuts = [Path(p) for p in record.shortcuts]
    return {
        ITEM_START_MENU: (locations.start_menu / SHORTCUT_NAME).is_file(),
        ITEM_DESKTOP: (locations.desktop / SHORTCUT_NAME).is_file(),
        ITEM_SEND_TO: (locations.send_to / SHORTCUT_NAME).is_file(),
        ITEM_PRESET_SEND_TO: any(p.parent == locations.send_to and p.name != SHORTCUT_NAME and p.is_file()
                                 for p in shortcuts),
        ITEM_CONTEXT_MENU: key_exists(_context_root(locations, "*")),
        ITEM_APP_PATHS: key_exists(f"{locations.app_paths_key}\\{EXE_KEY_NAME}"),
    }


# --------------------------------------------------------------------------- #
# AppUserModelID and the taskbar
# --------------------------------------------------------------------------- #

def set_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """``SetCurrentProcessExplicitAppUserModelID`` so taskbar grouping and pinning work."""
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(app_id))
    except Exception as exc:  # pragma: no cover - not Windows
        log.debug("AppUserModelID not set: %s", exc)
        return False
    return True


TBPF_NOPROGRESS = 0
TBPF_INDETERMINATE = 0x1
TBPF_NORMAL = 0x2
TBPF_ERROR = 0x4
TBPF_PAUSED = 0x8
CLSID_TASKBAR_LIST = "{56FDF344-FD6D-11d0-958A-006097C9A090}"
IID_ITASKBAR_LIST3 = "{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF}"


class TaskbarProgress:
    """``ITaskbarList3`` progress on the taskbar button; every call is a no-op when COM is absent."""

    def __init__(self) -> None:
        self._taskbar: Any | None = None
        self._failed = False

    def _interface(self) -> Any | None:
        if self._taskbar is not None or self._failed:
            return self._taskbar
        try:
            import ctypes
            from ctypes import HRESULT, c_int, c_ulonglong
            from ctypes.wintypes import HWND

            import comtypes
            import comtypes.client
            from comtypes import COMMETHOD, GUID, IUnknown

            class ITaskbarList3(IUnknown):
                _iid_ = GUID(IID_ITASKBAR_LIST3)
                _methods_ = [  # noqa: RUF012 - a COM vtable, not shared state
                    COMMETHOD([], HRESULT, "HrInit"),
                    COMMETHOD([], HRESULT, "AddTab", (["in"], HWND, "hwnd")),
                    COMMETHOD([], HRESULT, "DeleteTab", (["in"], HWND, "hwnd")),
                    COMMETHOD([], HRESULT, "ActivateTab", (["in"], HWND, "hwnd")),
                    COMMETHOD([], HRESULT, "SetActiveAlt", (["in"], HWND, "hwnd")),
                    COMMETHOD([], HRESULT, "MarkFullscreenWindow", (["in"], HWND, "hwnd"),
                              (["in"], c_int, "fullscreen")),
                    COMMETHOD([], HRESULT, "SetProgressValue", (["in"], HWND, "hwnd"),
                              (["in"], c_ulonglong, "completed"), (["in"], c_ulonglong, "total")),
                    COMMETHOD([], HRESULT, "SetProgressState", (["in"], HWND, "hwnd"),
                              (["in"], c_int, "flags")),
                ]

            _ = ctypes, comtypes  # imported for their side effects / typing only
            taskbar = comtypes.client.CreateObject(CLSID_TASKBAR_LIST, interface=ITaskbarList3)
            taskbar.HrInit()
            self._taskbar = taskbar
        except Exception as exc:
            log.debug("taskbar progress unavailable: %s", exc)
            self._failed = True
            return None
        return self._taskbar

    def set_progress(self, hwnd: int, fraction: float) -> None:
        taskbar = self._interface()
        if taskbar is None or not hwnd:
            return
        try:
            taskbar.SetProgressState(hwnd, TBPF_NORMAL)
            taskbar.SetProgressValue(hwnd, int(max(0.0, min(1.0, fraction)) * 1000), 1000)
        except Exception as exc:  # pragma: no cover - COM hiccup
            log.debug("SetProgressValue failed: %s", exc)

    def set_state(self, hwnd: int, state: int) -> None:
        taskbar = self._interface()
        if taskbar is None or not hwnd:
            return
        try:
            taskbar.SetProgressState(hwnd, int(state))
        except Exception as exc:  # pragma: no cover - COM hiccup
            log.debug("SetProgressState failed: %s", exc)

    def clear(self, hwnd: int) -> None:
        self.set_state(hwnd, TBPF_NOPROGRESS)
