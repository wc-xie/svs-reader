#!/usr/bin/env python3
"""SVS Pathology Slide Extractor - GUI front-end for svs_reader.extractor"""

import os
import sys
import queue
import threading
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

# ---------------------------------------------------------------------------
# Import backend
# ---------------------------------------------------------------------------
try:
    from svs_reader import extractor as svse
    _EXTRACTOR_OK  = True
    _EXTRACTOR_ERR = ""
except ImportError as _e:
    _EXTRACTOR_OK  = False
    _EXTRACTOR_ERR = str(_e)


# ---------------------------------------------------------------------------
# Thread-safe stdout redirect --> tkinter log widget
# ---------------------------------------------------------------------------
class _QueueWriter:
    def __init__(self, q: queue.Queue):
        self._q = q

    def write(self, text: str):
        if text:
            self._q.put(("log", text))

    def flush(self):
        pass


# ---------------------------------------------------------------------------
# Main GUI class
# ---------------------------------------------------------------------------
class SVSExtractorGUI:

    _FORMATS = ["tiff", "png", "jpeg"]
    _BG      = "#f5f5f5"
    _ACCENT  = "#2962ff"
    _RIGHT_W = 260        # fixed width of the options panel (96-DPI baseline)

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("SVS Pathology Slide Extractor")
        self.root.configure(bg=self._BG)

        # ---- DPI / scale factor ----------------------------------------
        # Baseline: 96 DPI (Windows 100% scale).  winfo_fpixels('1i') returns
        # physical pixels per inch after DPI awareness is applied in main().
        try:
            dpi = self.root.winfo_fpixels("1i")
        except Exception:
            dpi = 96.0
        self._scale   = max(1.0, dpi / 96.0)
        self._RIGHT_W = round(260 * self._scale)

        # Scale window from 920x680 baseline; cap to 90% of screen.
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w  = min(round(920 * self._scale), int(sw * 0.90))
        h  = min(round(680 * self._scale), int(sh * 0.90))
        self.root.geometry(f"{w}x{h}")
        self.root.minsize(round(820 * self._scale), round(600 * self._scale))

        # State
        self._files: list = []
        self._cancel_flag = threading.Event()
        self._running = False
        self._queue: queue.Queue = queue.Queue()

        # ttk theme
        style = ttk.Style()
        for theme in ("vista", "clam", "alt", "default"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        self._build_ui()
        self._poll_queue()

    # ============================================================= DPI helper

    def _s(self, px: int) -> int:
        """Scale a pixel value from the 96-DPI baseline to the actual DPI."""
        return max(1, round(px * self._scale))

    # ================================================================ build UI

    def _build_ui(self):
        # -- Title bar -------------------------------------------------------
        header = tk.Frame(self.root, bg=self._ACCENT, height=self._s(44))
        header.pack(side="top", fill="x")
        header.pack_propagate(False)
        tk.Label(
            header,
            text="  SVS Pathology Slide Extractor",
            font=("Segoe UI", 13, "bold"),
            bg=self._ACCENT, fg="white", anchor="w",
        ).pack(side="left", padx=self._s(14), pady=self._s(8))

        # -- Bottom section (button bar, progress, log) pack from bottom up --
        self._build_button_bar()
        self._build_progress_row()
        self._build_log_panel()

        # -- Center: left (files + output dir) | right (options) ------------
        center = tk.Frame(self.root, bg=self._BG)
        center.pack(side="top", fill="both", expand=True, padx=10, pady=(8, 4))

        # Right: fixed-width wrapper (ttk.LabelFrame ignores width configure)
        right_wrap = tk.Frame(center, bg=self._BG, width=self._RIGHT_W)
        right_wrap.pack(side="right", fill="y", padx=(8, 0))
        right_wrap.pack_propagate(False)
        self._build_options_panel(right_wrap)

        # Left: expands to fill remaining space
        left = tk.Frame(center, bg=self._BG)
        left.pack(side="left", fill="both", expand=True)
        self._build_file_panel(left)
        self._build_output_panel(left)

    # ---------------------------------------------------------------- panels

    def _build_file_panel(self, parent):
        frm = ttk.LabelFrame(parent, text=" Input SVS Files ", padding=4)
        frm.pack(fill="both", expand=True, pady=(0, 6))

        lb_frm = tk.Frame(frm)
        lb_frm.pack(fill="both", expand=True)

        sb = ttk.Scrollbar(lb_frm, orient="vertical")
        self._file_lb = tk.Listbox(
            lb_frm,
            yscrollcommand=sb.set,
            selectmode="extended",
            font=("Segoe UI", 9),
            activestyle="none",
            bg="white",
            relief="flat",
            highlightthickness=1,
            highlightcolor="#c0c0c0",
        )
        sb.config(command=self._file_lb.yview)
        self._file_lb.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._file_lb.bind("<Delete>", lambda _e: self._remove_selected())

        self._file_count_var = tk.StringVar(value="No files added.")
        tk.Label(
            frm, textvariable=self._file_count_var,
            font=("Segoe UI", 8), fg="#555", bg=self._BG,
        ).pack(anchor="w", pady=(2, 0))

        btn_row = tk.Frame(frm, bg=self._BG)
        btn_row.pack(fill="x", pady=(4, 2))
        for label, cmd in [
            ("Add Files...",  self._add_files),
            ("Add Folder...", self._add_folder),
            ("Remove",        self._remove_selected),
            ("Clear All",     self._clear_files),
        ]:
            ttk.Button(btn_row, text=label, command=cmd,
                       width=13).pack(side="left", padx=(0, 4))

    def _build_output_panel(self, parent):
        frm = ttk.LabelFrame(parent, text=" Output Directory ", padding=6)
        frm.pack(fill="x", pady=(0, 6))

        row = tk.Frame(frm, bg=self._BG)
        row.pack(fill="x")
        self._out_var = tk.StringVar()
        ttk.Entry(row, textvariable=self._out_var,
                  font=("Segoe UI", 9)).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse...", command=self._browse_output,
                   width=9).pack(side="left", padx=(4, 0))

        tk.Label(
            frm,
            text="Leave blank to auto-create <slide>_extracted/ next to each SVS.",
            font=("Segoe UI", 8), fg="#666", bg=self._BG,
        ).pack(anchor="w", pady=(2, 0))

    def _build_options_panel(self, parent):
        frm = ttk.LabelFrame(parent, text=" Options ", padding=10)
        frm.pack(fill="both", expand=True)

        # Pyramid level
        sec = tk.Frame(frm, bg=self._BG)
        sec.pack(fill="x", pady=(0, 4))
        tk.Label(sec, text="Pyramid level:", font=("Segoe UI", 9),
                 bg=self._BG).pack(side="left")
        self._level_var = tk.IntVar(value=0)
        ttk.Spinbox(sec, from_=0, to=8, textvariable=self._level_var,
                    width=4, font=("Segoe UI", 9)).pack(side="left", padx=6)
        tk.Label(sec, text="(0 = full res)", font=("Segoe UI", 8),
                 fg="#666", bg=self._BG).pack(side="left")

        ttk.Separator(frm, orient="horizontal").pack(fill="x", pady=6)

        # Channel format
        sec2 = tk.Frame(frm, bg=self._BG)
        sec2.pack(fill="x", pady=(0, 4))
        tk.Label(sec2, text="Channel format:", font=("Segoe UI", 9),
                 bg=self._BG).pack(side="left")
        self._fmt_var = tk.StringVar(value="tiff")
        ttk.Combobox(
            sec2, textvariable=self._fmt_var,
            values=self._FORMATS, state="readonly",
            width=7, font=("Segoe UI", 9),
        ).pack(side="left", padx=6)

        ttk.Separator(frm, orient="horizontal").pack(fill="x", pady=6)

        # Export toggles
        self._do_channels  = tk.BooleanVar(value=True)
        self._do_metadata  = tk.BooleanVar(value=True)
        self._do_thumbnail = tk.BooleanVar(value=True)
        self._do_ome_tiff  = tk.BooleanVar(value=False)

        for var, label in [
            (self._do_channels,  "Extract individual channels"),
            (self._do_metadata,  "Save metadata JSON"),
            (self._do_thumbnail, "Save thumbnail image"),
        ]:
            ttk.Checkbutton(frm, text=label, variable=var).pack(
                anchor="w", pady=2)

        ttk.Separator(frm, orient="horizontal").pack(fill="x", pady=6)

        # OME-TIFF highlighted box
        ome_box = tk.Frame(frm, bg="#e8f0fe", bd=1, relief="groove")
        ome_box.pack(fill="x", pady=2)
        ttk.Checkbutton(
            ome_box,
            text="  Export stacked OME-TIFF",
            variable=self._do_ome_tiff,
        ).pack(anchor="w", padx=6, pady=(6, 2))
        tk.Label(
            ome_box,
            text="  All channels in one file\n"
                 "  with OME-XML + pixel size.",
            font=("Segoe UI", 8), fg="#444", bg="#e8f0fe",
            justify="left",
        ).pack(anchor="w", padx=10, pady=(0, 6))

        ttk.Separator(frm, orient="horizontal").pack(fill="x", pady=6)

        # Recursive search
        self._recursive = tk.BooleanVar(value=False)
        ttk.Checkbutton(frm, text="Recursive folder search",
                        variable=self._recursive).pack(anchor="w", pady=2)

    def _build_log_panel(self):
        frm = ttk.LabelFrame(self.root, text=" Log ", padding=4)
        frm.pack(side="bottom", fill="x", padx=10, pady=(0, 4))

        vsb = ttk.Scrollbar(frm, orient="vertical")
        self._log_txt = tk.Text(
            frm,
            height=9,
            font=("Consolas", 8),
            bg="#1e1e1e", fg="#d4d4d4",
            insertbackground="white",
            yscrollcommand=vsb.set,
            wrap="word",
            state="disabled",
        )
        vsb.config(command=self._log_txt.yview)
        self._log_txt.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self._log("Ready.  Add .svs files and click [Run Extraction].\n")

    def _build_progress_row(self):
        row = tk.Frame(self.root, bg=self._BG)
        row.pack(side="bottom", fill="x", padx=10, pady=(2, 0))

        self._progress_var = tk.DoubleVar(value=0)
        ttk.Progressbar(
            row, variable=self._progress_var, mode="determinate",
        ).pack(side="left", fill="x", expand=True)

        self._prog_label = tk.StringVar(value="")
        tk.Label(
            row, textvariable=self._prog_label,
            font=("Segoe UI", 8), fg="#555", bg=self._BG,
            width=26, anchor="w",
        ).pack(side="left", padx=(6, 0))

    def _build_button_bar(self):
        bar = tk.Frame(self.root, bg=self._BG)
        bar.pack(side="bottom", fill="x", padx=10, pady=(4, 8))

        self._run_btn = ttk.Button(
            bar, text="Run Extraction", command=self._run, width=20)
        self._run_btn.pack(side="left", padx=(0, 8))

        self._cancel_btn = ttk.Button(
            bar, text="Cancel", command=self._cancel,
            state="disabled", width=10)
        self._cancel_btn.pack(side="left")

        self._status_var = tk.StringVar(value="Idle")
        tk.Label(
            bar, textvariable=self._status_var,
            font=("Segoe UI", 9), fg="#555", bg=self._BG,
        ).pack(side="left", padx=20)

    # ============================================================== file actions

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select SVS file(s)",
            filetypes=[("SVS / TIFF files", "*.svs *.tiff *.tif"),
                       ("All files", "*.*")],
        )
        for p in paths:
            self._add_path(p)

    def _add_folder(self):
        folder = filedialog.askdirectory(title="Select folder with SVS files")
        if not folder:
            return
        pattern = "**/*.svs" if self._recursive.get() else "*.svs"
        found = sorted(Path(folder).glob(pattern))
        if not found:
            messagebox.showinfo(
                "No SVS files", f"No .svs files found in:\n{folder}")
            return
        for p in found:
            self._add_path(str(p))

    def _add_path(self, path: str):
        path = str(Path(path).resolve())
        if path not in self._files:
            self._files.append(path)
            self._file_lb.insert("end", Path(path).name)
        self._update_file_count()

    def _remove_selected(self):
        sel = list(self._file_lb.curselection())
        for idx in reversed(sel):
            self._file_lb.delete(idx)
            del self._files[idx]
        self._update_file_count()

    def _clear_files(self):
        self._file_lb.delete(0, "end")
        self._files.clear()
        self._update_file_count()

    def _update_file_count(self):
        n = len(self._files)
        self._file_count_var.set(
            f"{n} file{'s' if n != 1 else ''} queued." if n else "No files added.")

    def _browse_output(self):
        d = filedialog.askdirectory(title="Select output directory")
        if d:
            self._out_var.set(d)

    # ================================================================= run / cancel

    def _run(self):
        if not _EXTRACTOR_OK:
            messagebox.showerror(
                "Import error",
                f"Could not import svs_reader.extractor:\n{_EXTRACTOR_ERR}")
            return
        if not self._files:
            messagebox.showwarning("No files", "Please add SVS files first.")
            return

        self._cancel_flag.clear()
        self._running = True
        self._run_btn.config(state="disabled")
        self._cancel_btn.config(state="normal")
        self._progress_var.set(0)
        self._prog_label.set("")
        self._status_var.set("Running...")

        options = {
            "output_dir":    self._out_var.get().strip() or None,
            "do_channels":   self._do_channels.get(),
            "do_metadata":   self._do_metadata.get(),
            "do_thumbnail":  self._do_thumbnail.get(),
            "do_ome_tiff":   self._do_ome_tiff.get(),
            "pyramid_level": self._level_var.get(),
            "save_format":   self._fmt_var.get(),
            "verbose":       True,
        }

        threading.Thread(
            target=self._worker,
            args=(list(self._files), options),
            daemon=True,
        ).start()

    def _cancel(self):
        self._cancel_flag.set()
        self._log("\n[!] Cancel requested - waiting for current slide to finish...\n")
        self._cancel_btn.config(state="disabled")

    # ================================================================= worker thread

    def _worker(self, files: list, options: dict):
        old_stdout = sys.stdout
        sys.stdout = _QueueWriter(self._queue)
        n = len(files)
        errors = []

        try:
            for i, path in enumerate(files, start=1):
                if self._cancel_flag.is_set():
                    self._queue.put(
                        ("log", f"\n[x] Cancelled after {i-1}/{n} slides.\n"))
                    break

                self._queue.put(("progress",
                                 (i - 1, n, f"Slide {i}/{n}: {Path(path).name}")))
                try:
                    svse.process_svs(path, **options)
                except Exception as exc:
                    msg = (f"\n[ERROR] {Path(path).name}:\n"
                           f"{traceback.format_exc()}\n")
                    self._queue.put(("log", msg))
                    errors.append((path, str(exc)))

                self._queue.put(("progress",
                                 (i, n, f"Done {i}/{n}: {Path(path).name}")))

            sep = "-" * 50
            summary = f"\n{sep}\n[OK] Finished {n} slide(s)."
            if errors:
                summary += f"  {len(errors)} error(s)."
            self._queue.put(("log", summary + "\n"))

        finally:
            sys.stdout = old_stdout
            self._queue.put(("done", None))

    # ================================================================= queue poller

    def _poll_queue(self):
        try:
            while True:
                msg_type, payload = self._queue.get_nowait()

                if msg_type == "log":
                    self._log(payload)

                elif msg_type == "progress":
                    done, total, label = payload
                    pct = (done / total * 100) if total else 0
                    self._progress_var.set(pct)
                    self._prog_label.set(label)

                elif msg_type == "done":
                    self._running = False
                    self._run_btn.config(state="normal")
                    self._cancel_btn.config(state="disabled")
                    self._status_var.set("Idle")
                    self._progress_var.set(100)
                    self._prog_label.set("Complete")

        except queue.Empty:
            pass
        finally:
            self.root.after(80, self._poll_queue)

    # ================================================================= log helper

    def _log(self, text: str):
        self._log_txt.config(state="normal")
        self._log_txt.insert("end", text)
        self._log_txt.see("end")
        self._log_txt.config(state="disabled")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    # DPI awareness MUST be set before the Tk window is created so that
    # winfo_fpixels() returns the real physical DPI.
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(2)   # per-monitor DPI (Win8.1+)
    except Exception:
        try:
            from ctypes import windll
            windll.user32.SetProcessDPIAware()    # fallback (Vista+)
        except Exception:
            pass

    root = tk.Tk()

    # Synchronise tkinter's point->pixel conversion with the real screen DPI.
    try:
        dpi = root.winfo_fpixels("1i")
        root.tk.call("tk", "scaling", dpi / 72.0)
    except Exception:
        pass

    SVSExtractorGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
