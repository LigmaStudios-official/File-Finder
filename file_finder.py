# file_finder.py
# Windows file search utility (no Windows Indexer needed)
# Python 3.9+ recommended

import os
import fnmatch
import threading
import queue
import subprocess
import ctypes
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

EXCLUDE_DIR_NAMES = {
    "$Recycle.Bin",
    "System Volume Information",
    "Windows\\WinSxS",  # optional (keeps scans faster on C:)
}

RESULT_LIMIT_DEFAULT = 500


def list_logical_drives():
    """Return ['C:\\', 'D:\\', ...] on Windows."""
    drives = []
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(26):
        if bitmask & (1 << i):
            drives.append(f"{chr(65 + i)}:\\")
    return drives


def is_excluded_dir(full_path: str) -> bool:
    # Fast-ish checks to skip some common slow/protected areas
    p = full_path.rstrip("\\/")
    base = os.path.basename(p).lower()
    if base in {x.lower() for x in EXCLUDE_DIR_NAMES}:
        return True
    # Also allow substring exclusion for the WinSxS example
    lower = p.lower()
    for ex in EXCLUDE_DIR_NAMES:
        if "\\" in ex and ex.lower() in lower:
            return True
    return False


def open_in_explorer_select(path: str):
    # Explorer expects /select, with a comma right after select
    subprocess.run(["explorer", "/select,", os.path.normpath(path)], check=False)


def open_in_explorer_folder(folder: str):
    subprocess.run(["explorer", os.path.normpath(folder)], check=False)


def scan_files(root: str, query: str, mode: str, limit: int, cancel_evt: threading.Event, out_q: queue.Queue):
    """
    mode: 'exact' | 'contains'
    query may contain wildcards (* ? [) -> fnmatch on name
    """
    query = (query or "").strip()
    if not query:
        out_q.put(("done", []))
        return

    root = os.path.abspath(root)
    wildcard = any(ch in query for ch in "*?[")
    q_lower = query.lower()

    results = []
    scanned_dirs = 0
    scanned_files = 0

    # os.walk with topdown so we can prune dirs
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        if cancel_evt.is_set():
            out_q.put(("cancelled", results))
            return

        scanned_dirs += 1

        # prune excluded dirs + hidden/protected common folders
        pruned = []
        for d in dirnames:
            full = os.path.join(dirpath, d)
            if is_excluded_dir(full):
                continue
            pruned.append(d)
        dirnames[:] = pruned

        # status update occasionally
        if scanned_dirs % 50 == 0:
            out_q.put(("status", f"Scanning: {dirpath}  |  Dirs: {scanned_dirs:,}  Files: {scanned_files:,}  Matches: {len(results):,}"))

        for name in filenames:
            if cancel_evt.is_set():
                out_q.put(("cancelled", results))
                return

            scanned_files += 1

            name_l = name.lower()
            match = False
            if wildcard:
                match = fnmatch.fnmatch(name, query) or fnmatch.fnmatch(name_l, q_lower)
            else:
                if mode == "exact":
                    match = (name_l == q_lower)
                else:  # contains
                    match = (q_lower in name_l)

            if match:
                full_path = os.path.join(dirpath, name)
                results.append(full_path)
                out_q.put(("match", full_path))

                if len(results) >= limit:
                    out_q.put(("status", f"Result limit reached ({limit}). Refine your search to find more."))
                    out_q.put(("done", results))
                    return

    out_q.put(("done", results))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("File Finder (No Indexer)")
        self.geometry("900x520")
        self.minsize(860, 480)

        self.msg_q = queue.Queue()
        self.cancel_evt = threading.Event()
        self.worker = None

        self.drive_var = tk.StringVar()
        self.query_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="exact")
        self.limit_var = tk.IntVar(value=RESULT_LIMIT_DEFAULT)

        self.status_var = tk.StringVar(value="Choose a drive, enter a filename (or wildcard), then Search.")
        self.selected_path_var = tk.StringVar(value="")

        self._build_ui()
        self._load_drives()
        self.after(50, self._poll_queue)

    def _build_ui(self):
        pad = {"padx": 10, "pady": 8}

        top = ttk.Frame(self)
        top.pack(fill="x", **pad)

        ttk.Label(top, text="Drive:").grid(row=0, column=0, sticky="w")
        self.drive_cb = ttk.Combobox(top, textvariable=self.drive_var, width=10, state="readonly")
        self.drive_cb.grid(row=0, column=1, sticky="w", padx=(6, 16))

        ttk.Label(top, text="Filename / pattern:").grid(row=0, column=2, sticky="w")
        self.query_entry = ttk.Entry(top, textvariable=self.query_var, width=40)
        self.query_entry.grid(row=0, column=3, sticky="we", padx=(6, 16))
        top.columnconfigure(3, weight=1)

        ttk.Label(top, text="Mode:").grid(row=0, column=4, sticky="w")
        mode_frame = ttk.Frame(top)
        mode_frame.grid(row=0, column=5, sticky="w", padx=(6, 16))
        ttk.Radiobutton(mode_frame, text="Exact", value="exact", variable=self.mode_var).pack(side="left")
        ttk.Radiobutton(mode_frame, text="Contains", value="contains", variable=self.mode_var).pack(side="left", padx=(10, 0))

        ttk.Label(top, text="Limit:").grid(row=0, column=6, sticky="w")
        self.limit_spin = ttk.Spinbox(top, from_=10, to=10000, textvariable=self.limit_var, width=7)
        self.limit_spin.grid(row=0, column=7, sticky="w", padx=(6, 16))

        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill="x", **pad)

        self.search_btn = ttk.Button(btn_frame, text="Search", command=self.on_search)
        self.search_btn.pack(side="left")

        self.cancel_btn = ttk.Button(btn_frame, text="Cancel", command=self.on_cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=(10, 0))

        ttk.Label(btn_frame, textvariable=self.status_var).pack(side="left", padx=(14, 0))

        mid = ttk.Frame(self)
        mid.pack(fill="both", expand=True, **pad)

        ttk.Label(mid, text="Matches:").pack(anchor="w")
        self.results_list = tk.Listbox(mid, height=14)
        self.results_list.pack(fill="both", expand=True, padx=(0, 0), pady=(6, 0))
        self.results_list.bind("<<ListboxSelect>>", self.on_select)

        bottom = ttk.Frame(self)
        bottom.pack(fill="x", **pad)

        ttk.Label(bottom, text="Selected:").grid(row=0, column=0, sticky="w")
        sel = ttk.Entry(bottom, textvariable=self.selected_path_var, state="readonly")
        sel.grid(row=0, column=1, sticky="we", padx=(6, 10))
        bottom.columnconfigure(1, weight=1)

        self.open_folder_btn = ttk.Button(bottom, text="Open folder", command=self.on_open_folder, state="disabled")
        self.open_folder_btn.grid(row=0, column=2, padx=(0, 8))

        self.open_select_btn = ttk.Button(bottom, text="Show in Explorer", command=self.on_show_in_explorer, state="disabled")
        self.open_select_btn.grid(row=0, column=3, padx=(0, 8))

        self.copy_dir_btn = ttk.Button(bottom, text="Copy directory", command=self.on_copy_directory, state="disabled")
        self.copy_dir_btn.grid(row=0, column=4, padx=(0, 8))

        self.copy_path_btn = ttk.Button(bottom, text="Copy full path", command=self.on_copy_full_path, state="disabled")
        self.copy_path_btn.grid(row=0, column=5)

        # Enter key triggers search
        self.bind("<Return>", lambda _e: self.on_search())

    def _load_drives(self):
        drives = list_logical_drives()
        if not drives:
            self.drive_cb["values"] = []
            self.drive_var.set("")
            self.status_var.set("No drives found.")
            return
        self.drive_cb["values"] = drives
        self.drive_var.set(drives[0])

    def _set_search_state(self, searching: bool):
        self.search_btn.config(state="disabled" if searching else "normal")
        self.cancel_btn.config(state="normal" if searching else "disabled")
        self.drive_cb.config(state="disabled" if searching else "readonly")
        self.query_entry.config(state="disabled" if searching else "normal")
        self.limit_spin.config(state="disabled" if searching else "normal")

    def on_search(self):
        if self.worker and self.worker.is_alive():
            return

        drive = (self.drive_var.get() or "").strip()
        query = (self.query_var.get() or "").strip()
        if not drive or not os.path.exists(drive):
            messagebox.showerror("Drive", "Select a valid drive.")
            return
        if not query:
            messagebox.showerror("Search", "Enter a filename (e.g., myfile.txt) or a pattern (e.g., *.png).")
            return

        self.results_list.delete(0, tk.END)
        self.selected_path_var.set("")
        self._enable_actions(False)

        self.cancel_evt.clear()
        self._set_search_state(True)
        self.status_var.set(f"Starting scan in {drive} ...")

        mode = self.mode_var.get()
        limit = int(self.limit_var.get())

        self.worker = threading.Thread(
            target=scan_files,
            args=(drive, query, mode, limit, self.cancel_evt, self.msg_q),
            daemon=True,
        )
        self.worker.start()

    def on_cancel(self):
        if self.worker and self.worker.is_alive():
            self.cancel_evt.set()
            self.status_var.set("Cancelling...")

    def _poll_queue(self):
        try:
            while True:
                msg_type, payload = self.msg_q.get_nowait()
                if msg_type == "status":
                    self.status_var.set(payload)
                elif msg_type == "match":
                    self.results_list.insert(tk.END, payload)
                elif msg_type == "cancelled":
                    self.status_var.set(f"Cancelled. Matches found: {len(payload):,}")
                    self._set_search_state(False)
                elif msg_type == "done":
                    self.status_var.set(f"Done. Matches found: {len(payload):,}")
                    self._set_search_state(False)
        except queue.Empty:
            pass

        self.after(80, self._poll_queue)

    def on_select(self, _evt=None):
        sel = self.results_list.curselection()
        if not sel:
            self.selected_path_var.set("")
            self._enable_actions(False)
            return
        path = self.results_list.get(sel[0])
        self.selected_path_var.set(path)
        self._enable_actions(True)

    def _enable_actions(self, enabled: bool):
        state = "normal" if enabled else "disabled"
        self.open_folder_btn.config(state=state)
        self.open_select_btn.config(state=state)
        self.copy_dir_btn.config(state=state)
        self.copy_path_btn.config(state=state)

    def _clipboard_set(self, text: str):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update()  # keep after close in some cases

    def on_open_folder(self):
        path = self.selected_path_var.get().strip()
        if not path:
            return
        folder = str(Path(path).parent)
        open_in_explorer_folder(folder)

    def on_show_in_explorer(self):
        path = self.selected_path_var.get().strip()
        if not path:
            return
        open_in_explorer_select(path)

    def on_copy_directory(self):
        path = self.selected_path_var.get().strip()
        if not path:
            return
        folder = str(Path(path).parent)
        self._clipboard_set(folder)
        self.status_var.set("Directory copied to clipboard.")

    def on_copy_full_path(self):
        path = self.selected_path_var.get().strip()
        if not path:
            return
        self._clipboard_set(path)
        self.status_var.set("Full path copied to clipboard.")


if __name__ == "__main__":
    # On some Windows setups, ttk looks better with this:
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    app = App()
    app.mainloop()
