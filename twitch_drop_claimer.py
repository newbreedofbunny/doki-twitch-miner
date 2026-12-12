"""
Twitch Drop Miner - earns Twitch drops for you and claims them automatically.
Doki Doki Literature Club theme, Monika edition.

  * Campaigns: every drop campaign currently live on Twitch, with search.
    Queue specific drops (e.g. Rust streamer drops) or tick "Mine game".
  * The miner reports watch time (no video is downloaded), shows live progress
    bars and claims each drop as soon as it completes.
  * Multiple Twitch accounts, two themes ("Doki Doki" / "Just Monika"),
    and optional start with Windows.

Run:  pythonw twitch_drop_claimer.py   (or double-click Start.bat)
Only the Python standard library is used.
"""

import os
import queue
import sys
import threading
import traceback
import webbrowser
import tkinter as tk
from datetime import datetime
from tkinter import ttk, messagebox

from twitch_api import (
    APP_DIR, APP_VERSION, AccountStore, CLIENT_URL, DROPS_PAGE_URL, SETTINGS_FILE, TwitchClient, TwitchError,
    game_slug, load_settings, save_json,
)
from miner import CACHE_FILE, CampaignStore, Discovery, Miner, fmt_minutes
import tray
import updater
from doki_theme import (
    ASSETS, MASCOT_H, MASCOT_W, PALETTES, DotCanvas, MenuButton, Sidebar, download_fonts, load_private_fonts,
    make_fonts, missing_fonts, refresh_fonts,
)

try:
    import winreg
except ImportError:  # not on Windows
    winreg = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "TwitchDropMiner"
APP_ID = "Moni.TwitchDropMiner"  # taskbar identity; must match the desktop shortcut's AppUserModelID
FILTERS = ["All campaigns", "Queued drops", "Streamer drops", "Picked games", "Available to mine",
           "Ready to claim", "Completed"]
STATE_COLORS = {
    "Mining": "accent", "Ready to claim": "success", "Queued": "fg", "Available": "muted", "Offline": "muted",
    "Not progressing": "warn", "Account not linked": "danger", "Upcoming": "muted", "Completed": "success",
    "Ended": "muted",
}
PAD = 16
MAX_LOG_LINES = 2000
LOG_FILE = os.path.join(APP_DIR, "miner.log")   # what the console shows + a health line every 5 minutes
LOG_MAX_BYTES = 1_000_000                       # then it's rotated to miner.log.1
MEM_WARN_MB, MEM_QUIT_MB = 1024, 3072           # normal use is ~50 MB


# --------------------------------------------------------------------------
# Windows helpers
# --------------------------------------------------------------------------
def windowless_python():
    """The Python running this, in its variant without a console window."""
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return pythonw if os.path.exists(pythonw) else sys.executable


def startup_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --autostart'
    return f'"{windowless_python()}" "{os.path.abspath(__file__)}" --autostart'


def get_run_on_startup():
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
            return True
    except OSError:
        return False


def set_run_on_startup(enabled):
    if winreg is None:
        raise OSError("Run-on-startup is only supported on Windows")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE)
            except FileNotFoundError:
                pass


SHORTCUT_NAME = "Twitch Drop Miner.lnk"   # made by "Create Shortcut.ps1" (Desktop + Start menu)


def program_file():
    """The running .exe, or None when running from source (Uninstall never deletes a source folder)."""
    if not getattr(sys, "frozen", False):
        return None
    exe = os.path.abspath(sys.executable)
    name = os.path.basename(exe).lower()
    return exe if name.endswith(".exe") and not name.startswith("python") else None


def schedule_removal(paths, wait_pids):
    """Delete `paths` (files / folders) and the app's shortcuts once `wait_pids` have exited. A running
    program can't delete its own .exe or files it still has open, so a hidden PowerShell does it a moment
    after the app has closed."""
    quoted = ", ".join(updater.ps_quote(p) for p in paths)
    script = "\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"foreach ($id in @({', '.join(str(int(p)) for p in wait_pids)})) {{ Wait-Process -Id $id -Timeout 60 }}",
        f"$paths = @({quoted})",
        "foreach ($dir in 'Desktop', 'Programs') { "
        f"$paths += Join-Path ([Environment]::GetFolderPath($dir)) '{SHORTCUT_NAME}' }}",
        "for ($i = 0; $i -lt 60; $i++) {",
        "    foreach ($p in $paths) { if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force } }",
        "    if (-not ($paths | Where-Object { Test-Path -LiteralPath $_ })) { break }",
        "    Start-Sleep -Milliseconds 500",
        "}",
    ])
    return updater.hidden_powershell(script)


def set_app_id():
    """Give the app its own taskbar identity, so Windows shows our icon (not Python's) and doesn't
    group the window with other Python programs. Must run before the window is created.
    Not needed for the packaged .exe: Windows already gives it its own identity and icon."""
    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


_instance_mutex = None


def already_running():
    """True if another copy of the app is open (two copies would mine the same accounts twice
    and overwrite each other's settings)."""
    global _instance_mutex
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        _instance_mutex = kernel32.CreateMutexW(None, False, "Local\\DokiTwitchMiner.SingleInstance")
        return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return False


def focus_existing_window():
    """Bring the already-open app window to the front, out of the tray if that's where it is."""
    if tray.open_running_copy():
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _lparam):
            title = ctypes.create_unicode_buffer(200)
            user32.GetWindowTextW(hwnd, title, 200)
            if title.value.startswith("Twitch Drop Miner") and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True
        user32.EnumWindows(each, 0)
        for hwnd in found[:1]:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def process_stats():
    """(private memory in MB, GDI objects, USER objects) of this process - zeros if unavailable."""
    if sys.platform != "win32":
        return 0.0, 0, 0
    try:
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage",
                    "PeakPagefileUsage", "PrivateUsage")]

        kernel32, psapi, user32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi"), ctypes.WinDLL("user32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        user32.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = kernel32.GetCurrentProcess()
        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        return counters.PrivateUsage / 2**20, user32.GetGuiResources(handle, 0), user32.GetGuiResources(handle, 1)
    except Exception:
        return 0.0, 0, 0


def set_titlebar_dark(window, dark):
    """Match the Windows 10/11 title bar to the theme (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / old builds)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                                          ctypes.sizeof(value)) == 0:
                break
        if window.winfo_viewable():  # nudge the frame so it repaints now
            w, h = window.winfo_width(), window.winfo_height()
            window.geometry(f"{w + 1}x{h}")
            window.geometry(f"{w}x{h}")
    except Exception:
        pass


# --------------------------------------------------------------------------
# Campaign card (Campaigns page)
# --------------------------------------------------------------------------
class CampaignCard:
    def __init__(self, app, parent, data):
        self.app = app
        self.id = data["id"]
        self.slug = data["slug"]
        self.frame = ttk.Frame(parent, style="Card.TFrame", padding=(14, 10))
        self.win = None  # canvas window item

        head = ttk.Frame(self.frame, style="CardBody.TFrame")
        head.pack(fill="x")
        ttk.Checkbutton(head, text="Mine game", style="Card.TCheckbutton",
                        variable=app.game_var(data["slug"]),
                        command=lambda: app.on_toggle_game(data["slug"], data["game"])).pack(side="left")
        self.badge = tk.Label(head, padx=8, pady=1, bd=0)
        self.badge.pack(side="right")
        ttk.Label(head, text=data["game"], style="CardTitle.TLabel").pack(side="left", padx=(10, 6))
        ttk.Label(head, text=data["name"], style="CardMuted.TLabel").pack(side="left")

        # Second line: drop type, end date and streamers (kept off the title row so nothing gets clipped)
        meta = ttk.Frame(self.frame, style="CardBody.TFrame")
        meta.pack(fill="x", pady=(6, 0))
        self.kind = tk.Label(meta, padx=6, pady=0, bd=0)
        self.kind.pack(side="left", padx=(0, 10))
        self.ends = ttk.Label(meta, style="CardMuted.TLabel")
        self.ends.pack(side="left")
        self.streamers_frame = ttk.Frame(meta, style="CardBody.TFrame")
        self.streamer_key = None
        self.dots = []

        self.body = ttk.Frame(self.frame, style="CardBody.TFrame")
        self.body.pack(fill="x", pady=(8, 0))
        self.body.columnconfigure(1, weight=1)
        self.drop_ids = None
        self.rows = {}
        self.update(data)

    def _build_rows(self, drops):
        for child in self.body.winfo_children():
            child.destroy()
        self.rows = {}
        for i, d in enumerate(drops):
            ttk.Label(self.body, text=d["name"], style="Card.TLabel", width=26).grid(row=i, column=0, sticky="w",
                                                                                     pady=2)
            bar = ttk.Progressbar(self.body, maximum=100, style="Accent.Horizontal.TProgressbar")
            bar.grid(row=i, column=1, sticky="ew", padx=10, pady=2)
            text = ttk.Label(self.body, style="CardMuted.TLabel", width=14, anchor="e")
            text.grid(row=i, column=2, sticky="e", pady=2)
            btn = ttk.Button(self.body, style="Small.TButton", width=9,
                             command=lambda drop_id=d["id"]: self.app.on_drop_button(self.data, drop_id))
            btn.grid(row=i, column=3, sticky="e", padx=(10, 0), pady=1)
            btn.bind("<Button-3>", lambda e, drop_id=d["id"]: self.app.queue_context_for_drop(drop_id, e))
            self.rows[d["id"]] = (bar, text, btn)
        self.drop_ids = [d["id"] for d in drops]

    def _build_streamers(self, streamers):
        for child in self.streamers_frame.winfo_children():
            child.destroy()
        self.dots = []
        if not streamers:
            self.streamers_frame.pack_forget()
            return
        ttk.Label(self.streamers_frame, text="·   Streamers:", style="CardMuted.TLabel").pack(side="left")
        for login, live in streamers[:12]:
            dot = tk.Label(self.streamers_frame, text="●", bd=0, font=self.app.fonts["small"])
            dot.pack(side="left", padx=(8, 2))
            lbl = ttk.Label(self.streamers_frame, text=login, style="Card.TLabel", cursor="hand2")
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda e, l=login: webbrowser.open(f"{CLIENT_URL}/{l}"))
            self.dots.append((dot, live))
        if len(streamers) > 12:
            ttk.Label(self.streamers_frame, text=f"+{len(streamers) - 12} more",
                      style="CardMuted.TLabel").pack(side="left", padx=8)
        self.streamers_frame.pack(side="left", padx=(10, 0))

    def update(self, data):
        self.data = data
        self.state = data["state"]
        self.selected = data["selected"]
        self.kind_text = data["kind"]
        self.queued = any(d["queued"] for d in data["drops"])
        self.search_text = " ".join([data["game"], data["name"]] + [d["name"] for d in data["drops"]]
                                    + [s for s, _ in data["streamers"]]).lower()
        if [d["id"] for d in data["drops"]] != self.drop_ids:
            self._build_rows(data["drops"])
        key = tuple(data["streamers"])
        if key != self.streamer_key:
            self.streamer_key = key
            self._build_streamers(data["streamers"])
        for d in data["drops"]:
            bar, text, btn = self.rows[d["id"]]
            if d["claimed"]:
                bar.configure(value=100, style="Done.Horizontal.TProgressbar")
                text.configure(text="Claimed ♥", style="CardSuccess.TLabel")
            elif d["status"] == "ready":
                bar.configure(value=100, style="Accent.Horizontal.TProgressbar")
                text.configure(text="Ready to claim", style="CardSuccess.TLabel")
            else:
                bar.configure(value=100 * d["cur"] / d["req"] if d["req"] else 0,
                              style="Accent.Horizontal.TProgressbar" if d["status"] == "active"
                              else "Idle.Horizontal.TProgressbar")
                label = {"active": f"{d['cur']}/{d['req']} min", "upcoming": "Not started",
                         "expired": "Expired"}[d["status"]]
                text.configure(text=label, style="CardMuted.TLabel")
            if d["status"] == "ready":
                btn.configure(text="Claim ♥", style="SmallAccent.TButton", state="normal")
            elif d["queued"]:
                btn.configure(text=f"#{d['queued']}  ✕", style="SmallAccent.TButton", state="normal")
            else:
                btn.configure(text="+ Queue", style="Small.TButton",
                              state="disabled" if d["claimed"] or d["status"] == "expired" else "normal")
        self.ends.configure(text=f"Ends {data['ends']}" if data["ends"] else "")
        self.refresh_theme()

    def refresh_theme(self):
        p, fonts = self.app.p, self.app.fonts
        color = p[STATE_COLORS.get(self.state, "muted")]
        filled = self.state in ("Mining", "Ready to claim", "Completed", "Account not linked", "Not progressing")
        self.badge.configure(text=self.state, font=fonts["badge"], bg=color if filled else p["panel"],
                             fg="#ffffff" if filled else color)
        if self.kind_text:
            streamer = self.kind_text == "Streamer drop"
            self.kind.configure(text=self.kind_text.upper(), font=fonts["badge"],
                                bg=p["select"] if streamer else p["trough"],
                                fg=p["heading"] if streamer else p["muted"])
            self.kind.pack(side="left", padx=(0, 10), before=self.ends)
        else:
            self.kind.pack_forget()
        for dot, live in self.dots:
            dot.configure(bg=p["panel"], fg=p["accent"] if live else p["muted"])


# --------------------------------------------------------------------------
# One logged-in account: its API client, campaign store and (optional) miner
# --------------------------------------------------------------------------
class Session:
    def __init__(self, app, account):
        self.login = account.get("login")  # None for an old single-account file until validated
        self.client = TwitchClient(app.settings, app.accounts.device_id, account)
        self.store = CampaignStore(self.client, app.settings, app.emitter(self), app.discovery)
        self.miner = None
        self.state = "checking"      # checking -> ready | expired
        self.scanning = False
        self.status = "Checking login..."
        self.watching = ""           # short "now watching" text for the accounts table
        self.last = {}               # latest payload per event kind, replayed when this account is viewed

    @property
    def name(self):
        return self.login or "(checking...)"


# --------------------------------------------------------------------------
# Games tab > Add game...
# --------------------------------------------------------------------------
class AddGameDialog:
    """Search Twitch for any game - with or without drops right now - and add it to the Games list, so it's
    mined as soon as one of its campaigns starts."""

    SEARCH_DELAY_MS = 400  # wait for a pause in typing before searching

    def __init__(self, app):
        self.app = app
        self.results = []
        self.seq = 0            # numbers searches, so a slow answer to an old search is ignored
        self._pending = None
        p = app.p
        self.top = top = tk.Toplevel(app)
        top.withdraw()
        top.title("Add a game")
        top.transient(app)
        top.resizable(False, False)
        top.configure(bg=p["panel"])
        body = ttk.Frame(top, padding=18)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Add a game", style="PanelTitle.TLabel").pack(anchor="w")
        ttk.Label(body, text="Search Twitch for any game, even one without drops right now. It's mined as soon as "
                             "one of its campaigns starts, so you can't miss it.",
                  style="Muted.TLabel", wraplength=480, justify="left").pack(anchor="w", pady=(4, 10))
        row = ttk.Frame(body)
        row.pack(fill="x")
        self.query_var = tk.StringVar()
        self.entry = ttk.Entry(row, textvariable=self.query_var, font=app.fonts["body"])
        self.entry.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Search", command=self.search_now).pack(side="left", padx=(8, 0))
        self.listbox = tk.Listbox(body, height=10, width=60, activestyle="none", exportselection=False,
                                  relief="flat", bd=0, highlightthickness=1, font=app.fonts["body"],
                                  bg=p["field"], fg=p["fg"], selectbackground=p["accent"], selectforeground="#ffffff",
                                  highlightbackground=p["panel_border"], highlightcolor=p["accent"])
        self.listbox.pack(fill="both", expand=True, pady=(10, 6))
        self.status_var = tk.StringVar(value="Type a game's name, e.g. Call of Duty.")
        ttk.Label(body, textvariable=self.status_var, style="Muted.TLabel", wraplength=480,
                  justify="left").pack(anchor="w")
        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Close", command=self.close).pack(side="right")
        self.add_btn = ttk.Button(btns, text="Add to my games", command=self.add)
        self.add_btn.pack(side="right", padx=(0, 8))

        self.query_var.trace_add("write", lambda *_: self._schedule_search())
        self.entry.bind("<Return>", lambda e: self.search_now())
        self.listbox.bind("<Double-Button-1>", lambda e: self.add())
        self.listbox.bind("<Return>", lambda e: self.add())
        top.bind("<Escape>", lambda e: self.close())
        top.protocol("WM_DELETE_WINDOW", self.close)

        top.update_idletasks()  # centre it over the main window
        x = app.winfo_rootx() + (app.winfo_width() - top.winfo_reqwidth()) // 2
        y = app.winfo_rooty() + (app.winfo_height() - top.winfo_reqheight()) // 3
        top.geometry(f"+{max(0, x)}+{max(0, y)}")
        top.deiconify()
        set_titlebar_dark(top, bool(app.settings.get("dark_mode")))
        top.geometry("")  # that pins the size; let the window grow when the hint below the list wraps
        self.entry.focus_set()

    def alive(self):
        try:
            return bool(self.top.winfo_exists())
        except tk.TclError:
            return False

    def close(self):
        if self._pending:
            self.top.after_cancel(self._pending)
        self.top.destroy()
        self.app.add_dialog = None

    def _schedule_search(self):
        if self._pending:
            self.top.after_cancel(self._pending)
        self._pending = self.top.after(self.SEARCH_DELAY_MS, self.search_now)

    def search_now(self):
        if self._pending:
            self.top.after_cancel(self._pending)
        self._pending = None
        query = self.query_var.get().strip()
        self.seq += 1
        if len(query) < 2:
            self.results = []
            self.listbox.delete(0, "end")
            self.status_var.set("Type a game's name, e.g. Call of Duty.")
            return
        self.status_var.set(f"Searching Twitch for \"{query}\"...")
        seq, app = self.seq, self.app

        def run():
            try:
                found = TwitchClient(app.settings, app.accounts.device_id).search_games(query)
                app.emit("game_search", seq, query, found, None)
            except TwitchError as e:
                app.emit("game_search", seq, query, [], str(e))
        app._bg(run)

    def show_results(self, seq, query, found, error):
        if seq != self.seq:
            return  # the user has typed more since
        if error:
            self.status_var.set(f"Couldn't search Twitch: {error}")
            return
        # Most watched first: for a series that's usually the current game, the one that gets drops (on Twitch,
        # plain "Call of Duty" is the 2003 game).
        self.results = sorted(found, key=lambda g: -g["viewers"])
        self._fill()
        if self.results:
            self.listbox.selection_set(0)
            self.status_var.set("Pick a game and click \"Add to my games\" (or double-click it). Drops run on one "
                                "specific game, so for a series pick the one that gets them, usually the newest.")
        else:
            self.status_var.set(f"No game on Twitch matches \"{query}\".")

    def _fill(self):
        picked = set(self.app.discovery.selected_slugs())
        self.listbox.delete(0, "end")
        for g in self.results:
            notes = [f"{g['viewers']:,} watching"]
            if g["slug"] in picked:
                notes.append("♥ in your games")
            elif self.app.store and self.app.game_status(g["slug"]) != "waiting for drops":
                notes.append("drops live now")
            self.listbox.insert("end", f"  {g['name']}   ·   " + "   ·   ".join(notes))

    def add(self):
        sel = self.listbox.curselection()
        if not sel:
            self.status_var.set("Pick a game from the list first.")
            return
        g = self.results[sel[0]]
        if self.app.add_game(g["slug"], g["name"]):
            self.status_var.set(f"Added {g['name']} ♥  It's mined as soon as it has drops. Add another, "
                                "or close this window.")
        else:
            self.status_var.set(f"{g['name']} is already in your games.")
        self._fill()
        self.listbox.selection_set(sel[0])


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------
class App(tk.Tk):
    # The UI always shows one account (self.view); these point at it.
    client = property(lambda self: self.view.client if self.view else None)
    store = property(lambda self: self.view.store if self.view and self.view.state == "ready" else None)
    miner = property(lambda self: self.view.miner if self.view else None)
    scanning = property(lambda self: bool(self.view and self.view.scanning))
    def __init__(self, autostart=False, args=()):
        args = list(args)
        load_private_fonts()
        set_app_id()
        super().__init__()
        self.title("Twitch Drop Miner")
        self.geometry("1400x860")
        self.minsize(1150, 700)
        self.report_callback_exception = self._on_tk_error

        self.settings = load_settings()
        save_json(SETTINGS_FILE, self.settings)  # writes defaults so users can edit
        self.accounts = AccountStore()
        self.events = queue.Queue()
        self.discovery = Discovery(self.settings, self.emit)  # one campaign scan shared by all accounts
        self.sessions = []           # one Session per logged-in account
        self.view = None             # the session whose progress / campaigns the UI shows
        self.mining = False          # Start mining pressed (applies to every account ticked "Mine")
        self.login_cancel = threading.Event()
        self.closing = threading.Event()   # set on exit; background retry loops watch it
        self.resume_mining = "--resume-mining" in args  # reopened by an update while it was mining
        self._beats = 0
        self._mem_warned = False
        self.cards = {}
        self.card_order = []
        self.slug_states = {}        # game slug -> states of its campaigns (viewed account), for the Games list
        self.add_dialog = None       # the open "Add a game" window, if any
        self.tray = None             # tray icon, made the first time the window is hidden
        self._tray_retry = None      # timer, while Windows isn't taking the tray icon
        self._notices = []           # messages that came while hidden, shown when the window opens
        self.game_vars = {}
        self.queue_rows = []
        self.tk_widgets = []         # plain tk widgets that need manual recoloring
        self.dot_canvases = []
        self.menu_buttons = []
        self.pages = {}
        self.page = None
        self._laying_out = False

        self.fonts = make_fonts(self)
        self.p = PALETTES["monika" if self.settings.get("dark_mode") else "doki"]
        self.images = {}
        for name in ("monika", "monika_glow", "icon_256", "icon_32"):
            try:
                self.images[name] = tk.PhotoImage(master=self, file=os.path.join(ASSETS, f"{name}.png"))
            except tk.TclError:
                self.images[name] = None
        self.mascot_img = None
        icons = [img for img in (self.images["icon_256"], self.images["icon_32"]) if img is not None]
        if icons:
            # Big one for the taskbar / Alt-Tab, small one for the title bar (and dialogs).
            # Not iconbitmap(icon.ico): Tk can't read the PNG-compressed .ico and shows a blank icon.
            # icon.ico is only for the Windows shortcuts.
            self.iconphoto(True, *icons)

        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self._build_ui()
        self.apply_theme()

        self.protocol("WM_DELETE_WINDOW", self.on_window_close)
        self.bind("<Unmap>", self._on_unmap, add="+")
        self.bind_all("<MouseWheel>", self._on_wheel, add="+")
        self.after(100, self._process_events)
        self.after(60_000, self._idle_rescan)
        self.after(60_000, self._heartbeat)
        self._file_log(f"Started v{APP_VERSION} ({'exe' if getattr(sys, 'frozen', False) else 'source'}), "
                       f"Python {sys.version.split()[0]}, {len(self.accounts.accounts)} account(s)")
        if autostart and self.settings.get("start_minimized"):
            if self._tray_setting("minimize_to_tray"):
                self.hide_to_tray()
            else:
                self.iconify()
        self.after(150, self._restore_account)
        self._after_update(args)
        if missing_fonts():
            self._bg(self._fetch_fonts)

    def _fetch_fonts(self):
        """First launch: download Riffic + Aller (not redistributable, so not bundled)."""
        self.log("Downloading the Doki Doki fonts (first launch only)...")
        try:
            ok = download_fonts()
        except Exception as e:
            self.log(f"Couldn't download the fonts ({e}) - using Windows fonts; will retry next launch")
            return
        self.emit("fonts_ready", ok)

    def _ui_fonts_ready(self, ok):
        if ok and refresh_fonts(self, self.fonts):
            self.apply_theme()  # re-measure / redraw everything drawn on canvases
            self.log("Fonts installed for this app ♥")

    # ======================================================================
    # Layout
    # ======================================================================
    def _build_ui(self):
        self.sidebar = Sidebar(self, self, self.on_menu)
        self.sidebar.pack(side="left", fill="y")
        self.content = tk.Frame(self, bd=0, highlightthickness=0)
        self.content.pack(side="left", fill="both", expand=True)
        self.tk_widgets.append((self.content, "bg"))
        self.pages["mining"] = self._build_mining_page()
        self.pages["campaigns"] = self._build_campaigns_page()
        self.pages["settings"] = self._build_settings_page()
        self.show_page("mining")

    def panel(self, parent, title=None):
        """White (or dark) box with a pink border, like DDLC's text boxes."""
        outer = ttk.Frame(parent, style="Panel.TFrame", padding=(14, 8 if title else 12, 14, 12))
        if title:
            ttk.Label(outer, text=title, style="PanelTitle.TLabel").pack(anchor="w", pady=(0, 6))
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        return outer, body

    def _build_mining_page(self):
        pg = DotCanvas(self.content, self, mascot=True)
        pg.columnconfigure(0, weight=2)
        pg.columnconfigure(1, weight=3)
        pg.columnconfigure(2, minsize=MASCOT_W)
        pg.rowconfigure(3, weight=1, minsize=MASCOT_H + 10)

        outer, acc = self.panel(pg, "Accounts")
        outer.grid(row=0, column=0, sticky="nsew", padx=(PAD, 8), pady=(PAD, 8))
        self.acct_tree = ttk.Treeview(acc, columns=("mine", "claim", "account", "status"), show="headings",
                                      height=3, selectmode="browse")
        for col, text, width, anchor, stretch in (("mine", "Mine", 50, "center", False),
                                                  ("claim", "Claim", 52, "center", False),
                                                  ("account", "Account", 130, "w", False),
                                                  ("status", "Status", 230, "w", True)):
            self.acct_tree.heading(col, text=text)
            self.acct_tree.column(col, width=width, anchor=anchor, stretch=stretch)
        self.acct_tree.pack(fill="x")
        self.acct_tree.bind("<ButtonPress-1>", self._on_acct_click)
        row = ttk.Frame(acc)
        row.pack(fill="x", pady=(6, 0))
        self.add_btn = MenuButton(row, self, "Add account", self.on_add_account)
        self.add_btn.pack(side="left")
        MenuButton(row, self, "Remove", self.on_remove_account).pack(side="left", padx=(8, 0))
        self.account_status_var = tk.StringVar(value="Not logged in")
        ttk.Label(row, textvariable=self.account_status_var, style="Muted.TLabel").pack(side="left", padx=(12, 0))

        outer, ctl = self.panel(pg, "Mining")
        outer.grid(row=0, column=1, columnspan=2, sticky="nsew", padx=(8, PAD), pady=(PAD, 8))
        row = ttk.Frame(ctl)
        row.pack(fill="x")
        self.start_btn = MenuButton(row, self, "Start mining", self.on_start_stop, size="button_big")
        self.start_btn.pack(side="left")
        self.refresh_btn = MenuButton(row, self, "Refresh campaigns", self.on_refresh)
        self.refresh_btn.pack(side="left", padx=14)
        self.mining_summary_var = tk.StringVar(value="Not mining")
        ttk.Label(ctl, textvariable=self.mining_summary_var, style="Link.TLabel").pack(anchor="w", pady=(6, 0))
        self.mining_status_var = tk.StringVar(value="Idle")
        ttk.Label(ctl, textvariable=self.mining_status_var, style="Muted.TLabel").pack(anchor="w", pady=(2, 0))
        ttk.Label(ctl, text="Start mining runs every account ticked \"Mine\". Untick \"Claim\" to collect an "
                            "account's drops yourself. Click an account to see its progress and campaigns below.",
                  style="Muted.TLabel", wraplength=560, justify="left").pack(anchor="w", pady=(2, 0))

        self.blocked_banner = tk.Label(pg, anchor="w", justify="left", padx=12, pady=8, wraplength=1000,
                                       cursor="hand2")
        self.blocked_banner.grid(row=1, column=0, columnspan=3, sticky="ew", padx=PAD, pady=(0, 8))
        self.blocked_banner.grid_remove()
        self.blocked_banner.bind("<Button-1>", self._copy_banner)
        self.blocked_details = ""
        self.tk_widgets.append((self.blocked_banner, "banner"))

        outer, prog = self.panel(pg, "Progress")
        outer.grid(row=2, column=0, columnspan=3, sticky="nsew", padx=PAD, pady=(0, 8))
        prog.columnconfigure(1, weight=1)
        ttk.Label(prog, text="Channel", style="Muted.TLabel", width=10).grid(row=0, column=0, sticky="w")
        self.channel_var = tk.StringVar(value="Not watching")
        link = ttk.Label(prog, textvariable=self.channel_var, style="Link.TLabel", cursor="hand2")
        link.grid(row=0, column=1, columnspan=2, sticky="w")
        link.bind("<Button-1>", self._open_channel)
        self.watch_login = None
        self.camp_title_var, self.camp_text_var = tk.StringVar(value="-"), tk.StringVar()
        self.drop_title_var, self.drop_text_var = tk.StringVar(value="-"), tk.StringVar()
        bars = []
        for r, label, title_var, text_var in ((1, "Campaign", self.camp_title_var, self.camp_text_var),
                                              (3, "Drop", self.drop_title_var, self.drop_text_var)):
            ttk.Label(prog, text=label, style="Muted.TLabel").grid(row=r, column=0, sticky="w", pady=(10, 0))
            ttk.Label(prog, textvariable=title_var, style="Title.TLabel").grid(row=r, column=1, sticky="w",
                                                                               pady=(10, 0))
            ttk.Label(prog, textvariable=text_var, style="Muted.TLabel").grid(row=r, column=2, sticky="e",
                                                                              pady=(10, 0))
            bar = ttk.Progressbar(prog, maximum=100, style="Big.Accent.Horizontal.TProgressbar")
            bar.grid(row=r + 1, column=0, columnspan=3, sticky="ew", pady=(4, 0))
            bars.append(bar)
        self.camp_bar, self.drop_bar = bars

        outer, chan = self.panel(pg, "Channels")
        outer.grid(row=3, column=0, sticky="nsew", padx=(PAD, 8), pady=(0, PAD))
        self.chan_tree = ttk.Treeview(chan, columns=("channel", "viewers", "status"), show="headings", height=6)
        for col, text, width, anchor in (("channel", "Channel", 150, "w"), ("viewers", "Viewers", 70, "e"),
                                         ("status", "Status", 80, "w")):
            self.chan_tree.heading(col, text=text)
            self.chan_tree.column(col, width=width, anchor=anchor)
        self.chan_tree.pack(fill="both", expand=True)
        self.chan_tree.bind("<Double-1>", self._open_tree_channel)

        outer, con = self.panel(pg, "Console")
        outer.grid(row=3, column=1, sticky="nsew", padx=(8, 8), pady=(0, PAD))
        self.log_box = tk.Text(con, height=8, width=40, state="disabled", wrap="word", relief="flat", bd=0,
                               font=self.fonts["mono"], padx=6, pady=4)
        lsb = ttk.Scrollbar(con, orient="vertical", command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=lsb.set)
        self.log_box.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")
        self.tk_widgets.append((self.log_box, "text"))
        return pg

    def _build_campaigns_page(self):
        pg = DotCanvas(self.content, self, mascot=True)
        pg.columnconfigure(0, weight=1)
        pg.columnconfigure(2, minsize=MASCOT_W + 90)
        pg.rowconfigure(1, weight=1)
        pg.rowconfigure(2, minsize=MASCOT_H + 6)

        outer, bar = self.panel(pg)
        outer.grid(row=0, column=0, columnspan=3, sticky="ew", padx=PAD, pady=(PAD, 10))
        ttk.Label(bar, text="Search", style="PanelTitle.TLabel").pack(side="left")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.apply_filter(reset_scroll=True))
        search = ttk.Entry(bar, textvariable=self.search_var, width=34, font=self.fonts["body"])
        search.pack(side="left", padx=(8, 10))
        search.bind("<Escape>", lambda e: self.search_var.set(""))
        self.filter_var = tk.StringVar(value=FILTERS[0])
        cb = ttk.Combobox(bar, textvariable=self.filter_var, values=FILTERS, state="readonly", width=18,
                          font=self.fonts["body"])
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.apply_filter(reset_scroll=True))
        self.comboboxes = [cb]
        self.refresh_btn2 = MenuButton(bar, self, "Refresh campaigns", self.on_refresh)
        self.refresh_btn2.pack(side="left", padx=12)
        self.scan_info_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.scan_info_var, style="Muted.TLabel").pack(side="right")

        self.cards_canvas = DotCanvas(pg, self, scroll=True)
        self.cards_canvas.grid(row=1, column=0, rowspan=2, sticky="nsew", padx=(PAD, 0), pady=(0, PAD))
        sb = ttk.Scrollbar(pg, orient="vertical", command=self.cards_canvas.yview)
        sb.grid(row=1, column=1, rowspan=2, sticky="ns", padx=(4, 0), pady=(0, PAD))
        self.cards_canvas.configure(yscrollcommand=sb.set)
        self.cards_canvas.bind("<Configure>", lambda e: self.apply_filter(), add="+")

        side = ttk.Notebook(pg, style="Side.TNotebook")
        side.grid(row=1, column=2, sticky="nsew", padx=(12, PAD), pady=(0, 8))
        qtab = ttk.Frame(side, style="Panel.TFrame", padding=12)
        side.add(qtab, text="Drop queue")
        ttk.Label(qtab, text="Click \"+ Queue\" on any drop. The top live drop is\n"
                             "mined; when a higher one's streamer comes\nonline, the miner switches back to it.",
                  style="Muted.TLabel", justify="left").pack(anchor="w")
        self.queue_list = tk.Listbox(qtab, height=8, width=44, activestyle="none", exportselection=False,
                                     selectmode="extended", relief="flat", bd=0, highlightthickness=1,
                                     font=self.fonts["small"])
        self.queue_list.pack(fill="both", expand=True, pady=(8, 2))
        self.tk_widgets.append((self.queue_list, "listbox"))
        ql = self.queue_list
        ql.bind("<ButtonPress-1>", self._queue_press)
        ql.bind("<B1-Motion>", self._queue_drag)
        ql.bind("<ButtonRelease-1>", self._queue_release)
        ql.bind("<Button-3>", self._queue_context)
        ql.bind("<Alt-Up>", lambda e: self._queue_move_selected(-1) or "break")
        ql.bind("<Alt-Down>", lambda e: self._queue_move_selected(1) or "break")
        ql.bind("<Alt-Home>", lambda e: self._queue_move_selected("top") or "break")
        ql.bind("<Alt-End>", lambda e: self._queue_move_selected("bottom") or "break")
        ql.bind("<Delete>", lambda e: self.on_queue_remove())
        self._queue_ids = []
        self._drag = None
        ttk.Label(qtab, text="Drag to reorder  ·  right-click for more  ·  Ctrl+click two, then Swap",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 6))
        btns = ttk.Frame(qtab)
        btns.pack(fill="x")
        ttk.Button(btns, text="Top", width=6, command=lambda: self._queue_move_selected("top")).pack(side="left")
        ttk.Button(btns, text="▲", width=3, command=lambda: self._queue_move_selected(-1)).pack(side="left",
                                                                                                padx=(4, 0))
        ttk.Button(btns, text="▼", width=3, command=lambda: self._queue_move_selected(1)).pack(side="left",
                                                                                               padx=(4, 0))
        ttk.Button(btns, text="Bottom", width=7, command=lambda: self._queue_move_selected("bottom")).pack(
            side="left", padx=(4, 0))
        ttk.Button(btns, text="Swap", width=6, command=self.on_queue_swap).pack(side="left", padx=(4, 0))
        btns = ttk.Frame(qtab)
        btns.pack(fill="x", pady=(4, 0))
        ttk.Button(btns, text="Remove", command=self.on_queue_remove).pack(side="left")
        ttk.Button(btns, text="Clear finished", command=self.on_queue_clear_done).pack(side="left", padx=4)
        self.queue_menu = tk.Menu(self, tearoff=False)
        self.tk_widgets.append((self.queue_menu, "menu"))

        gtab = ttk.Frame(side, style="Panel.TFrame", padding=12)
        side.add(gtab, text="Games")
        ttk.Label(gtab, text="Mined after the drop queue, top first. Add any\ngame (even one without drops yet), or "
                             "tick \"Mine game\".", style="Muted.TLabel", justify="left").pack(anchor="w")
        self.prio_list = tk.Listbox(gtab, height=6, width=44, activestyle="none", exportselection=False,
                                    relief="flat", bd=0, highlightthickness=1, font=self.fonts["body"])
        self.prio_list.pack(fill="both", expand=True, pady=8)
        self.tk_widgets.append((self.prio_list, "listbox"))
        btns = ttk.Frame(gtab)
        btns.pack(fill="x")
        ttk.Button(btns, text="Add game...", command=self.on_add_game_dialog).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="▲", width=3, command=lambda: self.on_move_game(-1)).pack(side="left")
        ttk.Button(btns, text="▼", width=3, command=lambda: self.on_move_game(1)).pack(side="left", padx=4)
        ttk.Button(btns, text="Remove", command=self.on_remove_prio).pack(side="left")
        self.prefer_var = tk.BooleanVar(value=bool(self.settings.get("prefer_streamer_drops", True)))
        ttk.Checkbutton(gtab, text="Streamer drops before general drops\n(general drops progress on streamer "
                                   "channels too)", variable=self.prefer_var,
                        command=self.on_setting_changed).pack(anchor="w", pady=(10, 0))
        self.unselected_var = tk.BooleanVar(value=bool(self.settings.get("mine_unselected")))
        ttk.Checkbutton(gtab, text="Also mine games I haven't picked\n(only when these and the queue have nothing left)",
                        variable=self.unselected_var, command=self.on_toggle_unselected).pack(anchor="w", pady=(6, 0))
        self._refresh_prio_list()
        return pg

    def _build_settings_page(self):
        pg = DotCanvas(self.content, self, mascot=True)
        pg.columnconfigure(0, weight=1)
        pg.columnconfigure(1, minsize=MASCOT_W + 20)
        pg.rowconfigure(4, weight=1)

        outer, look = self.panel(pg, "Appearance")
        outer.grid(row=0, column=0, sticky="ew", padx=(PAD, 0), pady=(PAD, 10))
        self.theme_var = tk.StringVar(value="monika" if self.settings.get("dark_mode") else "doki")
        ttk.Radiobutton(look, text="Doki Doki  -  pink polka dots, like the main menu", value="doki",
                        variable=self.theme_var, command=self.on_theme_changed).pack(anchor="w", pady=2)
        ttk.Radiobutton(look, text="Just Monika  -  dark, Monika's starry space room", value="monika",
                        variable=self.theme_var, command=self.on_theme_changed).pack(anchor="w", pady=2)

        outer, start = self.panel(pg, "Startup and tray")
        outer.grid(row=1, column=0, sticky="ew", padx=(PAD, 0), pady=(0, 10))
        self.startup_var = tk.BooleanVar(value=get_run_on_startup())
        ttk.Checkbutton(start, text="Open Twitch Drop Miner when Windows starts",
                        variable=self.startup_var, command=self.on_toggle_startup).pack(anchor="w", pady=2)
        self.minimized_var = tk.BooleanVar(value=bool(self.settings.get("start_minimized")))
        ttk.Checkbutton(start, text="Start minimized when opened at Windows startup",
                        variable=self.minimized_var, command=self.on_setting_changed).pack(anchor="w", padx=22, pady=2)
        self.automine_var = tk.BooleanVar(value=bool(self.settings.get("auto_mine_on_launch")))
        ttk.Checkbutton(start, text="Start mining automatically when the app opens",
                        variable=self.automine_var, command=self.on_setting_changed).pack(anchor="w", pady=2)
        self.min_tray_var = tk.BooleanVar(value=bool(self.settings.get("minimize_to_tray")))
        ttk.Checkbutton(start, text="Minimizing hides it in the tray (by the clock), where it keeps mining",
                        variable=self.min_tray_var, command=self.on_setting_changed).pack(anchor="w", pady=2)
        self.close_tray_var = tk.BooleanVar(value=bool(self.settings.get("close_to_tray")))
        ttk.Checkbutton(start, text="Closing the window (X) hides it in the tray too, instead of quitting",
                        variable=self.close_tray_var, command=self.on_setting_changed).pack(anchor="w", pady=2)

        outer, mine = self.panel(pg, "Mining")
        outer.grid(row=2, column=0, sticky="ew", padx=(PAD, 0), pady=(0, 10))
        ttk.Checkbutton(mine, text="Within a game, mine streamer-specific drops before general drops "
                                   "(general drops progress on streamer channels too)",
                        variable=self.prefer_var, command=self.on_setting_changed).pack(anchor="w", pady=2)
        ttk.Checkbutton(mine, text="Also mine games I haven't picked (only when the drop queue and picked games "
                                   "have nothing left). Off = the miner waits instead.",
                        variable=self.unselected_var, command=self.on_toggle_unselected).pack(anchor="w", pady=2)
        row = ttk.Frame(mine)
        row.pack(anchor="w", pady=6)
        ttk.Label(row, text="Rescan Twitch for new campaigns every").pack(side="left")
        self.refresh_var = tk.IntVar(value=int(self.settings.get("refresh_minutes", 10)))
        sp = ttk.Spinbox(row, from_=2, to=120, width=5, textvariable=self.refresh_var,
                         command=self.on_setting_changed, font=self.fonts["body"])
        sp.pack(side="left", padx=6)
        sp.bind("<FocusOut>", lambda e: self.on_setting_changed())
        ttk.Label(row, text="minutes").pack(side="left")
        row = ttk.Frame(mine)
        row.pack(anchor="w", pady=2)
        ttk.Label(row, text="Check the top").pack(side="left")
        self.cats_var = tk.IntVar(value=int(self.settings.get("scan_categories", 300)))
        sp = ttk.Spinbox(row, from_=50, to=1000, increment=50, width=6, textvariable=self.cats_var,
                         command=self.on_setting_changed, font=self.fonts["body"])
        sp.pack(side="left", padx=6)
        sp.bind("<FocusOut>", lambda e: self.on_setting_changed())
        ttk.Label(row, text="Twitch categories for campaigns (more finds smaller games, scans take longer)",
                  style="Muted.TLabel").pack(side="left")

        outer, help_ = self.panel(pg, "If drops aren't progressing")
        outer.grid(row=3, column=0, sticky="ew", padx=(PAD, 0), pady=(0, 10))
        for tip in (
            "♥  Link the game's account on Twitch, otherwise Twitch counts nothing. Campaigns that get no "
            "progress for 8 minutes are marked \"Not progressing\" and skipped.",
            "♥  Watch time only counts when the stream's video is requested from Twitch's video servers "
            "(*.ttvnw.net) - a VPN or ad-block DNS must not block them.",
        ):
            ttk.Label(help_, text=tip, wraplength=760, justify="left").pack(anchor="w", pady=2)
        link = ttk.Label(help_, text="Open twitch.tv/drops/campaigns to link accounts", style="Link.TLabel",
                         cursor="hand2")
        link.pack(anchor="w", pady=(6, 0))
        link.bind("<Button-1>", lambda e: webbrowser.open(DROPS_PAGE_URL))
        ttk.Label(help_, text=f"Settings file: {SETTINGS_FILE}", style="Muted.TLabel").pack(anchor="w", pady=(6, 0))

        # The right-hand column, above Monika (the left column is full at the minimum window size). One panel
        # spanning all rows, so it never stretches the left column's rows, however long the update status gets.
        outer, side = self.panel(pg, "Updates")
        outer.grid(row=0, column=1, rowspan=4, sticky="new", padx=(10, PAD), pady=(PAD, 10))
        self.update_var = tk.StringVar(value=f"You have Doki Twitch Miner v{APP_VERSION}.")
        ttk.Label(side, textvariable=self.update_var, style="Muted.TLabel", wraplength=MASCOT_W - 40,
                  justify="left").pack(anchor="w")
        self.update_btn = ttk.Button(side, text="Check for updates", command=self.on_check_updates)
        self.update_btn.pack(anchor="w", pady=(8, 0))

        ttk.Label(side, text="Uninstall", style="PanelTitle.TLabel").pack(anchor="w", pady=(16, 6))
        ttk.Label(side, text="Signs the miner out of your Twitch accounts, takes it off Windows startup and deletes "
                             "its settings, saved logins, shortcuts and the program itself.",
                  style="Muted.TLabel", wraplength=MASCOT_W - 40, justify="left").pack(anchor="w")
        self.uninstall_btn = ttk.Button(side, text="Uninstall...", command=self.on_uninstall)
        self.uninstall_btn.pack(anchor="w", pady=(8, 0))
        return pg

    # -- Pages ------------------------------------------------------------------
    def show_page(self, key):
        if self.page == key:
            return
        if self.page:
            self.pages[self.page].pack_forget()
        self.page = key
        page = self.pages[key]
        page.pack(fill="both", expand=True)
        self.sidebar.select(key)
        self.update_idletasks()  # lay the page out so its canvases know where they are
        self._redraw_backgrounds(page)
        if key == "campaigns":
            self.apply_filter()

    def _redraw_backgrounds(self, page=None):
        for canvas in self.dot_canvases:
            widget = canvas
            while page is not None and widget is not None and widget is not page:
                widget = widget.master
            if page is None or widget is page:
                canvas.redraw()

    def on_menu(self, key):
        if key == "quit":
            if messagebox.askyesno("Quit", "Are you sure you want to quit?"):
                self.on_close()
            return
        self.show_page(key)

    # ======================================================================
    # Theme
    # ======================================================================
    def apply_theme(self):
        dark = bool(self.settings.get("dark_mode"))
        p = self.p = PALETTES["monika" if dark else "doki"]
        F = self.fonts
        self.mascot_img = self.images["monika_glow" if dark else "monika"] or self.images["monika"]
        self.title("Twitch Drop Miner" + ("  ♥  Just Monika" if dark else ""))
        s = self.style
        s.configure(".", background=p["panel"], foreground=p["fg"], fieldbackground=p["field"],
                    bordercolor=p["panel_border"], lightcolor=p["panel"], darkcolor=p["panel"],
                    troughcolor=p["trough"], selectbackground=p["accent"], selectforeground="#ffffff",
                    insertcolor=p["fg"], font=F["body"])
        s.configure("TFrame", background=p["panel"])
        s.configure("Panel.TFrame", background=p["panel"], bordercolor=p["panel_border"],
                    lightcolor=p["panel_border"], darkcolor=p["panel_border"], relief="solid", borderwidth=2)
        s.configure("Card.TFrame", background=p["panel"], bordercolor=p["panel_border"],
                    lightcolor=p["panel_border"], darkcolor=p["panel_border"], relief="solid", borderwidth=2)
        s.configure("CardBody.TFrame", background=p["panel"], borderwidth=0)
        s.configure("TLabel", background=p["panel"], foreground=p["fg"], font=F["body"])
        s.configure("Muted.TLabel", foreground=p["muted"])
        s.configure("Title.TLabel", font=F["title"], foreground=p["fg"])
        s.configure("PanelTitle.TLabel", font=F["panel"], foreground=p["heading"])
        s.configure("Link.TLabel", foreground=p["accent"], font=F["body_b"])
        s.configure("Card.TLabel", background=p["panel"], foreground=p["fg"])
        s.configure("CardTitle.TLabel", background=p["panel"], foreground=p["fg"], font=F["card_title"])
        s.configure("CardMuted.TLabel", background=p["panel"], foreground=p["muted"])
        s.configure("CardSuccess.TLabel", background=p["panel"], foreground=p["success"], font=F["body_b"])

        s.configure("TButton", background=p["button"], foreground=p["heading"], bordercolor=p["panel_border"],
                    lightcolor=p["button"], darkcolor=p["button"], focuscolor=p["button"], padding=(10, 3),
                    font=F["tab"])
        s.map("TButton",
              background=[("disabled", p["panel"]), ("pressed", p["button_active"]), ("active", p["button_hover"])],
              lightcolor=[("pressed", p["button_active"]), ("active", p["button_hover"])],
              darkcolor=[("pressed", p["button_active"]), ("active", p["button_hover"])],
              foreground=[("disabled", p["muted"])])
        s.configure("Small.TButton", padding=(4, 1), font=F["small_b"])
        s.configure("SmallAccent.TButton", padding=(4, 1), font=F["small_b"], background=p["accent"],
                    foreground="#ffffff", bordercolor=p["accent_dark"], lightcolor=p["accent"],
                    darkcolor=p["accent"])
        s.map("SmallAccent.TButton", background=[("active", p["accent_hover"])],
              lightcolor=[("active", p["accent_hover"])], darkcolor=[("active", p["accent_hover"])])

        for style in ("TCheckbutton", "Card.TCheckbutton", "TRadiobutton"):
            s.configure(style, background=p["panel"], foreground=p["fg"], indicatorbackground=p["field"],
                        indicatorforeground="#ffffff", upperbordercolor=p["panel_border"],
                        lowerbordercolor=p["panel_border"], focuscolor=p["panel"], font=F["body"])
            s.map(style, background=[("active", p["panel"])],
                  indicatorbackground=[("selected", p["accent"]), ("active", p["button_hover"])],
                  upperbordercolor=[("selected", p["accent_dark"])], lowerbordercolor=[("selected", p["accent_dark"])])

        s.configure("TEntry", fieldbackground=p["field"], foreground=p["fg"], bordercolor=p["panel_border"],
                    lightcolor=p["field"], darkcolor=p["field"], insertcolor=p["fg"], padding=4)
        s.map("TEntry", bordercolor=[("focus", p["accent"])], lightcolor=[("focus", p["accent"])])
        s.configure("TCombobox", fieldbackground=p["field"], background=p["button"], foreground=p["fg"],
                    arrowcolor=p["heading"], bordercolor=p["panel_border"], lightcolor=p["field"],
                    darkcolor=p["field"], padding=4)
        s.map("TCombobox", fieldbackground=[("readonly", p["field"])], foreground=[("readonly", p["fg"])],
              selectbackground=[("readonly", p["field"])], selectforeground=[("readonly", p["fg"])],
              background=[("active", p["button_hover"])], bordercolor=[("focus", p["accent"])])
        s.configure("TSpinbox", fieldbackground=p["field"], background=p["button"], foreground=p["fg"],
                    arrowcolor=p["heading"], bordercolor=p["panel_border"], lightcolor=p["field"],
                    darkcolor=p["field"])
        self.option_add("*TCombobox*Listbox.background", p["field"])
        self.option_add("*TCombobox*Listbox.foreground", p["fg"])
        self.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.font", F["body"])
        for cb in self.comboboxes:  # popdowns that already exist
            try:
                popdown = self.tk.call("ttk::combobox::PopdownWindow", cb)
                self.tk.call(f"{popdown}.f.l", "configure", "-background", p["field"], "-foreground", p["fg"],
                             "-selectbackground", p["accent"], "-selectforeground", "#ffffff")
            except tk.TclError:
                pass

        s.configure("Treeview", background=p["panel"], fieldbackground=p["panel"], foreground=p["fg"],
                    bordercolor=p["panel_border"], lightcolor=p["panel"], darkcolor=p["panel"], rowheight=24,
                    font=F["body"])
        s.map("Treeview", background=[("selected", p["select"])], foreground=[("selected", p["fg"])])
        s.configure("Treeview.Heading", background=p["button"], foreground=p["heading"],
                    bordercolor=p["panel_border"], lightcolor=p["button"], darkcolor=p["button"], relief="flat",
                    font=F["tab"])
        s.map("Treeview.Heading", background=[("active", p["button_hover"])])
        self.chan_tree.tag_configure("watching", foreground=p["accent"])
        self.acct_tree.tag_configure("mining", foreground=p["accent"])
        self.acct_tree.tag_configure("off", foreground=p["muted"])

        s.configure("Side.TNotebook", background=p["bg"], bordercolor=p["panel_border"], lightcolor=p["bg"],
                    darkcolor=p["bg"], tabmargins=(0, 0, 0, 0))
        s.configure("Side.TNotebook.Tab", background=p["button"], foreground=p["muted"], padding=(14, 5),
                    bordercolor=p["panel_border"], lightcolor=p["button"], darkcolor=p["button"], font=F["tab"])
        s.map("Side.TNotebook.Tab", background=[("selected", p["panel"])],
              foreground=[("selected", p["heading"])], lightcolor=[("selected", p["panel"])])

        for name, color in (("Accent", p["accent"]), ("Done", p["success"]), ("Idle", p["muted"])):
            s.configure(f"{name}.Horizontal.TProgressbar", background=color, troughcolor=p["trough"],
                        bordercolor=p["panel_border"], lightcolor=color, darkcolor=color, thickness=10)
        s.configure("Big.Accent.Horizontal.TProgressbar", thickness=18)
        s.configure("Vertical.TScrollbar", background=p["button"], troughcolor=p["panel"],
                    bordercolor=p["panel_border"], arrowcolor=p["heading"], lightcolor=p["button"],
                    darkcolor=p["button"], gripcount=0)
        s.map("Vertical.TScrollbar", background=[("active", p["button_hover"])])

        self.configure(bg=p["bg"])
        for widget, role in self.tk_widgets:
            if role == "text":
                widget.configure(bg=p["field"], fg=p["fg"], insertbackground=p["fg"],
                                 selectbackground=p["select"], selectforeground=p["fg"])
                widget.tag_configure("good", foreground=p["success"])
                widget.tag_configure("warn", foreground=p["warn"])
                widget.tag_configure("time", foreground=p["muted"])
                widget.tag_configure("who", foreground=p["heading"])
            elif role == "listbox":
                widget.configure(bg=p["field"], fg=p["fg"], selectbackground=p["accent"],
                                 selectforeground="#ffffff", highlightbackground=p["panel_border"],
                                 highlightcolor=p["accent"])
            elif role == "banner":
                widget.configure(bg=p["danger"], fg="#ffffff", font=self.fonts["body_b"])
            elif role == "bg":
                widget.configure(bg=p["bg"])
            elif role == "menu":
                widget.configure(bg=p["field"], fg=p["fg"], activebackground=p["accent"],
                                 activeforeground="#ffffff", disabledforeground=p["heading"],
                                 font=self.fonts["small"], bd=0)
        for button in self.menu_buttons:
            button.redraw()
        for card in self.cards.values():
            card.refresh_theme()
        self._refresh_queue_list()
        self.sidebar.redraw()
        self._redraw_backgrounds()
        set_titlebar_dark(self, dark)

    # ======================================================================
    # Event plumbing (worker threads -> UI thread)
    # ======================================================================
    def _bg(self, fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    def emit(self, kind, *payload):
        """Global events (not tied to an account)."""
        self.events.put((None, kind, payload))

    def emitter(self, session):
        """Events from one account's store / miner, tagged with its session."""
        return lambda kind, *payload: self.events.put((session, kind, payload))

    def log(self, msg):
        self.emit("log", msg)

    VIEW_EVENTS = ("campaigns", "progress", "channels", "blocked")  # shown for the viewed account only

    def _process_events(self):
        try:
            while True:
                session, kind, payload = self.events.get_nowait()
                if session is None:
                    getattr(self, f"_ui_{kind}")(*payload)
                    continue
                if session not in self.sessions:
                    continue  # from an account that was removed
                if kind in self.VIEW_EVENTS:
                    session.last[kind] = payload  # replayed when this account gets viewed
                handler = getattr(self, f"_sess_{kind}", None)
                if handler:
                    handler(session, *payload)
                if kind in self.VIEW_EVENTS and session is self.view:
                    getattr(self, f"_ui_{kind}")(*payload)
        except queue.Empty:
            pass
        self.after(100, self._process_events)

    def _file_log(self, text):
        """Append to miner.log - a record to look at after a problem (kept to ~1 MB plus one older file)."""
        try:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}\n")
        except OSError:
            pass

    def _heartbeat(self):
        """Every minute: watch our own memory. Every 5 minutes: write a health line to miner.log."""
        mem, gdi, user = process_stats()
        self._beats += 1
        if self._beats % 5 == 1 or mem > MEM_WARN_MB:
            try:
                cache_kb = os.path.getsize(CACHE_FILE) / 1024
            except OSError:
                cache_kb = 0
            mining = ",".join(s.name for s in self.sessions if s.miner) or "no"
            self._file_log(f"STATS memory={mem:.0f}MB gdi={gdi} user={user} threads={threading.active_count()} "
                           f"cache={cache_kb:.0f}KB campaigns={len(self.cards)} queued_events={self.events.qsize()} "
                           f"mining={mining}")
        if mem > MEM_QUIT_MB:
            self._file_log(f"Memory use reached {mem:.0f} MB (normal is about 50 MB) - closing the app so it "
                           "can't slow the PC down. Please report this with miner.log.")
            self.on_close()
            return
        if mem > MEM_WARN_MB and not self._mem_warned:
            self._mem_warned = True
            self._ui_log(f"WARNING: this app is using {mem:.0f} MB of memory (normal is about 50 MB). "
                         f"It will close itself at {MEM_QUIT_MB} MB. Details are in {LOG_FILE}")
        self.after(60_000, self._heartbeat)

    def _sess_traceback(self, s, text):
        self._file_log(f"[{s.name}] {text.strip()}")

    def _on_tk_error(self, exc, val, tb):
        self._ui_log("Internal error: " + "".join(traceback.format_exception(exc, val, tb)).strip())

    # -- UI handlers ------------------------------------------------------------
    def _ui_log(self, msg, who=None):
        tag = "good" if msg.startswith(("CLAIMED", "New campaign", "READY")) else \
              "warn" if msg.startswith(("WARNING", "No progress", "Failed")) else None
        if msg.startswith("CLAIMED"):
            msg = "♥ " + msg
        self._file_log((f"[{who}] " if who else "") + msg)
        self.log_box.configure(state="normal")
        self.log_box.insert("end", datetime.now().strftime("%H:%M:%S  "), "time")
        if who:
            self.log_box.insert("end", f"[{who}] ", "who")
        self.log_box.insert("end", msg + "\n", tag)
        lines = int(self.log_box.index("end-1c").split(".")[0])
        if lines > MAX_LOG_LINES:  # keep the console from growing forever while mining for days
            self.log_box.delete("1.0", f"{lines - MAX_LOG_LINES}.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _ui_status(self, text):
        """App-wide status (e.g. the shared campaign scan)."""
        self.sidebar.set_status(text)

    def _ui_blocked(self, info):
        """Red banner: why watch time isn't (fully) reaching Twitch and what to do (info=None hides it)."""
        if not info:
            self.blocked_banner.grid_remove()
            return
        if not isinstance(info, dict):
            info = {"cause": "Twitch's video servers can't be reached", "fix": "", "error": ""}
        error = info.get("error", "")
        short = error if len(error) <= 140 else error[:137] + "..."
        if info.get("partial"):  # some reports get through: slower, not stopped
            head = f"Drops are progressing slower: {info['partial']}, because {info['cause']}."
        else:
            head = f"Watch time isn't reaching Twitch: {info['cause']}."
        self.blocked_details = f"Doki Twitch Miner v{APP_VERSION}\n{head}\nFix: {info['fix']}\nError: {error}"
        self.blocked_banner.configure(text=f"{head}\n{info['fix']}\nError: {short}   (click to copy these details)")
        self.blocked_banner.grid()

    def _copy_banner(self, _event=None):
        if self.blocked_details:
            self.clipboard_clear()
            self.clipboard_append(self.blocked_details)
            self.log("Copied the connection problem details to the clipboard")

    def _ui_progress(self, info):
        if not info:
            self.watch_login = None
            self.channel_var.set("Not watching")
            self.camp_title_var.set("-")
            self.drop_title_var.set("-")
            self.camp_text_var.set("")
            self.drop_text_var.set("")
            self.camp_bar["value"] = 0
            self.drop_bar["value"] = 0
            return
        ch = info["channel"]
        self.watch_login = ch["login"]
        self.channel_var.set(f"{ch['display']}  ·  {ch['game_name']}  ·  {ch.get('viewers', 0):,} viewers")
        kind = f"   [{info['kind']}]" if info.get("kind") else ""
        self.camp_title_var.set(f"{info['game']}  —  {info['campaign']}{kind}")
        self.camp_bar["value"] = info["camp_pct"]
        self.camp_text_var.set(f"{info['claimed']}/{info['count']} drops  ·  {info['camp_pct']:.0f}%  ·  "
                               f"{fmt_minutes(info['camp_left'])} left")
        drop = info["drop"]
        if drop:
            pct = 100 * drop["cur"] / drop["req"] if drop["req"] else 0
            self.drop_title_var.set(drop["name"])
            self.drop_bar["value"] = pct
            self.drop_text_var.set(f"{drop['cur']}/{drop['req']} min  ·  {pct:.0f}%  ·  "
                                   f"{fmt_minutes(drop['req'] - drop['cur'])} left")
        else:
            self.drop_title_var.set("Waiting for Twitch to report progress...")
            self.drop_bar["value"] = 0
            self.drop_text_var.set("")

    def _ui_channels(self, channels, watching):
        self.chan_tree.delete(*self.chan_tree.get_children())
        for ch in sorted(channels, key=lambda c: -int(c.get("viewers") or 0)):
            is_watching = ch["login"] == watching
            self.chan_tree.insert("", "end", iid=ch["login"],
                                  values=(ch["display"], f"{int(ch.get('viewers') or 0):,}",
                                          "Watching" if is_watching else "Online"),
                                  tags=("watching",) if is_watching else ())

    def _ui_campaigns(self, cards, claimed_total, last_scan, queue_rows=None):
        if queue_rows is not None:
            self.queue_rows = queue_rows
            self._refresh_queue_list()
        ids = [c["id"] for c in cards]
        if set(ids) != set(self.cards):
            for card in self.cards.values():
                card.frame.destroy()
            self.cards_canvas.delete("card")
            self.cards = {}
            for c in cards:
                card = CampaignCard(self, self.cards_canvas, c)
                card.win = self.cards_canvas.create_window(0, 0, window=card.frame, anchor="nw",
                                                           state="hidden", tags="card")
                self.cards[c["id"]] = card
        else:
            for c in cards:
                self.cards[c["id"]].update(c)
        self.card_order = ids
        self.slug_states = {}
        for c in cards:
            self.slug_states.setdefault(c["slug"], set()).add(c["state"])
        sel = self.prio_list.curselection()
        self._refresh_prio_list(sel[0] if sel else None)
        selected = set(self.discovery.selected_slugs())
        for slug, var in self.game_vars.items():
            var.set(slug in selected)
        games = len({c["slug"] for c in cards})
        when = datetime.fromtimestamp(last_scan).strftime("%H:%M") if last_scan else "-"
        self.scan_info_var.set(f"{len(cards)} campaigns · {games} games · scanned {when}")
        self.apply_filter()

    # -- Per-account events -----------------------------------------------------
    def _sess_log(self, s, msg):
        self._ui_log(msg, who=s.name if len(self.sessions) > 1 else None)

    def _sess_status(self, s, text):
        s.status = text
        if s is self.view:
            self.sidebar.set_status(text)
            if s.miner:
                self.mining_status_var.set(text)
        self._refresh_accounts_table()

    def _sess_progress(self, s, info):
        if info:
            drop = info.get("drop")
            s.watching = f"▶ {info['channel']['display']}  ·  " + (
                f"{drop['name']} {drop['cur']}/{drop['req']}m" if drop else info["campaign"])
        else:
            s.watching = ""
        self._refresh_accounts_table()

    def _sess_campaigns(self, s, cards, claimed_total, last_scan, queue_rows=None):
        self.sidebar.set_claimed(sum(x.store.claimed_total for x in self.sessions))

    def _sess_stopped(self, s, miner):
        if s.miner is miner:
            s.miner = None
            self._forget_mining_view(s)
            self._refresh_accounts_table()
            self._update_start_button()

    def _sess_session_expired(self, s):
        login = s.login
        self._remove_session(s)
        if login:
            self.accounts.remove(login)
            self._notice("Twitch login expired",
                         f"The login for {login} expired or was revoked.\nUse \"Add account\" to log in again.")

    def _sess_blocked(self, s, info):
        self._update_tray()

    def _sess_scan_done(self, s):
        s.scanning = False
        if s is self.view:
            self._update_view_buttons()
            if not s.miner:
                self.sidebar.set_status("Ready")
            self.apply_filter()

    def _sess_account_ready(self, s, ok):
        if not ok:
            s.state, s.status = "expired", "Login expired - use Add account"
            self.log(f"The saved login for {s.name} is no longer valid - use Add account to log in again")
        else:
            s.state, s.status, s.login = "ready", "Ready", s.client.login
            if s.login not in self.accounts.logins():  # migrated old single-account file
                self.accounts.upsert(s.login, s.client.user_id, s.client.token)
            self.log(f"Logged in as {s.login}")
        self._refresh_accounts_table()
        self._update_start_button()
        if s is self.view:
            self._show_view()
        if s.state == "ready":
            if self.mining and self._mine_enabled(s):
                self._start_session(s)
            elif s is self.view:
                self.start_scan(s)

    def _ui_device_code(self, device):
        url = device.get("verification_uri", "https://www.twitch.tv/activate")
        code = device["user_code"]
        self.clipboard_clear()
        self.clipboard_append(code)
        self.log(f"Enter code {code} at {url}")
        self._unhide()
        messagebox.showinfo(
            "Add a Twitch account",
            f"Your browser will open {url}\n\nConfirm this code there:\n\n    {code}\n\n"
            "The code is on your clipboard.\n\nTo add a DIFFERENT account, make sure that account is the one "
            "logged in on twitch.tv in your browser (or open the link in a private window).")
        webbrowser.open(url)

    def _ui_add_done(self, account):
        self.add_btn.set(state="normal")
        if not account:
            return
        self.accounts.upsert(account["login"], account["user_id"], account["token"])
        self.log(f"Added account {account['login']}")
        old = next((s for s in self.sessions if s.login == account["login"]), None)
        if old:
            self._remove_session(old)  # logged in again: replace the old session
        self._set_view(self._add_session(self.accounts.get(account["login"])))

    # ======================================================================
    # Accounts (every saved account gets a session; the UI views one of them)
    # ======================================================================
    def _restore_account(self):
        self.mining = bool(self.settings.get("auto_mine_on_launch")) or self.resume_mining
        for account in self.accounts.accounts:
            self._add_session(account)
        if not self.sessions:
            self.mining = False
            self._set_view(None)
            return
        view = next((s for s in self.sessions if s.login and s.login == self.accounts.active), self.sessions[0])
        self._set_view(view)
        self._update_start_button()

    def _add_session(self, account):
        s = Session(self, account)
        self.sessions.append(s)
        emit = self.emitter(s)

        def check():
            # A failed *connection* is not an expired login: when the app starts with Windows the
            # network / VPN is often not up yet. Keep retrying until Twitch actually answers.
            attempt = 0
            while not self.closing.is_set() and s in self.sessions:
                try:
                    ok = s.client.validate()
                    break
                except TwitchError as e:
                    attempt += 1
                    if attempt == 1:
                        emit("log", f"Can't reach Twitch yet ({e}) - retrying until the connection is up")
                    emit("status", "Waiting for the network...")
                    self.closing.wait(min(15 * attempt, 60))
            else:
                return
            emit("account_ready", ok)
        self._bg(check)
        self._refresh_accounts_table()
        return s

    def _remove_session(self, s):
        self._stop_session(s)
        if s in self.sessions:
            self.sessions.remove(s)
        if s is self.view:
            self._set_view(self.sessions[0] if self.sessions else None)
        self._refresh_accounts_table()
        self._update_start_button()

    def _set_view(self, s):
        """Show `s`'s progress, channels and campaigns (mining keeps running on every account)."""
        self.view = s
        if s and s.login and self.accounts.active != s.login:
            self.accounts.active = s.login
            self.accounts.save()
        self._show_view()
        if s and s.state == "ready" and not s.miner:
            self.start_scan(s, force=False)  # adopt the latest shared scan for this account

    def _show_view(self):
        """Repaint everything account-specific from the viewed session's latest data."""
        s = self.view
        self._ui_campaigns_clear()
        self._ui_blocked(None)
        self._ui_progress(None)
        self._ui_channels([], None)
        login = (s.login if s else "") or ""
        if self.sidebar.login != login:
            self.sidebar.login = login
            self.sidebar.redraw()
        if not s:
            self.account_status_var.set("Not logged in - click Add account")
            self.sidebar.set_status("Add a Twitch account to get started")
        else:
            self.account_status_var.set({"checking": "Checking login...",
                                         "expired": "Login expired - use Add account"}.get(
                s.state, f"Showing {s.login}"))
            for kind in self.VIEW_EVENTS:
                if kind in s.last:
                    getattr(self, f"_ui_{kind}")(*s.last[kind])
        self.mining_status_var.set(s.status if s and s.miner else "Idle")
        self._refresh_accounts_table()
        self._update_view_buttons()

    def _forget_mining_view(self, s):
        """Drop an account's live mining data (after its miner stops)."""
        s.watching = ""
        for kind in ("progress", "channels", "blocked"):
            s.last.pop(kind, None)
        if s is self.view:
            self._ui_blocked(None)
            self._ui_progress(None)
            self._ui_channels([], None)
            self.mining_status_var.set("Idle")

    def _mine_enabled(self, s):
        return s.login not in self.settings.get("mining_disabled", [])

    def _refresh_accounts_table(self):
        tree = self.acct_tree
        tree.delete(*tree.get_children())
        for s in self.sessions:
            enabled = self._mine_enabled(s)
            if s.state == "checking":
                status = s.status or "Checking login..."
            elif s.state == "expired":
                status = "Login expired - use Add account"
            elif s.miner:
                status = s.watching or s.status
            elif not enabled:
                status = "Not mining (tick to include)"
            elif self.mining:
                status = "Starting..."
            else:
                status = "Idle"
            tag = "mining" if s.miner else "off" if (not enabled or s.state == "expired") else ""
            claim = "☑" if self._claim_enabled(s) else "☐"
            tree.insert("", "end", iid=str(id(s)), values=("☑" if enabled else "☐", claim, s.name, status),
                        tags=(tag,) if tag else ())
        if self.view in self.sessions:
            tree.selection_set(str(id(self.view)))
        tree.configure(height=max(1, min(4, len(self.sessions))))
        active = [s.name for s in self.sessions if s.miner]
        if not self.mining:
            summary = "Not mining"
        elif active:
            summary = f"Mining on {len(active)} account{'s' if len(active) != 1 else ''}: {', '.join(active)}"
        else:
            summary = "Waiting for an account ticked \"Mine\" to be ready..."
        self.mining_summary_var.set(summary)
        self._update_tray()

    def _on_acct_click(self, event):
        """Click a row to view that account; click the Mine / Claim boxes to switch them."""
        tree = self.acct_tree
        s = next((x for x in self.sessions if str(id(x)) == tree.identify_row(event.y)), None)
        if s is not None:
            column = tree.identify_column(event.x)
            if column == "#1":
                self._toggle_mine(s)
            elif column == "#2":
                self._toggle_claim(s)
            elif s is not self.view:
                self._set_view(s)
        return "break"  # selection always follows the viewed account

    def _toggle_mine(self, s):
        if not s.login:
            return
        disabled = set(self.settings.get("mining_disabled", []))
        enable = s.login in disabled
        (disabled.discard if enable else disabled.add)(s.login)
        self.settings["mining_disabled"] = sorted(disabled)
        save_json(SETTINGS_FILE, self.settings)
        self.log(f"{'Will mine' if enable else 'Will not mine'} with {s.login}")
        if self.mining and s.state == "ready":
            if enable:
                self._start_session(s)
            else:
                self._stop_session(s)
        self._refresh_accounts_table()
        self._update_start_button()

    def _claim_enabled(self, s):
        return s.login not in self.settings.get("autoclaim_disabled", [])

    def _toggle_claim(self, s):
        """Auto-claim on/off for one account (the others are unaffected)."""
        if not s.login:
            return
        disabled = set(self.settings.get("autoclaim_disabled", []))
        enable = s.login in disabled
        (disabled.discard if enable else disabled.add)(s.login)
        self.settings["autoclaim_disabled"] = sorted(disabled)  # replaced atomically; the stores read it
        save_json(SETTINGS_FILE, self.settings)
        if enable:
            self.log(f"Auto-claim on for {s.login} - claiming anything that's waiting")
            if s.state == "ready":
                self._bg(self._safe_store_call, s, s.store.sync_inventory)  # claim waiting drops now
        else:
            self.log(f"Auto-claim off for {s.login} - finished drops will wait for you "
                     "(Claim button on the campaign card)")
        self._refresh_accounts_table()

    def _safe_store_call(self, s, fn, *args):
        try:
            fn(*args)
        except TwitchError as e:
            s.store.emit("log", f"Couldn't reach Twitch: {e}")

    def on_drop_button(self, card_data, drop_id):
        """The button on each drop row: Claim when it's ready, otherwise add to / remove from the queue."""
        drop = next(d for d in card_data["drops"] if d["id"] == drop_id)
        if drop["status"] == "ready":
            s = self.view
            if s and s.state == "ready":
                self.log(f"Claiming {drop['name']} for {s.name}...")
                self._bg(self._safe_store_call, s, s.store.claim_now, drop_id)
        else:
            self.on_queue_toggle(card_data, drop_id)

    def on_add_account(self):
        self.add_btn.set(state="disabled")
        self.login_cancel.clear()
        self._bg(self._add_account_flow)

    def _add_account_flow(self):
        tmp = TwitchClient(self.settings, self.accounts.device_id)
        try:
            device = tmp.start_device_login()
            self.emit("device_code", device)
            self.emit("status", "Waiting for you to confirm the code on twitch.tv...")
            if tmp.poll_device_login(device, self.login_cancel):
                self.emit("add_done", {"login": tmp.login, "user_id": tmp.user_id, "token": tmp.token})
                return
            self.log("Login cancelled or timed out")
        except TwitchError as e:
            self.log(str(e))
        self.emit("add_done", None)

    def on_remove_account(self):
        s = self.view
        if not s:
            return
        if not messagebox.askyesno("Remove account", f"Log out and remove {s.name} from this app?"):
            return
        if s.login:
            self.accounts.remove(s.login)
        self._remove_session(s)
        self.log(f"Removed account {s.name}")

    # ======================================================================
    # Mining / scanning
    # ======================================================================
    def _update_start_button(self):
        ready = any(s.state == "ready" for s in self.sessions)
        self.start_btn.set(text="Stop mining" if self.mining else "Start mining",
                           state="normal" if (ready or self.mining) else "disabled")

    def _update_view_buttons(self):
        s = self.view
        ok = bool(s and s.state == "ready" and not s.scanning)
        for b in (self.refresh_btn, self.refresh_btn2):
            b.set(state="normal" if ok else "disabled")

    def _start_session(self, s):
        if s.miner or s.state != "ready":
            return
        s.miner = Miner(s.store)
        s.status = "Starting..."
        threading.Thread(target=s.miner.run, daemon=True).start()
        self._sess_log(s, "Mining started")
        if s is self.view:
            self.mining_status_var.set(s.status)
        self._refresh_accounts_table()

    def _stop_session(self, s):
        if not s.miner:
            return
        s.miner.stop_event.set()
        s.miner.wake.set()
        s.miner = None
        s.store.target_id = None
        self._bg(s.store.publish)
        self._forget_mining_view(s)

    def on_start_stop(self):
        if self.mining:
            self.mining = False
            for s in self.sessions:
                self._stop_session(s)
            self.sidebar.set_status("Stopped")
            self.log("Mining stopped")
        else:
            targets = [s for s in self.sessions if s.state == "ready" and self._mine_enabled(s)]
            if not targets:
                self._unhide()
                messagebox.showinfo("Start mining", "No logged-in account is ticked \"Mine\" in the Accounts table.")
                return
            self.mining = True
            for s in targets:
                self._start_session(s)
        self._refresh_accounts_table()
        self._update_start_button()

    def start_scan(self, s=None, force=True):
        s = s or self.view
        if not s or s.state != "ready" or s.scanning:
            return
        s.scanning = True
        if s is self.view:
            self._update_view_buttons()
        store, emit = s.store, self.emitter(s)
        max_age = 0 if force else max(2, int(self.settings.get("refresh_minutes", 10))) * 60

        def run():
            try:
                store.ensure_fresh(max_age)
            except TwitchError as e:
                emit("log", f"Campaign scan failed: {e}")
            emit("scan_done")
        self._bg(run)

    def on_refresh(self):
        s = self.view
        if not s or s.state != "ready":
            return
        for x in self.sessions:
            x.store.stalled.clear()
        self.start_scan(s, force=True)
        self._wake_miners()

    def _wake_miners(self):
        for s in self.sessions:
            if s.miner:
                s.miner.wake.set()  # re-pick what to watch right away

    def _publish_all(self):
        for s in self.sessions:
            if s.state == "ready":
                self._bg(s.store.publish)

    def _idle_rescan(self):
        if self.view and not self.view.miner:
            self.start_scan(self.view, force=False)  # keeps the viewed account's list current
        self.after(60_000, self._idle_rescan)

    # ======================================================================
    # Campaign list
    # ======================================================================
    def _ui_campaigns_clear(self):
        for card in self.cards.values():
            card.frame.destroy()
        self.cards_canvas.delete("card")
        self.cards, self.card_order = {}, []
        self.slug_states = {}
        self._refresh_prio_list()
        self.scan_info_var.set("")
        self.apply_filter()

    def game_var(self, slug):
        if slug not in self.game_vars:
            selected = self.discovery.selected_slugs()
            self.game_vars[slug] = tk.BooleanVar(value=slug in selected)
        return self.game_vars[slug]

    def apply_filter(self, reset_scroll=False):
        """Lay the matching campaign cards out on the (scrolling, polka-dotted) canvas."""
        if self._laying_out:
            return  # re-entered from a <Configure> fired while measuring; the outer pass finishes
        self._laying_out = True
        try:
            self._layout_cards(reset_scroll)
        finally:
            self._laying_out = False

    def _layout_cards(self, reset_scroll):
        canvas = self.cards_canvas
        query = self.search_var.get().strip().lower()
        mode = self.filter_var.get()
        order = self.card_order
        if mode == "Queued drops":  # show them in queue order
            order = sorted(order, key=lambda cid: min(
                (d["queued"] for d in self.cards[cid].data["drops"] if d["queued"]), default=999))
        shown = []
        for cid in order:
            card = self.cards[cid]
            if query and query not in card.search_text:
                continue
            if mode == "Queued drops" and not card.queued:
                continue
            if mode == "Streamer drops" and card.kind_text != "Streamer drop":
                continue
            if mode == "Picked games" and not card.selected:
                continue
            if mode == "Available to mine" and card.state not in ("Mining", "Queued", "Available"):
                continue
            if mode == "Ready to claim" and not any(d["status"] == "ready" for d in card.data["drops"]):
                continue
            if mode == "Completed" and card.state != "Completed":
                continue
            shown.append(card)
        for card in self.cards.values():
            canvas.itemconfigure(card.win, state="hidden")
        canvas.update_idletasks()  # card sizes + canvas width are only known after layout
        width = max(200, canvas.winfo_width() - 2)
        y = 0
        for card in shown:
            canvas.coords(card.win, 0, y)
            canvas.itemconfigure(card.win, width=width, state="normal")
            y += card.frame.winfo_reqheight() + 12
        canvas.delete("empty")
        if not shown:
            if not self.store:
                text = "Log in to see the drop campaigns running on Twitch."
            elif not self.cards:
                busy = self.scanning or self.miner or not self.store.last_scan
                text = "Scanning Twitch for drop campaigns..." if busy else "No campaigns found."
            else:
                text = "No campaigns match your search."
            canvas.create_text(width / 2, 60, text=text, font=self.fonts["panel"], fill=self.p["heading"],
                               tags="empty")
        canvas.content_height = y
        canvas.configure(scrollregion=(0, 0, width, max(y, canvas.winfo_height())))
        if reset_scroll:
            canvas.yview_moveto(0)
        canvas.redraw()

    def _on_wheel(self, event):
        widget = self.winfo_containing(event.x_root, event.y_root)
        canvas = self.cards_canvas
        while widget is not None and widget is not canvas:
            widget = widget.master
        if widget is canvas and canvas.content_height > canvas.winfo_height():
            canvas.yview_scroll(int(-event.delta / 120), "units")

    LIVE_STATES = {"Queued", "Available", "Offline", "Not progressing", "Ready to claim", "Account not linked"}

    def game_status(self, slug):
        """How a game in the Games list is doing: mining it, it has drops, or it's waiting for some."""
        states = self.slug_states.get(slug, set())
        if "Mining" in states:
            return "mining now"
        if states & self.LIVE_STATES:
            return "drops live"
        return "waiting for drops"

    def _refresh_prio_list(self, select=None):
        self.prio_list.delete(0, "end")
        for i, game in enumerate(self.settings["priority_games"], 1):
            status = self.game_status(game_slug(self.settings, game)) if self.store else ""
            self.prio_list.insert("end", f"  {i}.  {game}" + (f"   · {status}" if status else ""))
        if select is not None and 0 <= select < self.prio_list.size():
            self.prio_list.selection_set(select)

    def _save_priority(self, games, select=None):
        self.settings["priority_games"] = games  # replaced atomically; the miner reads it
        save_json(SETTINGS_FILE, self.settings)
        self._refresh_prio_list(select)
        self._publish_all()
        self._wake_miners()

    def on_toggle_game(self, slug, game_name):
        games = [g for g in self.settings["priority_games"] if game_slug(self.settings, g) != slug]
        if self.game_var(slug).get():
            games.append(game_name)
            self.settings.setdefault("game_slugs", {})[game_name] = slug
            self.log(f"Mining {game_name} (priority {len(games)})")
        else:
            self.log(f"No longer mining {game_name}")
        self._save_priority(games)

    def on_add_game_dialog(self):
        if self.add_dialog and self.add_dialog.alive():
            self.add_dialog.top.lift()
            self.add_dialog.entry.focus_set()
            return
        self.add_dialog = AddGameDialog(self)

    def _ui_game_search(self, seq, query, found, error):
        if self.add_dialog and self.add_dialog.alive():
            self.add_dialog.show_results(seq, query, found, error)

    def add_game(self, slug, name):
        """Add a Twitch game to the Games list. It's scanned with every rescan, so it's mined as soon as one
        of its campaigns starts. False if it's already in the list."""
        if slug in self.discovery.selected_slugs():
            return False
        self.settings.setdefault("game_slugs", {})[name] = slug
        games = [g for g in self.settings["priority_games"] if g != name] + [name]
        if slug in self.game_vars:
            self.game_vars[slug].set(True)
        self.log(f"Added {name} to your games (priority {len(games)}) - it's mined as soon as it has drops")
        self._save_priority(games, len(games) - 1)
        for s in self.sessions:
            if s.state == "ready":
                self._bg(self._scan_new_game, s, slug)
        return True

    def _scan_new_game(self, s, slug):
        """A just-added game may have drops already: look now rather than at the next rescan."""
        try:
            s.store.rescan_game(slug)
        except TwitchError:
            return  # the next rescan tries again
        s.store.publish()
        if s.miner:
            s.miner.wake.set()

    def on_move_game(self, delta):
        sel = self.prio_list.curselection()
        if not sel:
            return
        i, games = sel[0], list(self.settings["priority_games"])
        j = i + delta
        if 0 <= j < len(games):
            games[i], games[j] = games[j], games[i]
            self._save_priority(games, j)

    def on_remove_prio(self):
        sel = self.prio_list.curselection()
        if not sel:
            return
        games = list(self.settings["priority_games"])
        removed = games.pop(sel[0])
        if game_slug(self.settings, removed) in self.game_vars:
            self.game_vars[game_slug(self.settings, removed)].set(False)
        self.log(f"No longer mining {removed}")
        self._save_priority(games, min(sel[0], len(games) - 1))

    # -- Drop queue -------------------------------------------------------------
    QUEUE_COLORS = {"Mining": "accent", "Live": "accent", "Offline": "muted", "Claimed": "success",
                    "Ready to claim": "success",
                    "Expired": "muted", "Not found": "muted", "Not linked": "danger",
                    "": "muted"}

    def _queue_rows_now(self):
        """Display rows in the current queue order (status from the latest snapshot)."""
        queue_ = self.settings.get("drop_queue", [])
        rows = self.queue_rows
        if [r["drop_id"] for r in rows] != [e["drop_id"] for e in queue_]:
            known = {r["drop_id"]: r for r in rows}  # queue edited since the last snapshot
            rows = [known.get(e["drop_id"]) or {"drop_id": e["drop_id"], "label": e.get("label", "?"),
                                                "status": ""} for e in queue_]
        return rows

    def _refresh_queue_list(self, select_ids=None):
        """Redraw the queue list, keeping the same drops selected and the scroll position."""
        ql = self.queue_list
        if select_ids is None:
            select_ids = {self._queue_ids[i] for i in ql.curselection() if i < len(self._queue_ids)}
        top = ql.yview()[0]
        rows = self._queue_rows_now()
        ql.delete(0, "end")
        for i, row in enumerate(rows, 1):
            status = row["status"]
            mark = {"Mining": "▶", "Live": "●", "Claimed": "♥",
                    "Ready to claim": "★"}.get(status, "○")
            ql.insert("end", f" {mark} {i}. {row['label']}" + (f"   — {status}" if status else ""))
            ql.itemconfigure(i - 1, foreground=self.p[self.QUEUE_COLORS.get(status, "fg")])
        self._queue_ids = [r["drop_id"] for r in rows]
        ql.yview_moveto(top)
        for i, drop_id in enumerate(self._queue_ids):
            if drop_id in select_ids:
                ql.selection_set(i)
                ql.see(i)

    def _save_queue(self, queue_, select_ids=None, persist=True):
        self.settings["drop_queue"] = queue_  # replaced atomically; the miner reads it
        self._refresh_queue_list(select_ids)
        if persist:
            self._persist_queue()

    def _persist_queue(self):
        save_json(SETTINGS_FILE, self.settings)
        self._publish_all()  # updates the "#n" badges on the campaign cards
        self._wake_miners()  # every account re-picks what to watch right away

    # -- Reordering ---------------------------------------------------------------
    def _queue_move(self, src, dst, persist=True):
        """Move the drop at position src to position dst (0-based)."""
        queue_ = list(self.settings.get("drop_queue", []))
        if not 0 <= src < len(queue_):
            return
        dst = max(0, min(dst, len(queue_) - 1))
        if src == dst:
            return
        entry = queue_.pop(src)
        queue_.insert(dst, entry)
        self._save_queue(queue_, {entry["drop_id"]}, persist)

    def _queue_swap(self, i, j):
        queue_ = list(self.settings.get("drop_queue", []))
        if i == j or not (0 <= i < len(queue_) and 0 <= j < len(queue_)):
            return
        queue_[i], queue_[j] = queue_[j], queue_[i]
        self.log(f"Swapped queue #{i + 1} and #{j + 1}")
        self._save_queue(queue_, {queue_[i]["drop_id"], queue_[j]["drop_id"]})

    def _queue_move_selected(self, where):
        """where: -1 / +1 (one step), "top" or "bottom". Works on the first selected drop."""
        sel = self.queue_list.curselection()
        if not sel:
            return
        i, n = sel[0], len(self.settings.get("drop_queue", []))
        dst = {"top": 0, "bottom": n - 1}.get(where, i + where if isinstance(where, int) else i)
        self._queue_move(i, dst)

    def on_queue_swap(self):
        sel = self.queue_list.curselection()
        if len(sel) != 2:
            messagebox.showinfo("Swap drops", "Ctrl+click two drops in the queue, then click Swap.\n\n"
                                              "(Or right-click a drop and use \"Swap with\".)")
            return
        self._queue_swap(sel[0], sel[1])

    # -- Drag and drop --------------------------------------------------------------
    def _queue_press(self, event):
        ql = self.queue_list
        self._drag = None
        if event.state & 0x0005:  # Shift / Ctrl: normal multi-select
            return
        i = ql.nearest(event.y)
        if 0 <= i < ql.size() and ql.bbox(i):
            self._drag = {"index": i, "moved": False}

    def _queue_drag(self, event):
        if not self._drag:
            return
        ql = self.queue_list
        if event.y < 0:
            ql.yview_scroll(-1, "units")  # auto-scroll while dragging past the edges
        elif event.y > ql.winfo_height():
            ql.yview_scroll(1, "units")
        target = ql.nearest(event.y)
        if 0 <= target < ql.size() and target != self._drag["index"]:
            self._queue_move(self._drag["index"], target, persist=False)
            self._drag.update(index=target, moved=True)
            ql.configure(cursor="sb_v_double_arrow")
        return "break"  # don't let the listbox turn the drag into a range selection

    def _queue_release(self, event):
        if self._drag and self._drag["moved"]:
            i = self._drag["index"]
            self.log(f"Moved {self.settings['drop_queue'][i].get('label', '?')} to #{i + 1}")
            self._persist_queue()
        self._drag = None
        self.queue_list.configure(cursor="")

    # -- Right-click menu ------------------------------------------------------------
    def _queue_menu_for(self, i):
        """Build the context menu for queue position i."""
        queue_ = self.settings.get("drop_queue", [])
        n = len(queue_)
        p, font = self.p, self.fonts["small"]
        menu = self.queue_menu
        menu.delete(0, "end")
        for child in menu.winfo_children():
            child.destroy()
        style = dict(tearoff=False, bg=p["field"], fg=p["fg"], activebackground=p["accent"],
                     activeforeground="#ffffff", disabledforeground=p["heading"], font=font, bd=0)
        menu.configure(**{k: v for k, v in style.items() if k != "tearoff"})
        label = queue_[i].get("label", "?")
        menu.add_command(label=f"#{i + 1}  {label}", state="disabled")
        menu.add_separator()
        menu.add_command(label="Move to top", command=lambda: self._queue_move(i, 0), state="normal" if i else "disabled")
        menu.add_command(label="Move up", command=lambda: self._queue_move(i, i - 1), state="normal" if i else "disabled")
        menu.add_command(label="Move down", command=lambda: self._queue_move(i, i + 1),
                         state="normal" if i < n - 1 else "disabled")
        menu.add_command(label="Move to bottom", command=lambda: self._queue_move(i, n - 1),
                         state="normal" if i < n - 1 else "disabled")
        move_to = tk.Menu(menu, **style)
        swap = tk.Menu(menu, **style)
        for k, other in enumerate(queue_):
            if k == i:
                continue
            move_to.add_command(label=f"#{k + 1}", command=lambda k=k: self._queue_move(i, k))
            swap.add_command(label=f"#{k + 1}  {other.get('label', '?')}", command=lambda k=k: self._queue_swap(i, k))
        menu.add_cascade(label="Move to position", menu=move_to, state="normal" if n > 1 else "disabled")
        menu.add_cascade(label="Swap with", menu=swap, state="normal" if n > 1 else "disabled")
        menu.add_separator()
        menu.add_command(label="Remove from queue", command=lambda: self._queue_remove_at(i))
        return menu

    def _queue_context(self, event):
        ql = self.queue_list
        i = ql.nearest(event.y)
        if not (0 <= i < ql.size() and ql.bbox(i)):
            return
        if i not in ql.curselection():
            ql.selection_clear(0, "end")
            ql.selection_set(i)
        self._queue_menu_for(i).tk_popup(event.x_root, event.y_root)

    def queue_context_for_drop(self, drop_id, event):
        """Right-click on a card's "#n" badge: same menu, for that drop."""
        ids = [e["drop_id"] for e in self.settings.get("drop_queue", [])]
        if drop_id in ids:
            self._queue_menu_for(ids.index(drop_id)).tk_popup(event.x_root, event.y_root)

    def _queue_remove_at(self, i):
        queue_ = list(self.settings.get("drop_queue", []))
        if 0 <= i < len(queue_):
            removed = queue_.pop(i)
            self.log(f"Removed {removed.get('label', '?')} from the drop queue")
            self._save_queue(queue_, set())

    def on_queue_toggle(self, card_data, drop_id):
        queue_ = list(self.settings.get("drop_queue", []))
        existing = [e for e in queue_ if e["drop_id"] == drop_id]
        drop = next(d for d in card_data["drops"] if d["id"] == drop_id)
        if existing:
            queue_ = [e for e in queue_ if e["drop_id"] != drop_id]
            self.log(f"Removed {drop['name']} from the drop queue")
        else:
            queue_.append({"drop_id": drop_id, "campaign_id": card_data["id"], "game": card_data["slug"],
                           "game_name": card_data["game"], "label": f"{card_data['game']} · {drop['name']}",
                           "logins": [s for s, _ in card_data["streamers"]][:4]})
            self.log(f"Queued {drop['name']} ({card_data['game']}) at position {len(queue_)}")
        self._save_queue(queue_)

    def on_queue_remove(self):
        sel = self.queue_list.curselection()
        if not sel:
            return
        queue_ = list(self.settings.get("drop_queue", []))
        removed = [queue_[i] for i in sel if i < len(queue_)]
        queue_ = [e for i, e in enumerate(queue_) if i not in sel]
        for entry in removed:
            self.log(f"Removed {entry.get('label', '?')} from the drop queue")
        nxt = queue_[min(sel[0], len(queue_) - 1)]["drop_id"] if queue_ else None
        self._save_queue(queue_, {nxt} if nxt else set())

    def on_queue_clear_done(self):
        done = {r["drop_id"] for r in self.queue_rows if r["status"] in ("Claimed", "Expired", "Not found")}
        queue_ = [e for e in self.settings.get("drop_queue", []) if e["drop_id"] not in done]
        if len(queue_) != len(self.settings.get("drop_queue", [])):
            self.log(f"Cleared {len(self.settings['drop_queue']) - len(queue_)} finished drop(s) from the queue")
            self._save_queue(queue_)

    # ======================================================================
    # Settings
    # ======================================================================
    def on_theme_changed(self):
        self.settings["dark_mode"] = self.theme_var.get() == "monika"
        save_json(SETTINGS_FILE, self.settings)
        self.apply_theme()

    def on_toggle_startup(self):
        want = self.startup_var.get()
        try:
            set_run_on_startup(want)
            self.log("Will open when Windows starts" if want else "Removed from Windows startup")
        except OSError as e:
            self.startup_var.set(not want)
            messagebox.showerror("Startup setting", f"Could not change the startup setting:\n{e}")

    def on_uninstall(self):
        """Settings > Uninstall: stop, sign out on Twitch, remove startup entry / shortcuts / data / program."""
        exe = program_file()
        logins = self.accounts.logins()
        what = [
            "\u2022 stops mining and signs the miner out of "
            + (f"your {len(logins)} Twitch account(s), on Twitch too" if logins else "Twitch"),
            "\u2022 removes it from Windows startup and deletes its shortcuts",
            f"\u2022 deletes its settings, saved logins, campaign list, log and fonts:\n   {APP_DIR}",
        ]
        if exe:
            what.append(f"\u2022 deletes the program itself:\n   {exe}")
        if not messagebox.askyesno(
                "Uninstall Doki Twitch Miner",
                "This removes Doki Twitch Miner from this PC:\n\n" + "\n".join(what)
                + "\n\nYour Twitch accounts, claimed drops and game items are not affected.\n"
                  "This can't be undone. Uninstall now?", icon="warning", default="no"):
            return
        self.uninstall_btn.state(["disabled"])
        self.mining = False
        for s in self.sessions:
            self._stop_session(s)
        self.sidebar.set_status("Uninstalling...")
        self.log("Uninstalling...")
        accounts = [self.accounts.get(login) for login in logins]

        def sign_out():
            failed = []
            for account in accounts:
                try:
                    if not TwitchClient(self.settings, self.accounts.device_id, account).revoke():
                        failed.append(account.get("login"))
                except TwitchError:
                    failed.append(account.get("login"))
            self.emit("uninstall_done", exe, failed)
        self._bg(sign_out)

    def _ui_uninstall_done(self, exe, failed):
        self._unhide()
        notes = []
        try:
            set_run_on_startup(False)
        except OSError as e:
            notes.append(f"Couldn't remove it from Windows startup ({e}).")
        data = os.path.abspath(APP_DIR)
        paths = [data] if os.path.basename(data) == "TwitchDropClaimer" else []  # only ever this app's folder
        if exe:
            paths.append(exe)
        try:
            # A one-file .exe runs as two processes; both must be gone before its file can be deleted.
            schedule_removal(paths, [os.getpid()] + ([os.getppid()] if exe else []))
        except OSError as e:
            notes.append(f"Couldn't start the clean-up ({e}). After it closes, delete these yourself:\n"
                         + "\n".join(paths))
        if failed:
            notes.append(f"Couldn't sign the miner out of {', '.join(failed)} on Twitch (no connection?). To "
                         "finish, open twitch.tv > Settings > Connections and disconnect it there.")
        if not exe:
            notes.append("This copy runs from source code, so its folder was left alone - delete it yourself "
                         f"if you want:\n{os.path.dirname(os.path.abspath(__file__))}")
        notes.append("If you pinned it to the taskbar, unpin it.")
        self._file_log("Uninstalled")
        messagebox.showinfo("Doki Twitch Miner uninstalled",
                            "Doki Twitch Miner has been uninstalled. It closes now, and its files are removed a "
                            "few seconds later.\n\n" + "\n\n".join(notes))
        self.on_close()

    # -- Updates -----------------------------------------------------------------
    def on_check_updates(self):
        """Settings > Check for updates: ask GitHub for the latest release."""
        self.update_btn.state(["disabled"])
        self.update_var.set("Checking GitHub for a newer version...")

        def check():
            try:
                self.emit("update_checked", updater.latest_release(), None)
            except updater.UpdateError as e:
                self.emit("update_checked", None, str(e))
        self._bg(check)

    def _update_idle(self, text):
        self.update_var.set(text)
        self.update_btn.state(["!disabled"])

    def _ui_update_checked(self, release, error):
        if error:
            self._update_idle(f"Couldn't check for updates: {error}.")
            return
        new = release["version"]
        if not updater.is_newer(new):
            self._update_idle(f"You have v{APP_VERSION}, the latest version ♥")
            return
        exe = program_file()  # None when running from source: then its folder is updated
        folder = os.path.dirname(os.path.abspath(__file__))
        if exe and not release["asset"]:
            self._update_idle(f"v{new} is out, but its file isn't ready to download yet - try again in a few "
                              "minutes.")
            return
        self._unhide()
        size = f" ({release['asset']['size'] / 2**20:.0f} MB)" if exe else ""
        notes = updater.short_notes(release["notes"])
        if not messagebox.askyesno(
                "Update available",
                f"Doki Twitch Miner v{new} is out (you have v{APP_VERSION}).\n\n"
                + (f"What's new:\n{notes}\n\n" if notes else "")
                + f"Install it now? The miner downloads it{size}, closes, swaps in the new version and opens again"
                + (", then carries on mining" if self.mining else "")
                + ". Your settings, logins and drop queue are kept."):
            self._update_idle(f"v{new} is out - click Check for updates to install it.")
            return
        self.update_var.set(f"Downloading v{new}...")
        self.log(f"Downloading the update to v{new}...")
        dest = exe + ".update" if exe else None

        def fetch():
            shown = [-1]

            def progress(done, total):
                pct = 100 * done // total
                if pct // 5 != shown[0] // 5:  # every 5 %
                    shown[0] = pct
                    self.emit("update_progress", new, pct)
            try:
                if exe:
                    updater.download(release["asset"], dest, progress, self.closing)
                else:
                    updater.update_source(folder, new)
            except updater.UpdateError as e:
                self.emit("update_failed", new, str(e))
                return
            self.emit("update_ready", new, dest, exe)
        self._bg(fetch)

    def _ui_update_progress(self, new, pct):
        self.update_var.set(f"Downloading v{new}... {pct}%")

    def _ui_update_failed(self, new, error):
        self._update_idle(f"Couldn't update to v{new}: {error}.")
        self.log(f"Couldn't update to v{new}: {error}")
        self._unhide()
        messagebox.showwarning("Update failed", f"Couldn't update to v{new}:\n{error}.\n\n"
                                                f"You still have v{APP_VERSION}, and it keeps working.")

    def _ui_update_ready(self, new, dest, exe):
        """Downloaded and checked: close, and let the helper open the new version (after swapping the .exe;
        a source copy's files are already in place)."""
        try:
            if exe:
                # A one-file .exe runs as two processes; both must be gone before its file can be replaced.
                updater.schedule_install(dest, exe, [os.getpid(), os.getppid()], resume_mining=self.mining)
            else:
                updater.schedule_restart(windowless_python(), os.path.abspath(__file__), [os.getpid()],
                                         resume_mining=self.mining)
        except OSError as e:
            if not exe:
                self._update_idle(f"v{new} is installed. Quit the miner and open it again to use it.")
                return
            try:
                os.remove(dest)
            except OSError:
                pass
            self._ui_update_failed(new, f"couldn't start the installer ({e})")
            return
        self._file_log(f"Updating from v{APP_VERSION} to v{new}")
        self.on_close()

    def _after_update(self, args):
        """Opened by the updater: say how it went."""
        if "--updated-from" in args:
            i = args.index("--updated-from")
            old = args[i + 1] if i + 1 < len(args) else "?"
            self.update_var.set(f"Updated from v{old} to v{APP_VERSION} ♥")
            self.log(f"Updated from v{old} to v{APP_VERSION} ♥")
            self._file_log(f"Updated from v{old}")
        elif "--update-failed" in args:
            self.update_var.set(f"The update wasn't installed - you still have v{APP_VERSION}.")
            self._file_log("Update not installed")
            self.after(500, lambda: messagebox.showwarning(
                "Update not installed",
                "The new version couldn't replace this one: the file stayed in use, or antivirus blocked it. "
                f"You still have v{APP_VERSION}.\n\nTry Settings > Check for updates again, or download it "
                f"yourself:\n{updater.RELEASES_PAGE}"))

    def on_toggle_unselected(self):
        """Turning on "mine games I haven't picked" needs a yes - it's easy to tick by accident."""
        on = bool(self.unselected_var.get())
        if on and not messagebox.askyesno(
                "Mine games you haven't picked?",
                "When your drop queue and picked games have nothing left to mine, the miner will watch "
                "campaigns for ANY other game on Twitch (for example Marvel Rivals or World of Warcraft).\n\n"
                "Leave this off to only mine the games you picked - the miner then waits for them "
                "instead.\n\nTurn it on?"):
            self.unselected_var.set(False)
            on = False
        self.settings["mine_unselected_confirmed"] = on
        self.log("Will also mine games you haven't picked" if on else "Only mining your picked games and queue")
        self.on_setting_changed()

    def on_setting_changed(self):
        self.settings["start_minimized"] = bool(self.minimized_var.get())
        self.settings["auto_mine_on_launch"] = bool(self.automine_var.get())
        self.settings["minimize_to_tray"] = bool(self.min_tray_var.get())
        self.settings["close_to_tray"] = bool(self.close_tray_var.get())
        self.settings["mine_unselected"] = bool(self.unselected_var.get())
        self.settings["prefer_streamer_drops"] = bool(self.prefer_var.get())
        for key, var, low in (("refresh_minutes", self.refresh_var, 2), ("scan_categories", self.cats_var, 50)):
            try:
                self.settings[key] = max(low, int(var.get()))
            except (tk.TclError, ValueError):
                pass
        save_json(SETTINGS_FILE, self.settings)
        self._wake_miners()

    # ======================================================================
    # Tray (the window is hidden behind an icon by the clock; everything keeps running)
    # ======================================================================
    TRAY_RETRY_MS, TRAY_RETRIES = 2000, 15

    def _tray_setting(self, key):
        return tray.SUPPORTED and bool(self.settings.get(key))

    def hidden(self):
        return self.state() == "withdrawn"

    def on_window_close(self):
        """The window's X."""
        if self._tray_setting("close_to_tray"):
            self.hide_to_tray()
        else:
            self.on_close()

    def _on_unmap(self, event):
        """The window was minimized. (Its widgets send this event too, whenever one is hidden.)"""
        if event.widget is self and not self._tray_retry and self._tray_setting("minimize_to_tray") \
                and self.state() == "iconic":
            self.hide_to_tray()

    def hide_to_tray(self, tries=0):
        """Swap the window for a tray icon. If Windows won't take the icon (right after signing in the taskbar
        may not be ready), it's minimized normally and tried again: it must never vanish without an icon."""
        self._tray_retry = None
        if self.tray is None:
            self.tray = tray.TrayIcon(os.path.join(ASSETS, "icon.ico"), self._tray_menu,
                                      lambda key: self.emit(f"tray_{key}"))
        if self.tray.show(self._tray_tip()):
            self.withdraw()
            if not self.settings.get("tray_tip_shown"):
                self.settings["tray_tip_shown"] = True
                save_json(SETTINGS_FILE, self.settings)
                self.tray.notify("Twitch Drop Miner is still running",
                                 "It keeps going here in the tray. Click the icon to open it, or right-click it to "
                                 "stop mining or quit.")
            return
        if tries < self.TRAY_RETRIES:
            self._tray_retry = self.after(self.TRAY_RETRY_MS, self._retry_tray, tries + 1)
        if self.state() != "iconic":
            self.iconify()

    def _retry_tray(self, tries):
        self._tray_retry = None
        if self.state() == "iconic":  # else the user has opened it since
            self.hide_to_tray(tries)

    def show_window(self):
        """Open the window from the tray (or the taskbar) as it was, and bring it to the front."""
        self.deiconify()
        self.lift()
        self.focus_force()
        if self.tray:
            self.tray.hide()
        notices, self._notices = self._notices, []
        for title, text in notices:
            self.after(300, lambda t=title, m=text: messagebox.showwarning(t, m))

    def _unhide(self):
        """A dialog is about to open that needs an answer: it must not wait behind a hidden window."""
        if self.hidden():
            self.show_window()

    def _notice(self, title, text):
        """Tell the user something they didn't ask for: now, or if the window is hidden as a notification
        (a dialog could go unnoticed) and again when they open it."""
        if self.hidden() and self.tray:
            self._notices.append((title, text))
            self.tray.notify(title, text)
        else:
            messagebox.showwarning(title, text)

    def _tray_menu(self):
        return [("open", "Open Twitch Drop Miner"), ("toggle", "Stop mining" if self.mining else "Start mining"),
                None, ("quit", "Quit")]

    def _tray_tip(self):
        """What's going on, within the 127 characters Windows shows when pointing at the icon."""
        lines = ["Twitch Drop Miner"]
        blocked = [info for s in self.sessions for info in (s.last.get("blocked") or (None,)) if info]
        if blocked:
            slower = all(isinstance(b, dict) and b.get("partial") for b in blocked)
            lines.append("Drops are progressing slower" if slower else "Watch time isn't reaching Twitch!")
        busy = [s for s in self.sessions if s.miner]
        if not busy:
            lines.append(self.mining_summary_var.get())
        room = (127 - sum(len(line) + 1 for line in lines)) // max(1, len(busy)) - 1
        for s in busy:
            who = f"{s.name}: " if len(self.sessions) > 1 else ""
            info = (s.last.get("progress") or (None,))[0]
            drop = info and info.get("drop")
            name, end = (drop["name"], f" {drop['cur']}/{drop['req']} min") if drop else (s.status or "Mining", "")
            fits = max(0, room - len(who) - len(end))
            lines.append(who + (name if len(name) <= fits else name[:max(0, fits - 3)] + "...") + end)
        return "\n".join(lines)

    def _update_tray(self):
        if self.tray and self.tray.visible:
            self.tray.set_tip(self._tray_tip())

    def _ui_tray_open(self):
        self.show_window()

    def _ui_tray_toggle(self):
        self.on_start_stop()

    def _ui_tray_quit(self):
        self.on_close()

    # ======================================================================
    # Misc
    # ======================================================================
    def _open_channel(self, _event=None):
        if self.watch_login:
            webbrowser.open(f"{CLIENT_URL}/{self.watch_login}")

    def _open_tree_channel(self, _event=None):
        login = self.chan_tree.focus()
        if login:
            webbrowser.open(f"{CLIENT_URL}/{login}")

    def on_close(self):
        self.login_cancel.set()
        self.closing.set()
        self._file_log("Closed")
        for s in self.sessions:
            self._stop_session(s)
        if self.tray:
            self.tray.close()
        self.destroy()


if __name__ == "__main__":
    if already_running():
        focus_existing_window()
        sys.exit(0)
    App(autostart="--autostart" in sys.argv, args=sys.argv[1:]).mainloop()
