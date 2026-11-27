"""
ClipHunter - auto highlights for your gameplay.
Start it with Start ClipHunter.bat (or: python app.py [video file])
"""
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageOps

import engine as E

HERE = Path(__file__).resolve().parent
SETTINGS = E.HOME / "settings.json"

BG, PANEL, CARD, CHIP, BORDER = "#070a12", "#0b111f", "#111a2e", "#1a2540", "#22305a"
CYAN, MAGENTA, GOLD = "#22e1ff", "#ff3df2", "#ffc53d"
TEXT, MUTED, OK, BAD = "#e8f0ff", "#7f8db0", "#3dffa2", "#ff5470"

MODES = {"MLBB Smart": "mlbb", "Any Game": "any"}
MODE_HINT = {"MLBB Smart": "Reads kill banners and your kill count on screen. Made for Mobile Legends.",
             "Any Game": "Finds loud, busy moments. Works for any game, but is less precise."}
FORMATS = {"Shorts": "vertical", "Landscape": "original", "Crop": "crop"}
FORMAT_HINT = {"Shorts": "9:16 for Shorts, Reels and TikTok. Whole screen kept on a blurred background.",
               "Landscape": "Keeps the original wide shape. Best for YouTube.",
               "Crop": "9:16 that fills the phone screen, but the sides are cut off."}
DEFAULTS = dict(mode="MLBB Smart", fmt="Shorts", n=10, lead=10, tail=4, reel=False,
                outdir=str(Path.home() / "Videos" / "ClipHunter"), ai=False, model="")


def _load_head_font():
    try:
        if ctk.FontManager.load_font(str(HERE / "assets" / "Orbitron.ttf")):
            return "Orbitron"
    except Exception:
        pass
    return "Segoe UI" if os.name == "nt" else None


HEAD = _load_head_font()
BODY = "Segoe UI" if os.name == "nt" else None


def F(size=13, bold=False, head=False):
    return ctk.CTkFont(family=HEAD if head else BODY, size=size, weight="bold" if bold else "normal")


def open_file(path):
    try:
        if os.name == "nt":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


class App(ctk.CTk):
    def __init__(self, video=None):
        super().__init__(fg_color=BG)
        ctk.set_appearance_mode("dark")
        self.title("ClipHunter")
        w, h = min(1220, self.winfo_screenwidth() - 40), min(800, self.winfo_screenheight() - 90)
        self.geometry(f"{w}x{h}")
        self.minsize(min(1060, w), min(660, h))
        self.q = queue.Queue()
        self.video = self.info = self.analysis = None
        self.clips, self.cards, self.keep = [], [], []
        self.stop = threading.Event()
        self.scanning = self.exporting = False
        self.token = 0
        self.vid_key = ""
        self.out_folder = None
        self._debounce = None
        self.cfg = dict(DEFAULTS)
        try:
            self.cfg.update(json.loads(SETTINGS.read_text(encoding="utf-8")))
        except Exception:
            pass
        self.placeholder = Image.new("RGB", (384, 216), "#0b1020")

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar()
        self._build_main()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Control-o>", lambda e: self.browse())
        self.after(100, self._poll)
        if not E.have_ffmpeg():
            self._status("FFmpeg was not found. Open Command Prompt and run: winget install Gyan.FFmpeg", BAD)
            self.find_btn.configure(state="disabled")
        self.refresh_models()
        if video:
            self.after(300, lambda: self.load_video(video))

    # ------------------------------------------------------------------ layout
    def _cap(self, parent, text):
        ctk.CTkLabel(parent, text=text, font=F(10, True, True), text_color=MUTED, anchor="w").pack(
            fill="x", pady=(22, 6))

    def _slider(self, parent, text, lo, hi, key, unit=""):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=(8, 0))
        top = ctk.CTkFrame(row, fg_color="transparent")
        top.pack(fill="x")
        ctk.CTkLabel(top, text=text, text_color=TEXT, font=F(12)).pack(side="left")
        val = ctk.CTkLabel(top, text="", text_color=CYAN, font=F(12, True))
        val.pack(side="right")
        var = ctk.IntVar(value=int(self.cfg[key]))

        def changed(v):
            val.configure(text=f"{int(float(v))}{unit}")
            self._on_setting()

        ctk.CTkSlider(row, from_=lo, to=hi, number_of_steps=hi - lo, variable=var, command=changed,
                      button_color=CYAN, button_hover_color=GOLD, progress_color=CYAN,
                      fg_color=CHIP).pack(fill="x", pady=(4, 0))
        val.configure(text=f"{var.get()}{unit}")
        return var

    def _segment(self, parent, values, current, command):
        seg = ctk.CTkSegmentedButton(parent, values=values, command=command, font=F(12, True), height=34,
                                     fg_color=CHIP, selected_color=CYAN, selected_hover_color=CYAN,
                                     unselected_color=CHIP, unselected_hover_color=BORDER,
                                     text_color=TEXT)
        seg.set(current)
        seg.pack(fill="x")
        return seg

    def _build_sidebar(self):
        scroll = ctk.CTkScrollableFrame(self, width=300, fg_color=PANEL, corner_radius=0,
                                        scrollbar_button_color=CHIP, scrollbar_button_hover_color=BORDER)
        scroll.grid(row=0, column=0, sticky="nsew")
        side = ctk.CTkFrame(scroll, fg_color="transparent")
        side.pack(fill="both", expand=True, padx=(18, 10))
        logo = ctk.CTkFrame(side, fg_color="transparent")
        logo.pack(fill="x", pady=(14, 0))
        ctk.CTkLabel(logo, text="CLIP", font=F(28, True, True), text_color=CYAN).pack(side="left")
        ctk.CTkLabel(logo, text="HUNTER", font=F(28, True, True), text_color=MAGENTA).pack(side="left")
        ctk.CTkLabel(side, text="Auto highlights for your gameplay", font=F(12), text_color=MUTED,
                     anchor="w").pack(fill="x", pady=(2, 0))

        self._cap(side, "HOW TO FIND MOMENTS")
        self.mode_seg = self._segment(side, list(MODES), self.cfg["mode"], self._on_mode)
        self.mode_hint = ctk.CTkLabel(side, text=MODE_HINT[self.cfg["mode"]], font=F(11), text_color=MUTED,
                                      wraplength=250, justify="left", anchor="w")
        self.mode_hint.pack(fill="x", pady=(6, 0))

        self._cap(side, "CLIPS")
        self.n_var = self._slider(side, "How many clips", 3, 20, "n")
        self.lead_var = self._slider(side, "Lead-in before action", 4, 20, "lead", "s")
        self.tail_var = self._slider(side, "Extra time after", 2, 10, "tail", "s")

        self._cap(side, "EXPORT STYLE")
        self.fmt_seg = self._segment(side, list(FORMATS), self.cfg["fmt"], self._on_fmt)
        self.fmt_hint = ctk.CTkLabel(side, text=FORMAT_HINT[self.cfg["fmt"]], font=F(11), text_color=MUTED,
                                     wraplength=250, justify="left", anchor="w")
        self.fmt_hint.pack(fill="x", pady=(6, 8))
        self.reel_var = ctk.BooleanVar(value=bool(self.cfg["reel"]))
        ctk.CTkSwitch(side, text="Also join clips into one reel", variable=self.reel_var, font=F(12),
                      text_color=TEXT, progress_color=MAGENTA, button_color=TEXT,
                      button_hover_color=GOLD).pack(fill="x", pady=(4, 8))
        ctk.CTkLabel(side, text="Save to", font=F(11), text_color=MUTED, anchor="w").pack(fill="x")
        out_row = ctk.CTkFrame(side, fg_color="transparent")
        out_row.pack(fill="x", pady=(2, 0))
        self.out_label = ctk.CTkLabel(out_row, text=self._short(self.cfg["outdir"]), font=F(12), text_color=TEXT,
                                      anchor="w")
        self.out_label.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(out_row, text="Change", width=64, height=28, font=F(12), fg_color=CHIP, hover_color=BORDER,
                      text_color=TEXT, command=self.pick_outdir).pack(side="right")

        self._cap(side, "AI CAPTIONS  (OLLAMA)")
        ai_row = ctk.CTkFrame(side, fg_color="transparent")
        ai_row.pack(fill="x")
        self.ai_var = ctk.BooleanVar(value=bool(self.cfg["ai"]))
        ctk.CTkSwitch(ai_row, text="Titles and hashtags", variable=self.ai_var, font=F(12), text_color=TEXT,
                      progress_color=MAGENTA, button_color=TEXT, button_hover_color=GOLD,
                      command=self._on_ai_toggle).pack(side="left")
        ctk.CTkButton(ai_row, text="↻", width=30, height=28, font=F(14, True), fg_color=CHIP, hover_color=BORDER,
                      text_color=CYAN, command=self.refresh_models).pack(side="right")
        self.model_var = ctk.StringVar(value=self.cfg["model"] or "(no model)")
        self.model_menu = ctk.CTkOptionMenu(side, values=["(no model)"], variable=self.model_var, font=F(12),
                                            fg_color=CHIP, button_color=BORDER, button_hover_color=CYAN,
                                            dropdown_fg_color=CARD, dropdown_hover_color=BORDER,
                                            dropdown_text_color=TEXT, text_color=TEXT)
        self.model_menu.pack(fill="x", pady=(8, 0))
        self.ai_hint = ctk.CTkLabel(side, text="", font=F(11), text_color=MUTED, wraplength=250,
                                    justify="left", anchor="w")
        self.ai_hint.pack(fill="x", pady=(6, 14))

    def _build_main(self):
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=22, pady=18)
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(3, weight=1)

        # 1 · video card
        head = ctk.CTkFrame(main, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
        head.grid(row=0, column=0, sticky="ew")
        head.grid_columnconfigure(0, weight=1)
        left = ctk.CTkFrame(head, fg_color="transparent")
        left.grid(row=0, column=0, sticky="w", padx=22, pady=18)
        ctk.CTkLabel(left, text="STEP 1  ·  YOUR VIDEO", font=F(10, True, True), text_color=MUTED,
                     anchor="w").pack(fill="x")
        self.name_label = ctk.CTkLabel(left, text="No video chosen yet", font=F(20, True, True), text_color=TEXT,
                                       anchor="w")
        self.name_label.pack(fill="x", pady=(4, 0))
        self.meta_label = ctk.CTkLabel(left, text="Pick the gameplay recording you want highlights from.",
                                       font=F(12), text_color=MUTED, anchor="w")
        self.meta_label.pack(fill="x", pady=(2, 0))
        btns = ctk.CTkFrame(head, fg_color="transparent")
        btns.grid(row=0, column=1, padx=22, pady=18)
        ctk.CTkButton(btns, text="Browse…", width=110, height=44, font=F(13, True), corner_radius=12,
                      fg_color="transparent", border_width=2, border_color=CYAN, text_color=CYAN,
                      hover_color=CHIP, command=self.browse).pack(side="left", padx=(0, 10))
        ctk.CTkButton(btns, text="Rescan", width=84, height=44, font=F(13), corner_radius=12, fg_color=CHIP,
                      hover_color=BORDER, text_color=TEXT,
                      command=lambda: None if self.scanning else self.start_scan(force=True)).pack(
            side="left", padx=(0, 10))
        self.find_btn = ctk.CTkButton(btns, text="Find highlights", width=170, height=44, font=F(14, True, True),
                                      corner_radius=12, fg_color=CYAN, hover_color=GOLD, text_color="#04101a",
                                      command=self.toggle_scan)
        self.find_btn.pack(side="left")

        # 2 · progress card
        prog = ctk.CTkFrame(main, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
        prog.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        prog.grid_columnconfigure(0, weight=1)
        self.bar = ctk.CTkProgressBar(prog, height=8, progress_color=CYAN, fg_color=CHIP)
        self.bar.set(0)
        self.bar.grid(row=0, column=0, sticky="ew", padx=22, pady=(18, 8))
        self.status = ctk.CTkLabel(prog, text="Ready when you are.", font=F(13), text_color=TEXT, anchor="w")
        self.status.grid(row=1, column=0, sticky="ew", padx=22)
        self.feed = ctk.CTkTextbox(prog, height=58, fg_color=BG, corner_radius=10, font=F(12), text_color=MUTED,
                                   border_width=0, activate_scrollbars=True)
        self.feed.grid(row=2, column=0, sticky="ew", padx=22, pady=(10, 18))
        for tag, col in (("gold", GOLD), ("cyan", CYAN), ("muted", MUTED)):
            self.feed.tag_config(tag, foreground=col)
        self.feed.configure(state="disabled")

        # 3 · results
        rh = ctk.CTkFrame(main, fg_color="transparent")
        rh.grid(row=2, column=0, sticky="ew", pady=(18, 4))
        ctk.CTkLabel(rh, text="STEP 2  ·  PICK YOUR BEST CLIPS", font=F(10, True, True), text_color=MUTED).pack(
            side="left")
        for text, val in (("None", False), ("All", True)):
            ctk.CTkButton(rh, text=text, width=48, height=24, font=F(11), fg_color=CHIP, hover_color=BORDER,
                          text_color=TEXT, command=lambda v=val: self.select_all(v)).pack(side="right", padx=(6, 0))
        ctk.CTkLabel(rh, text="Select", font=F(11), text_color=MUTED).pack(side="right", padx=(0, 4))
        self.list = ctk.CTkScrollableFrame(main, fg_color="transparent", scrollbar_button_color=CHIP,
                                           scrollbar_button_hover_color=BORDER)
        self.list.grid(row=3, column=0, sticky="nsew")
        self.list.grid_columnconfigure(0, weight=1)
        self._empty("No highlights yet. Choose a video and press Find highlights.")

        # 4 · export bar
        bottom = ctk.CTkFrame(main, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
        bottom.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        bottom.grid_columnconfigure(0, weight=1)
        self.count_label = ctk.CTkLabel(bottom, text="Nothing selected", font=F(13), text_color=TEXT, anchor="w")
        self.count_label.grid(row=0, column=0, sticky="w", padx=22, pady=(14, 0))
        self.export_bar = ctk.CTkProgressBar(bottom, height=6, progress_color=MAGENTA, fg_color=CHIP)
        self.export_bar.set(0)
        self.export_bar.grid(row=1, column=0, sticky="ew", padx=22, pady=(8, 14))
        acts = ctk.CTkFrame(bottom, fg_color="transparent")
        acts.grid(row=0, column=1, rowspan=2, padx=22, pady=14)
        self.folder_btn = ctk.CTkButton(acts, text="Open folder", width=110, height=40, font=F(12, True),
                                        corner_radius=12, fg_color=CHIP, hover_color=BORDER, text_color=TEXT,
                                        state="disabled", command=lambda: open_file(self.out_folder))
        self.folder_btn.pack(side="left", padx=(0, 8))
        self.ai_btn = ctk.CTkButton(acts, text="Write captions", width=140, height=40, font=F(12, True),
                                    corner_radius=12, fg_color="transparent", border_width=2,
                                    border_color=MAGENTA, text_color=MAGENTA, hover_color=CHIP,
                                    command=self.generate_captions)
        self.ai_btn.pack(side="left", padx=(0, 8))
        self.export_btn = ctk.CTkButton(acts, text="Export clips", width=160, height=40, font=F(13, True, True),
                                        corner_radius=12, fg_color=MAGENTA, hover_color=GOLD,
                                        text_color="#12020f", state="disabled", command=self.export_selected)
        self.export_btn.pack(side="left")
        self._sync_ai()

    # ------------------------------------------------------------------ small helpers
    @staticmethod
    def _short(path, n=30):
        p = str(path)
        return p if len(p) <= n else "…" + p[-(n - 1):]

    def _status(self, text, color=TEXT):
        self.status.configure(text=text, text_color=color)

    def _feed_line(self, text, tag="muted"):
        self.feed.configure(state="normal")
        self.feed.insert("end", text + "\n", tag)
        self.feed.see("end")
        self.feed.configure(state="disabled")

    def _feed_clear(self):
        self.feed.configure(state="normal")
        self.feed.delete("1.0", "end")
        self.feed.configure(state="disabled")

    def _empty(self, text):
        for w in self.list.winfo_children():
            w.destroy()
        ctk.CTkLabel(self.list, text=text, font=F(14), text_color=MUTED, wraplength=600).grid(
            row=0, column=0, pady=70)

    def _save_cfg(self):
        self.cfg.update(mode=self.mode_seg.get(), fmt=self.fmt_seg.get(), n=self.n_var.get(),
                        lead=self.lead_var.get(), tail=self.tail_var.get(), reel=self.reel_var.get(),
                        ai=self.ai_var.get(), model=self.model_var.get())
        try:
            E.HOME.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps(self.cfg), encoding="utf-8")
        except Exception:
            pass

    def _close(self):
        self.stop.set()
        self._save_cfg()
        self.destroy()

    # ------------------------------------------------------------------ settings callbacks
    def _on_mode(self, value):
        self.mode_hint.configure(text=MODE_HINT[value])
        if self.scanning:
            return
        self.analysis, self.clips = None, []
        self._empty("Press Find highlights to scan with this mode.")
        self._update_count()

    def _on_fmt(self, value):
        self.fmt_hint.configure(text=FORMAT_HINT[value])

    def _on_setting(self):
        if self._debounce:
            self.after_cancel(self._debounce)
        self._debounce = self.after(250, self.refresh_clips)

    def pick_outdir(self):
        d = filedialog.askdirectory(initialdir=self.cfg["outdir"])
        if d:
            self.cfg["outdir"] = d
            self.out_label.configure(text=self._short(d))

    # ------------------------------------------------------------------ video + scan
    def browse(self):
        p = filedialog.askopenfilename(title="Choose your gameplay video",
                                       filetypes=[("Videos", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v"),
                                                  ("All files", "*.*")])
        if p:
            self.load_video(p)

    def load_video(self, path):
        path = Path(path)
        try:
            info = E.probe(path)
        except Exception as e:
            self._status(str(e), BAD)
            return
        self.video, self.info = path, info
        self.vid_key = hashlib.md5(f"{path.resolve()}{path.stat().st_size}".encode()).hexdigest()[:10]
        self.analysis, self.clips = None, []
        self.token += 1
        size = path.stat().st_size / 1e9
        self.name_label.configure(text=path.name if len(path.name) < 38 else path.name[:35] + "…")
        self.meta_label.configure(
            text=f"{E.mmss(info['duration'])} long   ·   {info['w']}×{info['h']}   ·   {size:.2f} GB")
        self.bar.set(0)
        self._feed_clear()
        self._empty("Ready. Press Find highlights.")
        self._update_count()
        self._status("Video loaded. Press Find highlights.", TEXT)

    def toggle_scan(self):
        if self.scanning:
            self.stop.set()
            self.find_btn.configure(text="Stopping…", state="disabled")
            return
        self.start_scan()

    def start_scan(self, force=False):
        if not self.video:
            self.browse()
            if not self.video:
                return
        self.stop.clear()
        self.scanning = True
        self.token += 1
        self.live_count = 0
        self.find_btn.configure(text="Stop", fg_color=BAD, hover_color=BAD, text_color="#1a0208")
        self._feed_clear()
        self._empty("Scanning your video…")
        self.bar.set(0)
        self._status("Starting…", TEXT)
        mode = MODES[self.mode_seg.get()]
        threading.Thread(target=self._scan_worker, args=(self.video, self.info, mode, force), daemon=True).start()

    def _scan_worker(self, video, info, mode, force):
        try:
            if not force:
                an = E.load_cache(video, mode)
                if an:
                    self.q.put(("scan_done", an, False, True))
                    return

            def prog(t, dur, new):
                self.q.put(("progress", t, dur, new))

            if mode == "mlbb":
                events = E.scan_mlbb(video, info, progress=prog, stop=self.stop)
                an = E.Analysis("mlbb", info["duration"], events)
            else:
                an = E.Analysis("any", info["duration"], score=E.scan_any(video, info, progress=prog, stop=self.stop))
            self.q.put(("scan_done", an, self.stop.is_set(), False))
        except E.OcrMissing as e:
            self.q.put(("need_ocr", str(e)))
        except Exception as e:
            self.q.put(("scan_error", f"{type(e).__name__}: {e}"))

    def _end_scan(self):
        self.scanning = False
        self.find_btn.configure(text="Find highlights", state="normal", fg_color=CYAN, hover_color=GOLD,
                                text_color="#04101a")

    # ------------------------------------------------------------------ messages from worker threads
    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                try:
                    getattr(self, "_on_" + msg[0])(*msg[1:])
                except Exception:
                    traceback.print_exc()
        except queue.Empty:
            pass
        self.after(80, self._poll)

    def _on_progress(self, t, dur, new):
        self.bar.set(min(1.0, t / max(dur, 1)))
        for e in new:
            self.live_count += 1
            if e.kind == "banner":
                self._feed_line(f"{E.mmss(e.t)}   ★  {e.label}", "gold")
            elif e.kind == "my_kill":
                self._feed_line(f"{E.mmss(e.t)}   ⚔  Your kill", "cyan")
            else:
                self._feed_line(f"{E.mmss(e.t)}   •  Team kill", "muted")
        self._status(f"Scanning  {E.mmss(t)} / {E.mmss(dur)}   ·   {self.live_count} moments spotted", TEXT)

    def _on_scan_done(self, an, stopped, cached):
        self._end_scan()
        self.analysis = an
        self.bar.set(1)
        if not stopped and not cached:
            E.save_cache(self.video, an)
        if cached:
            self._feed_line("Loaded saved results for this video. Press Rescan to look again.", "muted")
        self.refresh_clips()
        if not self.clips:
            self._status("No strong moments found. Try the other mode, or lower the lead-in.", GOLD)
        else:
            self._status(f"Done. Found {len(self.clips)} highlights. Untick any you don't want, then export.", OK)

    def _on_scan_error(self, msg):
        self._end_scan()
        self._empty("Something went wrong while scanning.")
        self._status(msg, BAD)

    def _on_need_ocr(self, msg):
        self._end_scan()
        self._empty("The free text reader is needed for MLBB Smart mode.")
        if messagebox.askyesno("One-time setup",
                               "MLBB Smart mode needs a free offline text reader (about 100 MB).\n\n"
                               "Install it now? It needs internet just this once."):
            self._status("Installing the text reader… this can take a few minutes.", GOLD)
            self.find_btn.configure(state="disabled")
            threading.Thread(target=self._install_ocr, daemon=True).start()
        else:
            self._status("Not installed. You can still use Any Game mode.", MUTED)

    def _install_ocr(self):
        r = subprocess.run([sys.executable, "-m", "pip", "install", "rapidocr-onnxruntime"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=E.NOWIN)
        self.q.put(("ocr_installed", r.returncode == 0, r.stdout.decode(errors="ignore")[-400:]))

    def _on_ocr_installed(self, ok, tail):
        self.find_btn.configure(state="normal")
        if ok:
            self._status("Text reader installed. Starting the scan…", OK)
            self.start_scan()
        else:
            self._status("Install failed. Open Command Prompt and run: pip install rapidocr-onnxruntime", BAD)
            self._feed_line(tail, "muted")

    # ------------------------------------------------------------------ results list
    def refresh_clips(self):
        if not self.analysis:
            return
        self.token += 1
        self.clips = E.make_clips(self.analysis, n=self.n_var.get(), lead=self.lead_var.get(),
                                  tail=self.tail_var.get())
        self._render_cards()

    def _render_cards(self):
        for w in self.list.winfo_children():
            w.destroy()
        self.cards, self.keep = [], []
        if not self.clips:
            self._empty("No strong moments found in this video.")
            self._update_count()
            return
        top = max(c.score for c in self.clips) or 1
        for i, c in enumerate(self.clips):
            self.cards.append(self._card(i, c, top))
        self._update_count()
        threading.Thread(target=self._thumb_worker, args=(self.video, list(self.clips), self.token),
                         daemon=True).start()

    def _card(self, i, c, top):
        card = ctk.CTkFrame(self.list, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        card.grid(row=i, column=0, sticky="ew", padx=4, pady=6)
        card.grid_columnconfigure(1, weight=1)
        img = ctk.CTkImage(light_image=self.placeholder, dark_image=self.placeholder, size=(192, 108))
        thumb = ctk.CTkLabel(card, text="", image=img, width=192, height=108)
        thumb.grid(row=0, column=0, padx=14, pady=14)

        info = ctk.CTkFrame(card, fg_color="transparent")
        info.grid(row=0, column=1, sticky="nsew", pady=14)
        ctk.CTkLabel(info, text=f"#{i + 1}   {c.title}", font=F(16, True, True),
                     text_color=GOLD if i == 0 else CYAN, anchor="w").pack(fill="x")
        ctk.CTkLabel(info, text=f"{E.mmss(c.start)}  →  {E.mmss(c.end)}     ·     {int(c.length)} seconds",
                     font=F(12), text_color=MUTED, anchor="w").pack(fill="x", pady=(2, 8))
        chips = ctk.CTkFrame(info, fg_color="transparent")
        chips.pack(fill="x")
        labels = list(c.tags)
        if c.my_kills:
            labels.append(f"⚔ {c.my_kills} your kill{'s' if c.my_kills != 1 else ''}")
        if c.team_kills:
            labels.append(f"{c.team_kills} team kills")
        for t in labels:
            ctk.CTkLabel(chips, text=f"  {t}  ", font=F(11, True), text_color=TEXT, fg_color=CHIP,
                         corner_radius=8, height=24).pack(side="left", padx=(0, 6))
        bar = ctk.CTkProgressBar(info, height=5, progress_color=MAGENTA, fg_color=CHIP)
        bar.set(max(0.05, c.score / top))
        bar.pack(fill="x", pady=(10, 0))
        cap = ctk.CTkLabel(info, text="", font=F(12), text_color=TEXT, wraplength=520, justify="left", anchor="w")
        cap.pack(fill="x", pady=(8, 0))

        act = ctk.CTkFrame(card, fg_color="transparent")
        act.grid(row=0, column=2, padx=16)
        var = ctk.BooleanVar(value=True)
        self.keep.append(var)
        ctk.CTkCheckBox(act, text="Keep", variable=var, font=F(12, True), text_color=TEXT, fg_color=MAGENTA,
                        hover_color=GOLD, border_color=BORDER, command=self._update_count).pack(pady=(0, 10))
        ctk.CTkButton(act, text="▶  Preview", width=108, height=34, font=F(12, True), corner_radius=10,
                      fg_color=CHIP, hover_color=CYAN, text_color=TEXT,
                      command=lambda k=i: self.preview(k)).pack()
        return {"thumb": thumb, "img": img, "cap": cap}

    def _thumb_worker(self, video, clips, token):
        for i, c in enumerate(clips):
            if token != self.token:
                return
            p = E.HOME / "thumbs" / f"{self.vid_key}_{int(c.peak)}.jpg"
            if E.grab_frame(video, c.peak, p):
                self.q.put(("thumb", token, i, str(p)))

    def _on_thumb(self, token, i, path):
        if token != self.token or i >= len(self.cards):
            return
        try:
            im = ImageOps.fit(Image.open(path).convert("RGB"), (384, 216))
            img = ctk.CTkImage(light_image=im, dark_image=im, size=(192, 108))
            self.cards[i]["thumb"].configure(image=img)
            self.cards[i]["img"] = img
        except Exception:
            pass

    def select_all(self, value):
        for v in self.keep:
            v.set(value)
        self._update_count()

    def _update_count(self):
        n = sum(v.get() for v in self.keep)
        total = len(self.keep)
        self.count_label.configure(text=f"{n} of {total} clips selected" if total else "Nothing to export yet")
        self.export_btn.configure(text=f"Export {n} clip{'s' if n != 1 else ''}" if n else "Export clips",
                                  state="normal" if n and not self.exporting else "disabled")
        self._sync_ai()

    def preview(self, i):
        c = self.clips[i]
        self._status(f"Making a quick preview of clip #{i + 1}…", GOLD)

        def work():
            out = E.HOME / "preview" / f"{self.vid_key}_{i}_{int(c.start)}.mp4"
            out.parent.mkdir(parents=True, exist_ok=True)
            ok = out.exists() or E.make_preview(self.video, c.start, c.end, out)
            self.q.put(("preview_ready", i, str(out) if ok else ""))

        threading.Thread(target=work, daemon=True).start()

    def _on_preview_ready(self, i, path):
        if path:
            self._status(f"Playing preview of clip #{i + 1}.", OK)
            open_file(path)
        else:
            self._status("Could not make the preview.", BAD)

    # ------------------------------------------------------------------ export
    def export_selected(self):
        sel = [(i, c) for i, c in enumerate(self.clips) if self.keep[i].get()]
        if not sel or self.exporting:
            return
        self._save_cfg()
        self.exporting = True
        self.export_btn.configure(state="disabled")
        self.export_bar.set(0)
        folder = Path(self.cfg["outdir"]) / self.video.stem
        folder.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._export_worker,
                         args=(self.video, sel, folder, FORMATS[self.fmt_seg.get()], self.reel_var.get()),
                         daemon=True).start()

    def _export_worker(self, video, sel, folder, fmt, reel):
        made, failed = [], 0
        try:
            for k, (i, c) in enumerate(sel):
                self.q.put(("export_progress", k, len(sel), f"clip #{i + 1}  ({c.title})"))
                slug = "".join(ch if ch.isalnum() else "_" for ch in c.title).strip("_")
                out = folder / f"{i + 1:02d}_{slug}.mp4"
                if E.cut_clip(video, c.start, c.end, out, fmt):
                    made.append((c.start, out, i, c))
                else:
                    failed += 1
            if reel and len(made) > 1:
                self.q.put(("export_progress", len(sel), len(sel), "joined reel"))
                E.make_reel([m[1] for m in sorted(made, key=lambda m: m[0])], folder / "highlight_reel.mp4")
            lines = []
            for _, out, i, c in made:
                if c.caption:
                    lines.append(f"{out.name}\n{c.caption.get('title', '')}\n{c.caption.get('caption', '')}\n"
                                 f"{c.caption.get('hashtags', '')}\n")
            if lines:
                (folder / "captions.txt").write_text("\n".join(lines), encoding="utf-8")
        except Exception as e:
            self.q.put(("export_done", str(folder), len(made), failed, f"{type(e).__name__}: {e}"))
            return
        self.q.put(("export_done", str(folder), len(made), failed, ""))

    def _on_export_progress(self, k, total, name):
        self.export_bar.set(k / max(total, 1))
        self._status(f"Exporting {name}…  ({min(k + 1, total)} of {total})", GOLD)

    def _on_export_done(self, folder, made, failed, err):
        self.exporting = False
        self.out_folder = folder
        self.export_bar.set(1)
        self.folder_btn.configure(state="normal")
        self._update_count()
        if err:
            self._status(f"Export problem: {err}", BAD)
        elif failed:
            self._status(f"Saved {made} clips, {failed} failed. Folder: {folder}", GOLD)
        else:
            self._status(f"Saved {made} clips to {folder}", OK)

    # ------------------------------------------------------------------ AI captions (Ollama)
    def refresh_models(self):
        def work():
            self.q.put(("models", E.ollama_models()))
        threading.Thread(target=work, daemon=True).start()

    def _on_models(self, models):
        if models is None:
            self.model_menu.configure(values=["(no model)"])
            self.model_var.set("(no model)")
            self.ai_hint.configure(text="Ollama isn't running. Open the Ollama app, then press ↻.")
        elif not models:
            self.model_menu.configure(values=["(no model)"])
            self.model_var.set("(no model)")
            self.ai_hint.configure(text="Ollama is running but has no models. In Command Prompt: ollama pull llama3.2:3b")
        else:
            self.model_menu.configure(values=models)
            if self.model_var.get() not in models:
                pick = next((m for m in models if "llama3.2" in m or "qwen" in m or "gemma" in m), models[0])
                self.model_var.set(pick)
            self.ai_hint.configure(text="Ollama is ready. A 3B model is fast enough for your laptop.")
        self._sync_ai()

    def _on_ai_toggle(self):
        self._sync_ai()

    def _sync_ai(self):
        ready = self.ai_var.get() and not self.model_var.get().startswith("(") and bool(self.clips)
        self.ai_btn.configure(state="normal" if ready else "disabled")

    def generate_captions(self):
        model = self.model_var.get()
        if not self.clips or model.startswith("("):
            return
        self.ai_btn.configure(state="disabled", text="Writing…")
        self._status(f"Writing titles with {model}…", GOLD)
        threading.Thread(target=self._ai_worker, args=(model, list(self.clips), self.token), daemon=True).start()

    def _ai_worker(self, model, clips, token):
        try:
            for i, c in enumerate(clips):
                if token != self.token:
                    return
                self.q.put(("caption", token, i, E.ollama_caption(model, c)))
            self.q.put(("ai_done", ""))
        except Exception as e:
            self.q.put(("ai_done", f"{type(e).__name__}: {e}"))

    def _on_caption(self, token, i, cap):
        if token != self.token or i >= len(self.cards):
            return
        self.clips[i].caption = cap
        self.cards[i]["cap"].configure(
            text=f"“{cap['title']}”\n{cap['caption']}\n{cap['hashtags']}".strip())

    def _on_ai_done(self, err):
        self.ai_btn.configure(text="Write captions")
        self._sync_ai()
        if err:
            self._status(f"AI captions stopped: {err}", BAD)
        else:
            self._status("Captions ready. They are saved next to your clips when you export.", OK)


def main():
    video = sys.argv[1] if len(sys.argv) > 1 else None
    try:
        App(video).mainloop()
    except Exception:
        E.HOME.mkdir(parents=True, exist_ok=True)
        log = E.HOME / "error.log"
        log.write_text(traceback.format_exc(), encoding="utf-8")
        try:
            messagebox.showerror("ClipHunter", f"Something went wrong. Details saved to:\n{log}")
        except Exception:
            pass


if __name__ == "__main__":
    main()
