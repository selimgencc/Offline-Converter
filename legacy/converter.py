"""
offline_converter.py
Tam özellikli offline converter:
 - Çoklu dosya & klasör (isteğe bağlı recursive)
 - ThreadPoolExecutor (sınırlı worker)
 - Retry mekanizması
 - Tek session temp dizini
 - LibreOffice fallback
 - Drag and drop (opsiyonel, tkinterdnd2 ile)
 - Tema seçimi, ayar kaydetme
 - Progress bar ve 'which file' göstergesi
 - Open output folder, ses bildirimi
 - Logging
"""

import os
import sys
import tempfile
import shutil
import threading
import queue
import json
import logging
import subprocess
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import comtypes
import comtypes.client

import ttkbootstrap as ttk
from ttkbootstrap.constants import *
from tkinter import filedialog, messagebox, END
from ttkbootstrap.dialogs import Messagebox

# Optional drag-and-drop support
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    DND_AVAILABLE = True
except Exception:
    DND_AVAILABLE = False

# Cross-platform sound
try:
    import winsound
    WINSOUND_AVAILABLE = True
except Exception:
    WINSOUND_AVAILABLE = False

# -------------------------
# Config / Logging / Paths
# -------------------------

APP_NAME = "Offline Converter"
SETTINGS_FILE = Path.home() / ".converter_settings.json"
LOG_FILE = Path.cwd() / "converter.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout)
    ]
)

# Default settings
DEFAULT_SETTINGS = {
    "theme": "vapor",
    "last_output_dir": "",
    "max_workers": None  # None -> auto
}

# Load/save settings
def load_settings():
    try:
        if SETTINGS_FILE.exists():
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        logging.exception("Failed loading settings")
    return DEFAULT_SETTINGS.copy()

def save_settings(settings):
    try:
        SETTINGS_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except Exception:
        logging.exception("Failed saving settings")

settings = load_settings()

# Create a single session temp dir
SESSION_TEMP_DIR = Path(tempfile.mkdtemp(prefix="converter_session_"))
logging.info(f"Session temp dir: {SESSION_TEMP_DIR}")

def cleanup_session():
    try:
        shutil.rmtree(SESSION_TEMP_DIR, ignore_errors=True)
        logging.info("Session temp cleaned up.")
    except Exception:
        logging.exception("Error cleaning temp")

# -------------------------
# Utility helpers
# -------------------------

def ensure_unique_output(path: Path) -> Path:
    """
    If path exists, append " (1)", " (2)" before extension.
    """
    p = Path(path)
    if not p.exists():
        return p
    stem = p.stem
    suffix = p.suffix
    parent = p.parent
    i = 1
    while True:
        candidate = parent / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
        i += 1

def open_folder(path):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)
        elif sys.platform.startswith("darwin"):
            subprocess.run(["open", path])
        else:
            subprocess.run(["xdg-open", path])
    except Exception:
        logging.exception("Failed to open folder")

def center_window(window, width=900, height=750):
    """Center the window on the screen (works with both Tk and ttkbootstrap.Window)"""
    try:
        screen_width = window.winfo_screenwidth()
        screen_height = window.winfo_screenheight()
        x = (screen_width // 2) - (width // 2)
        y = (screen_height // 2) - (height // 2)
        window.geometry(f'{width}x{height}+{x}+{y}')
    except Exception:
        # If centering fails, just use default position
        pass

def play_done_sound():
    try:
        if WINSOUND_AVAILABLE:
            winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS)
        else:
            # fallback: terminal bell
            print("\a")
    except Exception:
        logging.exception("Failed to play sound")

def find_libreoffice_executable():
    # Common names
    candidates = ["soffice", "libreoffice"]
    for c in candidates:
        p = shutil.which(c)
        if p:
            return p
    return None

LIBREOFFICE_BIN = find_libreoffice_executable()

# -------------------------
# Conversion implementations
# Each conversion returns None on success or raises Exception
# -------------------------

RETRY_ATTEMPTS = 2

def try_libreoffice_convert(input_path: str, output_dir: str):
    """Try LibreOffice headless conversion as fallback. Returns output file path if success else raise."""
    if not LIBREOFFICE_BIN:
        raise RuntimeError("LibreOffice not found")
    try:
        cmd = [LIBREOFFICE_BIN, "--headless", "--convert-to", "pdf", "--outdir", str(output_dir), str(input_path)]
        logging.info("Running LibreOffice fallback: %s", " ".join(cmd))
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        logging.debug(proc.stdout.decode(errors="ignore"))
        if proc.returncode != 0:
            raise RuntimeError(f"LibreOffice conversion failed: {proc.stderr.decode(errors='ignore')}")
        output_file = Path(output_dir) / (Path(input_path).stem + ".pdf")
        if not output_file.exists():
            raise RuntimeError("LibreOffice claimed success but output not found.")
        return str(output_file)
    except Exception:
        logging.exception("LibreOffice fallback failed")
        raise

def convert_with_retries(conv_func, input_path, output_path, retries=RETRY_ATTEMPTS):
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            conv_func(input_path, output_path)
            return
        except Exception as e:
            last_exc = e
            logging.warning("Attempt %d failed for %s: %s", attempt, input_path, e)
    
    # For formats that need LibreOffice (rtf, odt, txt, csv, ods), try LibreOffice first
    ext = Path(input_path).suffix.lower()
    libreoffice_formats = [".rtf", ".odt", ".txt", ".csv", ".ods"]
    if ext in libreoffice_formats and LIBREOFFICE_BIN:
        logging.info("Using LibreOffice for format: %s", ext)
        try:
            fallback_out = try_libreoffice_convert(input_path, Path(output_path).parent)
            fallback_path = Path(fallback_out)
            final = ensure_unique_output(Path(output_path))
            if fallback_path != final:
                fallback_path.replace(final)
            logging.info("LibreOffice conversion successful: %s", final)
            return
        except Exception as e:
            logging.warning("LibreOffice conversion failed: %s", e)
    
    # retries exhausted, try LibreOffice fallback if available
    if LIBREOFFICE_BIN:
        logging.info("Retry attempts exhausted, trying LibreOffice fallback for: %s", input_path)
        try:
            fallback_out = try_libreoffice_convert(input_path, Path(output_path).parent)
            # if this succeeds, move to expected output_path (ensure unique)
            fallback_path = Path(fallback_out)
            final = ensure_unique_output(Path(output_path))
            if fallback_path != final:
                fallback_path.replace(final)
            logging.info("LibreOffice fallback produced: %s -> moved to %s", fallback_out, final)
            return
        except Exception:
            logging.exception("Fallback also failed")
    raise last_exc

# COM-based converters (use session temp dir with unique names)
def convert_powerpoint_to_pdf_safe(input_path, output_path):
    # Use unique temp file names to avoid conflicts
    unique_id = uuid.uuid4().hex[:8]
    temp_in = SESSION_TEMP_DIR / f"{Path(input_path).stem}_{unique_id}{Path(input_path).suffix}"
    temp_out = SESSION_TEMP_DIR / f"{Path(input_path).stem}_{unique_id}.pdf"
    shutil.copy2(input_path, temp_in)
    powerpoint = None
    presentation = None
    try:
        comtypes.CoInitialize()
        powerpoint = comtypes.client.CreateObject("PowerPoint.Application")
        powerpoint.Visible = 1
        presentation = powerpoint.Presentations.Open(str(temp_in), WithWindow=False, ReadOnly=True)
        presentation.SaveAs(str(temp_out), 32)  # 32 = ppSaveAsPDF
        if not temp_out.exists():
            raise RuntimeError("PDF was not created")
        shutil.copy2(str(temp_out), output_path)
    finally:
        try:
            if presentation:
                presentation.Close()
        except Exception:
            logging.exception("Error closing presentation")
        try:
            if powerpoint:
                powerpoint.Quit()
        except Exception:
            logging.exception("Error quitting powerpoint")
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass
        # Cleanup temp files
        try:
            if temp_in.exists():
                temp_in.unlink()
            if temp_out.exists():
                temp_out.unlink()
        except Exception:
            pass

def convert_word_to_pdf_safe(input_path, output_path):
    # Use unique temp file names to avoid conflicts
    unique_id = uuid.uuid4().hex[:8]
    temp_in = SESSION_TEMP_DIR / f"{Path(input_path).stem}_{unique_id}{Path(input_path).suffix}"
    temp_out = SESSION_TEMP_DIR / f"{Path(input_path).stem}_{unique_id}.pdf"
    shutil.copy2(input_path, temp_in)
    word = None
    doc = None
    try:
        comtypes.CoInitialize()
        word = comtypes.client.CreateObject("Word.Application")
        word.Visible = 0
        doc = word.Documents.Open(str(temp_in), ReadOnly=True)
        doc.SaveAs(str(temp_out), 17)  # 17 = wdFormatPDF
        if not temp_out.exists():
            raise RuntimeError("PDF was not created")
        shutil.copy2(str(temp_out), output_path)
    finally:
        try:
            if doc:
                doc.Close(SaveChanges=False)
        except Exception:
            logging.exception("Error closing doc")
        try:
            if word:
                word.Quit(SaveChanges=False)
        except Exception:
            logging.exception("Error quitting word")
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass
        # Cleanup temp files
        try:
            if temp_in.exists():
                temp_in.unlink()
            if temp_out.exists():
                temp_out.unlink()
        except Exception:
            pass

def convert_excel_to_pdf_safe(input_path, output_path):
    # Use unique temp file names to avoid conflicts
    unique_id = uuid.uuid4().hex[:8]
    temp_in = SESSION_TEMP_DIR / f"{Path(input_path).stem}_{unique_id}{Path(input_path).suffix}"
    temp_out = SESSION_TEMP_DIR / f"{Path(input_path).stem}_{unique_id}.pdf"
    shutil.copy2(input_path, temp_in)
    excel = None
    workbook = None
    try:
        comtypes.CoInitialize()
        excel = comtypes.client.CreateObject("Excel.Application")
        excel.Visible = 0
        workbook = excel.Workbooks.Open(str(temp_in))
        workbook.ExportAsFixedFormat(0, str(temp_out))  # 0 = xlTypePDF
        if not temp_out.exists():
            raise RuntimeError("PDF was not created")
        shutil.copy2(str(temp_out), output_path)
    finally:
        try:
            if workbook:
                workbook.Close(SaveChanges=False)
        except Exception:
            logging.exception("Error closing workbook")
        try:
            if excel:
                excel.Quit()
        except Exception:
            logging.exception("Error quitting excel")
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass
        # Cleanup temp files
        try:
            if temp_in.exists():
                temp_in.unlink()
            if temp_out.exists():
                temp_out.unlink()
        except Exception:
            pass

# Mapping
POWERPOINT_EXTENSIONS = [
    ".ppt", ".pptx", ".pps", ".ppsx", ".pot", ".potx", ".potm", ".ppsm"
]

WORD_EXTENSIONS = [
    ".doc", ".docx", ".docm", ".dot", ".dotx", ".rtf", ".odt", ".txt"
]

EXCEL_EXTENSIONS = [
    ".xls", ".xlsx", ".xlsm", ".xlsb", ".csv", ".ods"
]

CONVERSION_OPTIONS = {
    "PowerPoint → PDF": {
        "function": convert_powerpoint_to_pdf_safe,
        "extensions": POWERPOINT_EXTENSIONS,
        "filetypes": [("PowerPoint files", "*.ppt *.pptx *.pps *.ppsx *.pot *.potx *.potm *.ppsm")],
        "short_name": "PowerPoint",
        "icon": "📊"
    },
    "Word → PDF": {
        "function": convert_word_to_pdf_safe,
        "extensions": WORD_EXTENSIONS,
        "filetypes": [("Word files", "*.doc *.docx *.docm *.dot *.dotx *.rtf *.odt *.txt"), ("All files", "*.*")],
        "short_name": "Word",
        "icon": "📄"
    },
    "Excel → PDF": {
        "function": convert_excel_to_pdf_safe,
        "extensions": EXCEL_EXTENSIONS,
        "filetypes": [("Excel files", "*.xls *.xlsx *.xlsm *.xlsb *.csv *.ods"), ("All files", "*.*")],
        "short_name": "Excel",
        "icon": "📈"
    },
    "Mixed (Office)": {
        "function": None,  # handled dynamically
        "extensions": POWERPOINT_EXTENSIONS + WORD_EXTENSIONS + EXCEL_EXTENSIONS,
        "filetypes": [("Supported files", "*.ppt *.pptx *.pps *.ppsx *.pot *.potx *.potm *.ppsm *.doc *.docx *.docm *.dot *.dotx *.rtf *.odt *.txt *.xls *.xlsx *.xlsm *.xlsb *.csv *.ods"), ("All files", "*.*")],
        "short_name": "Mixed",
        "icon": "📁"
    }
}

# -------------------------
# GUI Application
# -------------------------

class ConverterApp:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_NAME)
        self.theme_name = settings.get("theme", "vapor")
        self.root.minsize(900, 650)
        # Center window (works with both Tk and ttkbootstrap.Window)
        center_window(self.root, 950, 700)
        self.result_queue = queue.Queue()
        self.total_files = 0
        self.success_count = 0
        self.fail_count = 0
        self.active_futures = []
        self.executor = None
        self.stop_event = threading.Event()
        self.converting = False

        # Apply theme
        self.style = ttk.Style(theme=self.theme_name)
        
        # Main container with padding
        self.main_container = ttk.Frame(root, padding=15)
        self.main_container.pack(fill=BOTH, expand=True)

        # Header section with gradient-like effect
        header_frame = ttk.Frame(self.main_container)
        header_frame.pack(fill=X, pady=(0, 12))
        
        title_label = ttk.Label(
            header_frame,
            text="⚡ Offline Converter",
            font=("Segoe UI", 24, "bold"),
            bootstyle="primary"
        )
        title_label.pack(anchor="w")
        
        subtitle_label = ttk.Label(
            header_frame,
            text="Convert Office documents to PDF instantly • Fast • Reliable • Offline",
            font=("Segoe UI", 9),
            bootstyle="secondary"
        )
        subtitle_label.pack(anchor="w", pady=(2, 0))

        # Configuration card
        config_card = ttk.Labelframe(
            self.main_container,
            text="⚙️ Configuration",
            padding=12,
            bootstyle="info"
        )
        config_card.pack(fill=X, pady=(0, 10))

        config_grid = ttk.Frame(config_card)
        config_grid.pack(fill=X)

        # Conversion type
        ttk.Label(config_grid, text="📋 Conversion Type:", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=6
        )
        self.conversion_var = ttk.StringVar()
        conv_keys = list(CONVERSION_OPTIONS.keys())
        self.conversion_combo = ttk.Combobox(
            config_grid,
            textvariable=self.conversion_var,
            values=conv_keys,
            state="readonly",
            width=28,
            bootstyle="primary"
        )
        self.conversion_combo.grid(row=0, column=1, padx=8, pady=6, sticky="w")
        self.conversion_combo.current(0)

        # Theme selector
        ttk.Label(config_grid, text="🎨 Theme:", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=2, sticky="w", padx=(20, 10), pady=6
        )
        self.theme_var = ttk.StringVar(value=self.theme_name)
        themes = ["vapor", "morph", "litera", "cosmo", "flatly", "journal", "darkly", "solar", "superhero", "cyborg"]
        self.theme_combo = ttk.Combobox(
            config_grid,
            textvariable=self.theme_var,
            values=themes,
            state="readonly",
            width=14,
            bootstyle="primary"
        )
        self.theme_combo.grid(row=0, column=3, padx=8, pady=6, sticky="w")
        self.theme_combo.bind("<<ComboboxSelected>>", self.on_theme_change)

        # Max workers
        ttk.Label(config_grid, text="⚡ Max Workers:", font=("Segoe UI", 9, "bold")).grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=6
        )
        mw = settings.get("max_workers", None)
        self.max_workers_var = ttk.IntVar(value=mw if mw else (min(8, (os.cpu_count() or 2) + 2)))
        self.max_workers_spin = ttk.Spinbox(
            config_grid,
            from_=1,
            to=32,
            textvariable=self.max_workers_var,
            width=8,
            bootstyle="primary"
        )
        self.max_workers_spin.grid(row=1, column=1, sticky="w", padx=8, pady=6)

        # Include subfolders
        self.include_subfolders_var = ttk.BooleanVar(value=False)
        ttk.Checkbutton(
            config_grid,
            text="📂 Include Subfolders",
            variable=self.include_subfolders_var,
            bootstyle="primary-round-toggle"
        ).grid(row=1, column=2, columnspan=2, sticky="w", padx=8, pady=6)

        # Action buttons frame
        action_frame = ttk.Frame(self.main_container)
        action_frame.pack(fill=X, pady=(0, 10))

        # Left side buttons
        btn_left = ttk.Frame(action_frame)
        btn_left.pack(side=LEFT, fill=X, expand=True)

        self.select_files_btn = ttk.Button(
            btn_left,
            text="📄 Select Files",
            command=self.select_files,
            bootstyle="primary",
            width=16
        )
        self.select_files_btn.pack(side=LEFT, padx=(0, 8))

        self.select_folder_btn = ttk.Button(
            btn_left,
            text="📁 Select Folder",
            command=self.select_folder,
            bootstyle="secondary",
            width=16
        )
        self.select_folder_btn.pack(side=LEFT, padx=(0, 8))

        self.output_folder_btn = ttk.Button(
            btn_left,
            text="📤 Set Output Folder",
            command=self.select_output_folder,
            bootstyle="info",
            width=18
        )
        self.output_folder_btn.pack(side=LEFT, padx=(0, 8))

        # Right side button
        self.open_output_btn = ttk.Button(
            action_frame,
            text="🔓 Open Output",
            command=self.open_output_folder,
            bootstyle="success-outline",
            width=16
        )
        self.open_output_btn.pack(side=RIGHT)

        # Drag and drop hint
        if DND_AVAILABLE:
            dnd_label = ttk.Label(
                self.main_container,
                text="💡 Tip: Drag & drop files or folders onto this window",
                font=("Segoe UI", 8),
                bootstyle="info"
            )
            dnd_label.pack(anchor="w", pady=(0, 10))
        else:
            dnd_label = ttk.Label(
                self.main_container,
                text="💡 Tip: Use buttons above to select files (Drag & drop not available)",
                font=("Segoe UI", 8),
                bootstyle="secondary"
            )
            dnd_label.pack(anchor="w", pady=(0, 10))

        # File list card - constrained height using Frame with maxheight
        list_card_frame = ttk.Frame(self.main_container)
        list_card_frame.pack(fill=X, pady=(0, 10))
        
        list_card = ttk.Labelframe(
            list_card_frame,
            text="📋 Selected Files (0)",
            padding=8,
            bootstyle="info"
        )
        list_card.pack(fill=X)

        # Scrollable file list container - limit height
        list_container = ttk.Frame(list_card)
        list_container.pack(fill=X, padx=4, pady=4)
        # Force container to respect treeview height
        list_container.pack_propagate(False)

        # Treeview with scrollbar - fixed height
        tree_frame = ttk.Frame(list_container)
        tree_frame.pack(fill=X)

        file_scrollbar = ttk.Scrollbar(tree_frame, orient="vertical")
        file_scrollbar.pack(side=RIGHT, fill=Y)

        self.file_listbox = ttk.Treeview(
            tree_frame,
            columns=("status",),
            show="tree headings",
            yscrollcommand=file_scrollbar.set,
            bootstyle="primary",
            height=4  # Show 4 rows max
        )
        self.file_listbox.heading("#0", text="File Name")
        self.file_listbox.heading("status", text="Status")
        self.file_listbox.column("#0", width=550, stretch=True)
        self.file_listbox.column("status", width=100, stretch=False)
        self.file_listbox.pack(side=LEFT, fill=X, expand=True)
        file_scrollbar.config(command=self.file_listbox.yview)
        
        # Store reference to update title
        self.list_card = list_card

        # Status and progress card
        status_card = ttk.Labelframe(
            self.main_container,
            text="📊 Progress",
            padding=12,
            bootstyle="success"
        )
        status_card.pack(fill=X, pady=(0, 10))

        self.progress = ttk.Progressbar(
            status_card,
            mode="determinate",
            bootstyle="success-striped",
            length=400
        )
        self.progress.pack(fill=X, pady=(0, 8))

        self.status_label = ttk.Label(
            status_card,
            text="✨ Ready to convert",
            font=("Segoe UI", 10, "bold"),
            bootstyle="success"
        )
        self.status_label.pack(anchor="w")

        self.detail_label = ttk.Label(
            status_card,
            text="",
            font=("Segoe UI", 8),
            bootstyle="secondary"
        )
        self.detail_label.pack(anchor="w", pady=(2, 0))

        # Bottom action buttons
        bottom_frame = ttk.Frame(self.main_container)
        bottom_frame.pack(fill=X, pady=(5, 0))

        self.start_btn = ttk.Button(
            bottom_frame,
            text="🚀 Start Conversion",
            command=self.start_conversion,
            bootstyle="success",
            width=20
        )
        self.start_btn.pack(side=LEFT, padx=(0, 10))

        self.cancel_btn = ttk.Button(
            bottom_frame,
            text="⏹️ Cancel",
            command=self.cancel_conversion,
            bootstyle="danger-outline",
            width=16
        )
        self.cancel_btn.pack(side=LEFT)

        # Footer
        footer_label = ttk.Label(
            bottom_frame,
            text="Made with ❤️ by Selim Genç",
            font=("Segoe UI", 9),
            bootstyle="secondary"
        )
        footer_label.pack(side=RIGHT)

        # File list + internal state
        self.input_files = []  # list of (input_path, conv_func)
        self.output_dir = settings.get("last_output_dir", "") or None
        self.file_items = {}  # map input_path to tree item

        # Initialize executor lazily
        self.executor = None

        # Drag-and-drop binding if available
        if DND_AVAILABLE:
            try:
                self.root.drop_target_register(DND_FILES)
                self.root.dnd_bind('<<Drop>>', self._on_drop)
            except Exception:
                logging.exception("Failed to register DnD")

        # Periodic queue poll
        self.root.after(200, self._process_result_queue)

        # Ensure cleanup at exit
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -------------------------
    # UI actions
    # -------------------------
    def on_theme_change(self, event=None):
        new_theme = self.theme_var.get()
        settings["theme"] = new_theme
        save_settings(settings)
        try:
            self.style.theme_use(new_theme)
            self.theme_name = new_theme
            self.status_label.config(text=f"🎨 Theme changed to {new_theme}", bootstyle="info")
            self.root.after(2000, lambda: self.status_label.config(text="✨ Ready to convert", bootstyle="success") if not self.converting else None)
        except Exception:
            logging.exception("Failed to apply theme")

    def select_output_folder(self):
        d = filedialog.askdirectory(title="Select output folder")
        if d:
            self.output_dir = d
            settings["last_output_dir"] = d
            save_settings(settings)
            self.status_label.config(text=f"📤 Output folder: {Path(d).name}", bootstyle="info")

    def open_output_folder(self):
        target = self.output_dir or os.getcwd()
        if not os.path.isdir(target):
            Messagebox.show_info("No folder", "No output folder set and current working directory invalid.")
            return
        open_folder(target)

    def select_files(self):
        conv_type = self.conversion_var.get()
        details = CONVERSION_OPTIONS[conv_type]
        filetypes = details["filetypes"]
        files = filedialog.askopenfilenames(title="Select files", filetypes=filetypes)
        if not files:
            return
        self._gather_input_files(list(files), conv_type)
        self._update_file_list()
        self.status_label.config(text=f"✅ {len(self.input_files)} file(s) queued", bootstyle="success")

    def select_folder(self):
        conv_type = self.conversion_var.get()
        details = CONVERSION_OPTIONS[conv_type]
        folder = filedialog.askdirectory(title="Select folder")
        if not folder:
            return
        # Walk folder
        include_sub = self.include_subfolders_var.get()
        collected = []
        if include_sub:
            for root_dir, dirs, files in os.walk(folder):
                for f in files:
                    if Path(f).suffix.lower() in details["extensions"]:
                        collected.append(os.path.join(root_dir, f))
        else:
            for f in os.listdir(folder):
                full_path = os.path.join(folder, f)
                if os.path.isfile(full_path) and Path(f).suffix.lower() in details["extensions"]:
                    collected.append(full_path)
        if not collected:
            Messagebox.show_info("No files", "No supported files found in selected folder.")
            return
        self._gather_input_files(collected, conv_type)
        self._update_file_list()
        self.status_label.config(text=f"✅ {len(self.input_files)} file(s) queued", bootstyle="success")

    def _update_file_list(self):
        # Clear existing items
        for item in self.file_listbox.get_children():
            self.file_listbox.delete(item)
        self.file_items.clear()
        
        # Update list card title
        self.list_card.config(text=f"📋 Selected Files ({len(self.input_files)})")
        
        # Add files to list
        for input_path, _ in self.input_files:
            filename = Path(input_path).name
            item = self.file_listbox.insert("", END, text=filename, values=("⏳ Pending",))
            self.file_items[input_path] = item

    def _on_drop(self, event):
        # event.data might contain space-separated filenames, possibly wrapped with {}
        raw = event.data
        if not raw:
            return
        # parse
        items = self._parse_dnd_files(raw)
        # separate folders and files
        files = []
        for it in items:
            p = Path(it)
            if p.is_dir():
                # treat as folder selection
                conv_type = self.conversion_var.get()
                details = CONVERSION_OPTIONS[conv_type]
                include_sub = self.include_subfolders_var.get()
                if include_sub:
                    for root_dir, dirs, fnames in os.walk(str(p)):
                        for f in fnames:
                            if Path(f).suffix.lower() in details["extensions"]:
                                files.append(os.path.join(root_dir, f))
                else:
                    for f in os.listdir(p):
                        full_path = p / f
                        if full_path.is_file() and Path(f).suffix.lower() in details["extensions"]:
                            files.append(str(full_path))
            else:
                files.append(str(p))
        if files:
            self._gather_input_files(files, self.conversion_var.get())
            self._update_file_list()
            self.status_label.config(text=f"✅ {len(self.input_files)} file(s) queued (via DnD)", bootstyle="success")

    def _parse_dnd_files(self, raw):
        # handle formats like '{C:\path with spaces\file.pptx} {C:\another\file.docx}'
        res = []
        cur = ""
        in_brace = False
        for ch in raw:
            if ch == "{":
                in_brace = True
                cur = ""
            elif ch == "}":
                in_brace = False
                if cur:
                    res.append(cur)
                cur = ""
            elif ch == " " and not in_brace:
                if cur:
                    res.append(cur)
                    cur = ""
            else:
                cur += ch
        if cur:
            res.append(cur)
        return res

    def _gather_input_files(self, paths, conv_type):
        # determine conv func per file (support mixed)
        details = CONVERSION_OPTIONS[conv_type]
        for p in paths:
            ext = Path(p).suffix.lower()
            func = None
            if details["function"] is None:
                # choose per extension
                for key, val in CONVERSION_OPTIONS.items():
                    if val["function"] and ext in val["extensions"]:
                        func = val["function"]
                        break
            else:
                func = details["function"]
            if func is None:
                logging.warning("No converter for %s", p)
                continue
            # Avoid duplicates
            if not any(inp == p for inp, _ in self.input_files):
                self.input_files.append((p, func))

    # -------------------------
    # Execution
    # -------------------------
    def start_conversion(self):
        if not self.input_files:
            Messagebox.show_warning("No files", "Please select files or folders first.")
            return
        
        if self.converting:
            Messagebox.show_warning("Already running", "Conversion is already in progress.")
            return

        # prepare executor
        max_workers = int(self.max_workers_var.get()) if self.max_workers_var.get() else (min(8, (os.cpu_count() or 2) + 2))
        settings["max_workers"] = max_workers
        settings["theme"] = self.theme_var.get()
        save_settings(settings)

        self.converting = True
        self.executor = ThreadPoolExecutor(max_workers=max_workers)
        self.success_count = 0
        self.fail_count = 0
        self.total_files = len(self.input_files)
        self.progress["maximum"] = self.total_files
        self.progress["value"] = 0
        self.status_label.config(text=f"🚀 Starting conversion of {self.total_files} file(s)...", bootstyle="info")
        self.start_btn.config(state=DISABLED)
        self.select_files_btn.config(state=DISABLED)
        self.select_folder_btn.config(state=DISABLED)
        self.output_folder_btn.config(state=DISABLED)
        self.conversion_combo.config(state=DISABLED)

        # Update file list status
        for input_path in self.file_items:
            self.file_listbox.set(self.file_items[input_path], "status", "⏳ Waiting")

        # Submit tasks
        futures = []
        for idx, (input_path, func) in enumerate(self.input_files, start=1):
            out_dir = self.output_dir or os.path.dirname(input_path)
            out_file = Path(out_dir) / (Path(input_path).stem + ".pdf")
            out_file = ensure_unique_output(out_file)
            # wrap conv with retry
            futures.append(self.executor.submit(self._task_wrapper, func, input_path, str(out_file), idx))

        self.active_futures = futures

        # Start a watcher thread that waits and puts results into queue
        watcher = threading.Thread(target=self._watch_futures, args=(futures,), daemon=True)
        watcher.start()

    def _task_wrapper(self, func, input_path, output_path, idx):
        """
        Runs in executor thread. Updates GUI via queue.
        """
        basename = Path(input_path).name
        self.result_queue.put(("file_start", idx, basename, input_path))
        try:
            convert_with_retries(func, input_path, output_path)
            self.result_queue.put(("success", output_path, basename, input_path))
        except Exception as e:
            logging.exception("Conversion failed for %s", input_path)
            self.result_queue.put(("error", input_path, str(e), input_path))
        return

    def _watch_futures(self, futures):
        # wait for all to complete
        for fut in as_completed(futures):
            # just iterate; results are already posted
            pass
        # all done
        self.result_queue.put(("all_done",))

    def cancel_conversion(self):
        # try to cancel futures
        if not self.active_futures or not self.converting:
            return
        # shutdown executor
        try:
            self.executor.shutdown(wait=False, cancel_futures=True)
            self.result_queue.put(("cancelled",))
        except Exception:
            logging.exception("Error cancelling executor")
            self.result_queue.put(("cancelled",))

    # -------------------------
    # Result queue processing (main thread)
    # -------------------------
    def _process_result_queue(self):
        try:
            while True:
                item = self.result_queue.get_nowait()
                if not item:
                    continue
                tag = item[0]
                if tag == "file_start":
                    _, idx, name, input_path = item
                    self.detail_label.config(text=f"🔄 Processing ({idx}/{self.total_files}): {name}")
                    if input_path in self.file_items:
                        self.file_listbox.set(self.file_items[input_path], "status", "🔄 Processing")
                elif tag == "success":
                    _, out_path, name, input_path = item
                    self.success_count += 1
                    self.progress["value"] = self.success_count + self.fail_count
                    progress_pct = int((self.success_count + self.fail_count) / self.total_files * 100) if self.total_files > 0 else 0
                    self.status_label.config(
                        text=f"✅ {self.success_count} successful • ❌ {self.fail_count} failed • 📊 {progress_pct}%",
                        bootstyle="success"
                    )
                    if input_path in self.file_items:
                        self.file_listbox.set(self.file_items[input_path], "status", "✅ Done")
                    logging.info("Converted: %s -> %s", name, out_path)
                elif tag == "error":
                    _, input_path, err, _ = item
                    self.fail_count += 1
                    self.progress["value"] = self.success_count + self.fail_count
                    progress_pct = int((self.success_count + self.fail_count) / self.total_files * 100) if self.total_files > 0 else 0
                    self.status_label.config(
                        text=f"✅ {self.success_count} successful • ❌ {self.fail_count} failed • 📊 {progress_pct}%",
                        bootstyle="danger"
                    )
                    if input_path in self.file_items:
                        self.file_listbox.set(self.file_items[input_path], "status", "❌ Failed")
                    logging.error("Failed: %s, %s", input_path, err)
                elif tag == "all_done":
                    self._on_all_done()
                elif tag == "cancelled":
                    self.status_label.config(text="⏹️ Conversion cancelled", bootstyle="warning")
                    self._reset_ui()
        except queue.Empty:
            pass
        finally:
            self.root.after(200, self._process_result_queue)

    def _reset_ui(self):
        self.converting = False
        self.start_btn.config(state=NORMAL)
        self.select_files_btn.config(state=NORMAL)
        self.select_folder_btn.config(state=NORMAL)
        self.output_folder_btn.config(state=NORMAL)
        self.conversion_combo.config(state="readonly")

    def _on_all_done(self):
        self.converting = False
        self.detail_label.config(text="")
        self._reset_ui()
        progress_pct = int((self.success_count + self.fail_count) / self.total_files * 100) if self.total_files > 0 else 0
        msg = f"✨ Conversion Complete!\n\n✅ {self.success_count} successful\n❌ {self.fail_count} failed\n📊 {progress_pct}% complete"
        Messagebox.show_info("🎉 Done", msg)
        play_done_sound()
        logging.info("All conversions done: %s successful, %s failed", self.success_count, self.fail_count)
        
        # Update final status
        self.status_label.config(
            text=f"✨ Complete! ✅ {self.success_count} • ❌ {self.fail_count}",
            bootstyle="success" if self.fail_count == 0 else "warning"
        )
        
        # open output folder if available
        if self.output_dir:
            if messagebox.askyesno("Open folder?", "Open output folder?"):
                open_folder(self.output_dir)
        
        # Clear file list after a delay
        self.root.after(3000, self._clear_file_list)

    def _clear_file_list(self):
        self.input_files = []
        self.file_items.clear()
        for item in self.file_listbox.get_children():
            self.file_listbox.delete(item)
        self.status_label.config(text="✨ Ready to convert", bootstyle="success")

    def _on_close(self):
        # ask if running
        if self.converting and self.active_futures:
            if not messagebox.askyesno("Exit", "Conversions are running. Exit anyway?"):
                return
        try:
            if self.executor:
                self.executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        cleanup_session()
        self.root.destroy()

# -------------------------
# Program entry
# -------------------------

def main():
    # Use TkinterDnD root if available, otherwise use ttk.Window
    if DND_AVAILABLE:
        root = TkinterDnD.Tk()
        # Apply theme to TkinterDnD root
        try:
            style = ttk.Style(theme=settings.get("theme", "vapor"))
        except Exception:
            style = ttk.Style(theme="vapor")
    else:
        root = ttk.Window(themename=settings.get("theme", "vapor"))

    app = ConverterApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()

