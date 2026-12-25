"""SDRTrunk transcription timeline: watches recordings or listens to an audio device."""
import csv, ctypes, json, queue, re, shutil, sys, threading, time, traceback
import xml.etree.ElementTree as ET
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, font
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel
from faster_whisper.audio import decode_audio

BASE = Path(sys.executable if getattr(sys, "frozen", False) else __file__).parent
RULES, SETTINGS, HISTORY = BASE / "rules.json", BASE / "settings.json", BASE / "timeline.csv"
RATE = 16000
FOLDER = "SDRTrunk recordings folder"
PLAYLIST = Path.home() / "SDRTrunk" / "playlist" / "default.xml"
ALL_LISTS = "All alias lists"
AGENCIES = {"FRNSW": r"FRNSW|fire (and|&) rescue", "RFS": r"\bRFS\b|rural fire",
            "AMB": r"ambulance|\bASNSW\b|\bNSWA\b"}


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def ids_from_log(folder):
    """(talkgroup, radio) from the last row of the newest call events log."""
    try:
        log = max(Path(folder).glob("*call_events.log"), key=lambda p: p.stat().st_mtime)
        lines = log.read_text(errors="ignore").splitlines()
        rows = list(csv.reader([lines[0], lines[-1]]))
        head = [h.strip().upper() for h in rows[0]]

        def number(name):
            found = re.findall(r"\d+", rows[1][head.index(name)])
            return found[-1] if found else ""
        return number("TO"), number("FROM")
    except (ValueError, IndexError, OSError):
        return "", ""


def load_aliases(path, wanted=ALL_LISTS):
    """Read SDRTrunk's playlist XML: (alias list names, P25 talkgroups, P25 radios)."""
    names, found = set(), {"talkgroup": [], "radio": []}
    try:
        for alias in ET.parse(path).getroot().iter("alias"):
            names.add(alias.get("list") or "")
            if wanted not in (ALL_LISTS, alias.get("list")):
                continue
            for i in alias.iter("id"):
                kind = i.get("type", "").replace("Range", "")
                if kind in found and i.get("protocol") == "APCO25":
                    lo, hi = int(i.get("value") or i.get("min")), int(i.get("value") or i.get("max"))
                    found[kind].append((lo, hi, alias.get("name", ""), alias.get("group") or ""))
    except (OSError, ET.ParseError, ValueError, TypeError):
        pass
    return sorted(names - {""}), found["talkgroup"], found["radio"]


def lookup(entries, number):
    """Narrowest matching range wins, so a single ID beats a range."""
    hits = [e for e in entries if number.isdigit() and e[0] <= int(number) <= e[1]]
    return min(hits, key=lambda e: e[1] - e[0])[2:] if hits else ("", "")


def classify(text, tg, radio, playlist, wanted):
    rules = load(RULES, {})
    group = rules.get("talkgroups", {}).get(tg, {})
    _, talkgroups, radios = load_aliases(playlist, wanted)
    tg_name, tg_group = lookup(talkgroups, tg)
    agency = group.get("agency") or next((a for a, p in AGENCIES.items()
                                          if re.search(p, f"{tg_name} {tg_group}", re.I)), "")
    level, label = 9, ""
    for r in rules.get("priorities", []):
        applies = not agency or r["agency"] in ("ANY", agency)
        if applies and r["level"] < level and re.search(r["pattern"], text, re.I):
            level, label = r["level"], r["label"]
    for pattern, alias in rules.get("spoken_aliases", {}).items():
        text = re.sub(pattern, lambda m: f"{m[0]} [{alias}]", text, flags=re.I)
    radio_name = rules.get("radios", {}).get(radio) or lookup(radios, radio)[0] or radio
    return (agency, group.get("name") or tg_name or tg, radio_name,
            level, label, text)


class App:
    def __init__(self, root):
        self.root, self.stop = root, threading.Event()
        self.jobs, self.results = queue.Queue(), queue.Queue()
        self.model, self.running = None, False
        cfg = load(SETTINGS, {})
        root.title("Scanner Timeline")
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        scale = root.winfo_fpixels("1i") / 96
        w, h = int(sw * 0.8), int(sh * 0.75)
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 3}")
        root.minsize(min(int(800 * scale), sw), min(int(450 * scale), sh))

        # MME devices only: Windows resamples these to 16 kHz for us
        self.devices = {f"Audio: {d['name']} (#{i})": i for i, d in enumerate(sd.query_devices())
                        if d["max_input_channels"] > 0 and d["hostapi"] == 0}
        self.source = tk.StringVar(value=cfg.get("source", FOLDER))
        self.rec = tk.StringVar(value=cfg.get("recordings", ""))
        self.logs = tk.StringVar(value=cfg.get("logs", ""))
        self.keep_dir = tk.StringVar(value=cfg.get("keep", ""))
        self.playlist = tk.StringVar(value=cfg.get("playlist", str(PLAYLIST)))
        self.alias_list = tk.StringVar(value=cfg.get("alias_list", ALL_LISTS))
        self.dark = tk.BooleanVar(value=cfg.get("dark", True))
        self.scale, self.popup, self.pickers, self.files = scale, None, [], {}

        top = ttk.Frame(root, padding=6)
        top.pack(fill="x")
        self.button = ttk.Button(top, text="Start", command=self.toggle)
        self.button.pack(side="left")
        for label, action in (("Settings", self.settings), ("▶ Play", self.play), ("■ Stop audio", sd.stop),
                              ("Keep Message", self.keep),
                              ("Discard", self.discard)):
            ttk.Button(top, text=label, command=action).pack(side="left", padx=(6, 0))
        self.status = tk.StringVar(value="Stopped")
        ttk.Label(top, textvariable=self.status).pack(side="left", padx=12)

        cols = ("Time", "Priority", "Agency", "Channel", "Radio", "Message")
        self.tree = ttk.Treeview(root, columns=cols, show="headings")
        for col, width in zip(cols, (80, 130, 80, 130, 110, 560)):
            self.tree.heading(col, text=col)
            self.tree.column(col, width=int(width * scale), stretch=col == "Message")
        bar = ttk.Scrollbar(root, command=self.tree.yview)
        bar.pack(side="right", fill="y")
        self.tree.config(yscrollcommand=bar.set)
        self.theme()
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self.show_message)
        self.menu = tk.Menu(root, tearoff=False)
        self.menu.add_command(label="Play", command=self.play)
        self.menu.add_command(label="Keep Message", command=self.keep)
        self.menu.add_command(label="Discard", command=self.discard)
        self.tree.bind("<Button-3>", self.right_click)
        self.tree.bind("<Delete>", lambda _: self.discard())
        self.tree.bind("<space>", lambda _: self.play())
        threading.Thread(target=self.transcriber, daemon=True).start()
        self.poll()

    def settings(self):
        if self.popup:
            return self.popup.lift()
        before = self.source_settings()
        self.popup = win = tk.Toplevel(self.root)
        win.title("Settings")
        win.transient(self.root)
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1, minsize=int(450 * self.scale))

        def row(n, label, widget):
            ttk.Label(frame, text=label).grid(row=n, column=0, sticky="w", padx=(0, 8), pady=3)
            widget.grid(row=n, column=1, sticky="we", pady=3)

        def browse(n, var, ask):
            ttk.Button(frame, text="Browse", command=lambda: var.set(
                ask(parent=win) or var.get())).grid(row=n, column=2, padx=(6, 0))

        source = ttk.Combobox(frame, textvariable=self.source, state="readonly",
                              values=[FOLDER, *self.devices])
        row(0, "Source", source)
        folders = (("Recordings folder", self.rec), ("Event logs folder", self.logs),
                   ("Kept messages folder", self.keep_dir))
        for n, (label, var) in enumerate(folders, 1):
            row(n, label, ttk.Entry(frame, textvariable=var))
            browse(n, var, filedialog.askdirectory)
        row(4, "Playlist file", ttk.Entry(frame, textvariable=self.playlist))
        browse(4, self.playlist, filedialog.askopenfilename)
        lists = ttk.Combobox(frame, textvariable=self.alias_list, state="readonly",
                             postcommand=lambda: lists.config(
                                 values=[ALL_LISTS, *load_aliases(self.playlist.get())[0]]))
        row(5, "Alias list", lists)
        row(6, "Appearance", ttk.Checkbutton(frame, text="Dark theme", variable=self.dark,
                                             command=self.theme))

        def close():
            self.popup, self.pickers = None, []
            win.destroy()
            self.save()
            if self.running and self.source_settings() != before:
                self.toggle()  # stop, then start with the new settings
                self.toggle()

        ttk.Button(frame, text="Save and close", command=close).grid(row=7, column=1, sticky="e")
        win.protocol("WM_DELETE_WINDOW", close)
        self.pickers = [source, lists]
        self.theme()

    def source_settings(self):
        return [v.get() for v in (self.source, self.rec, self.logs, self.playlist, self.alias_list)]

    def right_click(self, event):
        item = self.tree.identify_row(event.y)
        if item:
            if item not in self.tree.selection():
                self.tree.selection_set(item)
            self.menu.tk_popup(event.x_root, event.y_root)

    def play(self):
        """Play the selected recording through the default Windows output."""
        items = self.tree.selection()
        path = self.files.get(items[0]) if items else None
        if not path:
            return self.status.set("Select a message that has a recording")
        try:
            sd.stop()
            sd.play(decode_audio(str(path), sampling_rate=RATE), RATE)
            self.status.set(f"Playing {path.name}")
        except Exception as e:  # missing file, bad audio or no output device
            messagebox.showerror("Play", str(e))

    def keep(self):
        items = self.tree.selection()
        if not items:
            return messagebox.showinfo("Keep Message", "Select a message first.")
        if not self.keep_dir.get():
            messagebox.showinfo("Keep Message", "Choose a kept messages folder first.")
            return self.settings()
        dest, rec = Path(self.keep_dir.get()).resolve(), self.rec.get()
        if rec and (dest == Path(rec).resolve() or Path(rec).resolve() in dest.parents):
            return messagebox.showerror("Keep Message",
                                        "The kept folder can't be inside the recordings folder.")
        for item in items:
            src = self.files.get(item)
            if not src or src.parent == dest:
                self.status.set("No recording to move for that message")
                continue
            try:
                dest.mkdir(parents=True, exist_ok=True)
                target, n = dest / src.name, 1
                while target.exists():
                    target, n = dest / f"{src.stem}_{n}{src.suffix}", n + 1
                shutil.move(str(src), str(target))  # removes the original
                self.files[item] = target
                self.tree.set(item, "Priority", f"KEPT {self.tree.set(item, 'Priority')}")
                self.status.set(f"Kept {target.name}")
            except OSError as e:
                messagebox.showerror("Keep Message", str(e))

    def discard(self):
        items = self.tree.selection()
        if not items or not messagebox.askyesno(
                "Discard", f"Discard {len(items)} message(s)? Recordings still in the SDRTrunk "
                "folder are permanently deleted."):
            return
        kept = Path(self.keep_dir.get()).resolve() if self.keep_dir.get() else None
        for item in items:
            src = self.files.get(item)
            try:
                if src and src.parent != kept:  # never delete a kept file
                    src.unlink(missing_ok=True)
            except OSError as e:
                messagebox.showerror("Discard", str(e))
                continue
            self.files.pop(item, None)
            self.tree.delete(item)

    def titlebar(self, window):
        try:  # dark title bar on Windows 10/11
            window.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
            value = ctypes.c_int(self.dark.get())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), 4)
        except (AttributeError, OSError):
            pass

    def theme(self):
        dark = self.dark.get()
        bg, fg, field = ("#1e1f22", "#e6e6e6", "#2b2d31") if dark else ("#f0f0f0", "#000000", "#ffffff")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background=bg, foreground=fg, fieldbackground=field, insertcolor=fg)
        style.configure("Treeview", background=field, foreground=fg, fieldbackground=field,
                        rowheight=font.nametofont("TkDefaultFont").metrics("linespace") + 8)
        for name in ("TButton", "Treeview.Heading", "TScrollbar", "TCombobox"):
            style.configure(name, background=field, foreground=fg, arrowcolor=fg)
        for name in ("TButton", "TCheckbutton", "Treeview.Heading"):
            style.map(name, background=[("active", "#4a6fa5" if dark else "#d0d8e8")])
        style.map("TCombobox", fieldbackground=[("readonly", field)], foreground=[("readonly", fg)])
        self.root.option_add("*TCombobox*Listbox.background", field)
        self.root.option_add("*TCombobox*Listbox.foreground", fg)
        for box in self.pickers:
            popdown = box.tk.eval(f"ttk::combobox::PopdownWindow {box}")
            box.tk.call(f"{popdown}.f.l", "configure", "-background", field, "-foreground", fg)
        colours = ("#8b1e1e", "#8a4b0f", "#1f4273") if dark else ("#ff8a8a", "#ffc078", "#b8d4ff")
        for level, colour in enumerate(colours, 1):
            self.tree.tag_configure(str(level), background=colour)
        for window in filter(None, (self.root, self.popup)):
            window.configure(background=bg)
            self.titlebar(window)

    def save(self):
        SETTINGS.write_text(json.dumps(
            {"source": self.source.get(), "recordings": self.rec.get(), "logs": self.logs.get(),
             "keep": self.keep_dir.get(), "playlist": self.playlist.get(), "alias_list": self.alias_list.get(),
             "dark": self.dark.get()}))

    def show_message(self, _):
        if self.tree.selection():
            messagebox.showinfo("Message", self.tree.item(self.tree.selection()[0])["values"][5])

    def toggle(self):
        if self.running:
            self.stop.set()
            self.running = False
            self.button.config(text="Start")
            self.status.set("Stopped")
            return
        source = self.source.get()
        if source == FOLDER and not Path(self.rec.get()).is_dir():
            return messagebox.showerror("Error", "Choose the recordings folder in Settings.")
        if source != FOLDER and source not in self.devices:
            return messagebox.showerror("Error", "Choose an audio source in Settings.")
        self.save()
        self.aliases = (self.playlist.get(), self.alias_list.get())
        self.stop = threading.Event()
        self.running = True
        self.button.config(text="Stop")
        self.status.set("Running")
        if source == FOLDER:
            args = (self.watch_folder, self.rec.get(), self.logs.get(), self.stop)
        else:
            args = (self.listen, self.devices[source], self.logs.get(), self.stop)
        threading.Thread(target=self.guard, args=args, daemon=True).start()

    def guard(self, fn, *args):
        try:
            fn(*args)
        except Exception as e:
            traceback.print_exc()
            self.results.put(("error", str(e)))

    def watch_folder(self, folder, logs, stop):
        seen = set(Path(folder).rglob("*.mp3")) | set(Path(folder).rglob("*.wav"))
        while not stop.wait(1):
            for f in sorted(Path(folder).rglob("*")):
                if f.suffix.lower() not in (".mp3", ".wav") or f in seen:
                    continue
                try:
                    modified = f.stat().st_mtime
                except OSError:
                    continue  # moved or discarded
                if time.time() - modified < 2:
                    continue  # still being written
                seen.add(f)
                tg = re.search(r"TO_(\d+)", f.name)
                radio = re.search(r"FROM_(\d+)", f.name)
                log_tg, log_radio = ("", "") if tg and radio else ids_from_log(logs) if logs else ("", "")
                self.jobs.put((datetime.fromtimestamp(modified), str(f),
                               tg[1] if tg else log_tg, radio[1] if radio else log_radio))

    def listen(self, device, logs, stop):
        threshold = load(RULES, {}).get("audio_threshold", 0.01)
        chunks, quiet, started, ids = [], 0, None, ("", "")
        with sd.InputStream(device=device, samplerate=RATE, channels=1, dtype="float32") as stream:
            while not stop.is_set():
                block = stream.read(RATE // 5)[0][:, 0].copy()  # 0.2 s
                loud = np.sqrt(np.mean(block ** 2)) > threshold
                if loud and not chunks:
                    started = datetime.now()
                    ids = ids_from_log(logs) if logs else ("", "")
                if loud or chunks:
                    chunks.append(block)
                    quiet = 0 if loud else quiet + 1
                if chunks and (quiet >= 6 or len(chunks) >= 150):
                    self.jobs.put((started, np.concatenate(chunks), *ids))
                    chunks, quiet = [], 0

    def transcriber(self):
        while True:
            when, audio, tg, radio = self.jobs.get()
            try:
                if self.model is None:
                    self.results.put(("status", "Loading speech model..."))
                    self.model = WhisperModel("small.en", device="cpu", compute_type="int8")
                prompt = load(RULES, {}).get("vocabulary", "")
                segments, _ = self.model.transcribe(
                    audio, language="en", vad_filter=True,
                    initial_prompt=prompt, condition_on_previous_text=False)
                text = " ".join(s.text.strip() for s in segments)
                if text:
                    path = Path(audio) if isinstance(audio, str) else None
                    self.results.put(("row", when, path, *classify(text, tg, radio, *self.aliases)))
                self.results.put(("status", f"Running ({self.jobs.qsize()} queued)"))
            except Exception as e:
                traceback.print_exc()
                self.results.put(("error", str(e)))

    def poll(self):
        while not self.results.empty():
            kind, *data = self.results.get()
            if kind == "status":
                self.status.set(data[0])
            elif kind == "error":
                self.status.set("Error: " + data[0][:80])
            else:
                when, path, agency, channel, radio, level, label, text = data
                priority = f"P{level} {label}" if label else ""
                row = (when.strftime("%H:%M:%S"), priority, agency, channel, radio, text)
                item = self.tree.insert("", 0, values=row, tags=(str(level),))
                if path:
                    self.files[item] = path
                if level == 1:
                    self.root.bell()
                try:
                    with HISTORY.open("a", newline="", encoding="utf-8-sig") as f:
                        csv.writer(f).writerow((when.date(), *row))
                except OSError:
                    self.status.set("Can't save timeline.csv (open in Excel?)")
        self.root.after(300, self.poll)


if __name__ == "__main__":
    try:  # sharp text on scaled displays
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    window = tk.Tk()
    App(window)
    window.mainloop()
