#!/usr/bin/env python3
"""FluidNC Sender — Retro CNC Terminal"""
from __future__ import annotations
import json, queue, re, threading, time
import tkinter as tk, tkinter.simpledialog
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Optional

import customtkinter as ctk
import serial
from serial.tools.list_ports import comports
from xmodem import XMODEM

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

APP_NAME             = "FluidNC Sender"
BAUD                 = 115200
HISTORY              = Path.home() / ".fluidnc_sender" / "sd_history.json"
GCODE_EXTS           = {".nc", ".gcode", ".tap", ".ngc", ".gc", ".cnc"}
SERIAL_TIMEOUT       = 1
CAPTURE_TIMEOUT      = 6.0
SD_QUERY_TIMEOUT     = 10
XMODEM_RECEIVE_DELAY = 0.8
XMODEM_RETRY_COUNT   = 8

BLACK  = "#000000"
GREEN  = "#00ff41"
DIM    = "#004400"
MID    = "#00aa00"
AMBER  = "#ffb000"
RED    = "#ff3333"

TERM_BG = BLACK
C_OK    = GREEN
C_ERR   = RED
C_STAT  = MID
C_TX    = GREEN
C_MSG   = AMBER

FONT    = ("Courier", 11)
FONT_SM = ("Courier", 10)
FONT_LG = ("Courier", 13, "bold")

BTN     = dict(fg_color=BLACK, border_color=MID,   border_width=1, text_color=MID,   hover_color=DIM, corner_radius=0)
BTN_HOT = dict(fg_color=BLACK, border_color=GREEN, border_width=1, text_color=GREEN, hover_color=DIM, corner_radius=0)
BTN_RED = dict(fg_color=BLACK, border_color=RED,   border_width=1, text_color=RED,   hover_color="#220000", corner_radius=0)


# ── Helpers ────────────────────────────────────────────────────────────────────
def line_tag(line: str) -> str:
    s = line.strip()
    if s == "ok":                                        return "ok"
    if s.startswith("error") or s.startswith("ALARM"):  return "error"
    if s.startswith("<"):                                return "status"
    if "MSG:ERR" in s:                                   return "error"
    if "MSG:" in s:                                      return "msg"
    return "default"

def load_history() -> dict:
    try:    return json.loads(HISTORY.read_text()) if HISTORY.exists() else {}
    except: return {}

def save_history(h: dict) -> None:
    try:
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        HISTORY.write_text(json.dumps(h, indent=2))
    except IOError: pass

def strip_comments(line: str) -> str:
    out, depth = [], 0
    for ch in line:
        if ch == "(":  depth += 1; continue
        if ch == ")":  depth = max(0, depth - 1); continue
        if depth == 0:
            if ch == ";": break
            out.append(ch)
    return "".join(out)

def is_m0(line: str) -> bool:
    return any(t in strip_comments(line).upper().split() for t in ("M0","M00","M1","M01"))

def is_gcode_file(name: str) -> bool:
    p = Path(name)
    return p.suffix.lower() in GCODE_EXTS and not p.name.startswith(".")

_SD_FILE_RE = re.compile(r'^\[FILE:\s*([^|]+)\|', re.IGNORECASE)

def parse_sd_filename(line: str) -> Optional[str]:
    m = _SD_FILE_RE.match(line.strip())
    return m.group(1).strip() if m else None

def sep(parent, color=DIM):
    tk.Frame(parent, bg=color, height=1).pack(fill="x")

def label(parent, text, color=MID, font=FONT_SM, **kw):
    return ctk.CTkLabel(parent, text=text, font=font, text_color=color, fg_color=BLACK, **kw)

def entry(parent, width=80, default=""):
    v = tk.StringVar(value=default)
    e = tk.Entry(parent, textvariable=v, font=FONT_SM, width=width//8,
                 bg=BLACK, fg=GREEN, insertbackground=GREEN,
                 relief="flat", highlightthickness=1,
                 highlightbackground=DIM, highlightcolor=GREEN)
    return e, v


# ── Main Application ──────────────────────────────────────────────────────────
class FluidNCApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1000x680")
        self.minsize(720, 480)
        self.configure(fg_color=BLACK)

        self.ser: Optional[serial.Serial] = None
        self._write_lock   = threading.Lock()
        self._rx_queue:  queue.Queue = queue.Queue()
        self._ack_queue: queue.Queue = queue.Queue()
        self._reader_stop  = threading.Event()
        self._reader_pause = threading.Event(); self._reader_pause.set()
        self._cap_lines: list[str] = []
        self._cap_done   = threading.Event()
        self._cap_active = False
        self._streaming  = False
        self._stream_paused = threading.Event(); self._stream_paused.set()
        self._stream_abort  = threading.Event()
        self._loaded_path:  Optional[str] = None
        self._loaded_lines: list[str] = []
        self._cmd_history:    list[str] = []
        self._cmd_hist_idx    = -1
        self._term_visible    = True
        self._jog_active_axis: Optional[str] = None
        self._jog_active_dir:  Optional[int] = None
        self._keys_down: set[str] = set()
        self._mpos = [0.0, 0.0, 0.0]  # machine position X Y Z

        self._build()
        self._apply_state()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._drain)
        self.after(200, self._poll_status)

    def _build(self):
        # ── Top bar ──────────────────────────────────────────────────────────
        top = ctk.CTkFrame(self, fg_color=BLACK, corner_radius=0)
        top.pack(fill="x")

        label(top, "█ FLUIDNC SENDER", GREEN, FONT_LG).pack(side="left", padx=10, pady=6)
        self._hdr_status = label(top, "[ OFFLINE ]", MID)
        self._hdr_status.pack(side="right", padx=10)

        sep(self, GREEN)

        # ── Port row ─────────────────────────────────────────────────────────
        row = ctk.CTkFrame(self, fg_color=BLACK, corner_radius=0)
        row.pack(fill="x", padx=10, pady=4)

        label(row, "PORT:").pack(side="left")
        self._port_var  = tk.StringVar()
        self._port_menu = ctk.CTkOptionMenu(
            row, variable=self._port_var, values=[], font=FONT_SM, width=190,
            fg_color=BLACK, button_color=DIM, button_hover_color=MID,
            text_color=GREEN, dropdown_fg_color=BLACK,
            dropdown_text_color=GREEN, dropdown_hover_color=DIM,
            corner_radius=0,
        )
        self._port_menu.pack(side="left", padx=(4, 2))
        ctk.CTkButton(row, text="⟳", width=28, font=FONT_SM,
                      command=self._refresh_ports, **BTN).pack(side="left", padx=(0, 10))

        self._conn_btn = ctk.CTkButton(row, text="[ CONNECT ]", font=FONT_SM,
                                       width=120, command=self._toggle_connect, **BTN_HOT)
        self._conn_btn.pack(side="left", padx=4)

        sep_v = tk.Frame(row, bg=DIM, width=1)
        sep_v.pack(side="left", fill="y", padx=8, pady=4)

        for text, cmd, tip in [
            ("[ $X  UNLOCK ]",  "$X",  "Clear alarm / unlock"),
            ("[ $H  HOME ]",    "$H",  "Run homing cycle"),
            ("[ ?  STATUS ]",   "?",   "Query machine status"),
            ("[ $$ SETTINGS ]", "$$",  "List all settings"),
        ]:
            b = ctk.CTkButton(row, text=text, font=FONT_SM, width=110,
                              command=lambda c=cmd: self._send_cmd(c), **BTN)
            b.pack(side="left", padx=2)

        ctk.CTkButton(row, text="[ RESET MCU ]", font=FONT_SM, width=120,
                      command=self._reset_mcu, **BTN_RED).pack(side="right")

        sep(self, DIM)

        # ── Body (terminal left | main right) ────────────────────────────────
        body = tk.Frame(self, bg=BLACK)
        body.pack(fill="both", expand=True)

        # Left: terminal panel
        self._term_panel = tk.Frame(body, bg=BLACK, width=280)
        self._term_panel.pack(side="left", fill="y")
        self._term_panel.pack_propagate(False)
        self._build_terminal(self._term_panel)

        tk.Frame(body, bg=DIM, width=1).pack(side="left", fill="y")

        # Right: main content
        right = tk.Frame(body, bg=BLACK)
        right.pack(side="left", fill="both", expand=True)

        # Top: probing (blank for now)
        self._build_probing_panel(right)
        sep(right, DIM)

        # Bottom row: SD card left, Jog right
        bottom_row = tk.Frame(right, bg=BLACK)
        bottom_row.pack(fill="both", expand=True)
        self._build_jog_panel(bottom_row)
        tk.Frame(bottom_row, bg=DIM, width=1).pack(side="left", fill="y")
        self._build_sd_panel(bottom_row)

        sep(self, DIM)

        # ── Bottom status bar ─────────────────────────────────────────────────
        bot = ctk.CTkFrame(self, fg_color=BLACK, corner_radius=0)
        bot.pack(fill="x")
        self._term_toggle = ctk.CTkButton(bot, text="[ TERM ▼ ]", font=FONT_SM,
                                          width=100, command=self._toggle_term, **BTN)
        self._term_toggle.pack(side="left", padx=10, pady=4)
        self._status_bar = label(bot, "", MID, anchor="w")
        self._status_bar.pack(side="left", padx=6, fill="x", expand=True)

        self._refresh_ports()

    def _build_terminal(self, parent):
        label(parent, "TERMINAL", MID, FONT_SM).pack(anchor="w", padx=6, pady=(4, 2))
        self._term = tk.Text(parent, bg=BLACK, fg=MID, font=FONT_SM,
                             state="disabled", wrap="word", relief="flat", bd=0,
                             insertbackground=GREEN, selectbackground=DIM,
                             highlightthickness=1, highlightbackground=DIM)
        self._term.pack(fill="both", expand=True, padx=4)
        for tag, color in [("ok", GREEN), ("error", RED), ("status", MID),
                            ("tx", GREEN), ("msg", AMBER), ("default", MID)]:
            self._term.tag_configure(tag, foreground=color)
        self._term.tag_configure("pause_banner", foreground=AMBER, font=("Courier", 10, "bold"))

        sep(parent, DIM)

        cmd_row = tk.Frame(parent, bg=BLACK)
        cmd_row.pack(fill="x", padx=4, pady=4)
        tk.Label(cmd_row, text=">", font=FONT_LG, bg=BLACK, fg=GREEN).pack(side="left", padx=(0, 4))
        self._cmd_var   = tk.StringVar()
        self._cmd_entry = tk.Entry(cmd_row, textvariable=self._cmd_var, font=FONT_SM,
                                   bg=BLACK, fg=GREEN, insertbackground=GREEN,
                                   relief="flat", highlightthickness=1,
                                   highlightbackground=DIM, highlightcolor=GREEN,
                                   disabledbackground=BLACK)
        self._cmd_entry.pack(side="left", fill="x", expand=True, ipady=3)
        self._cmd_entry.bind("<Return>", lambda _: self._send_cmd())
        self._cmd_entry.bind("<Up>",     self._history_up)
        ctk.CTkButton(cmd_row, text="GO", font=FONT_SM, width=44,
                      command=self._send_cmd, **BTN_HOT).pack(side="right", padx=(4, 0))

    # Status report regex: <State|MPos:x,y,z|...> or <State|WPos:x,y,z|WCO:x,y,z|...>
    _STATUS_RE = re.compile(
        r'<[^|]+\|(?:MPos|WPos):([+-]?\d+\.?\d*),([+-]?\d+\.?\d*),([+-]?\d+\.?\d*)'
        r'(?:\|[^|]*)*(?:\|WCO:([+-]?\d+\.?\d*),([+-]?\d+\.?\d*),([+-]?\d+\.?\d*))?',
        re.IGNORECASE
    )

    # Mini position map: 150×100px = 150×100mm, origin bottom-left
    _DRO_W = 150
    _DRO_H = 100

    # ── Probing panel ─────────────────────────────────────────────────────────
    _PROBE_MODES = [("rectangle", "RECTANGLE"), ("corner", "CORNER"), ("z", "Z SURFACE")]
    _PROBE_VAR_RE = re.compile(r'^\s*#<(\w+)>\s*=\s*(-?[\d.]+)\s*(?:;(.*))?$')

    def _build_probing_panel(self, parent):
        self._probe_mode = "rectangle"
        self._probe_dir  = Path(__file__).parent / "probing"
        self._probe_param_vars: dict[str, tk.StringVar] = {}
        self._probe_mode_btns:  dict[str, ctk.CTkButton] = {}

        hdr = tk.Frame(parent, bg=BLACK)
        hdr.pack(fill="x", padx=6, pady=(4, 2))
        label(hdr, "── PROBING", GREEN, anchor="w").pack(side="left", padx=(4, 10))
        for key, text in self._PROBE_MODES:
            b = ctk.CTkButton(hdr, text=text, font=FONT_SM, width=90,
                              command=lambda k=key: self._set_probe_mode(k), **BTN)
            b.pack(side="left", padx=2)
            self._probe_mode_btns[key] = b

        body = tk.Frame(parent, bg=BLACK)
        body.pack(fill="x", padx=6, pady=(0, 4))

        self._probe_canvas = tk.Canvas(body, width=160, height=130, bg=BLACK,
                                       highlightthickness=0, bd=0, relief="flat")
        self._probe_canvas.pack(side="left", padx=(0, 12), pady=2)

        rhs = tk.Frame(body, bg=BLACK)
        rhs.pack(side="left", fill="both", expand=True)
        self._probe_params_frame = tk.Frame(rhs, bg=BLACK)
        self._probe_params_frame.pack(fill="x")
        self._probe_btn = ctk.CTkButton(rhs, text="▶  PROBE", font=FONT_SM, width=120,
                                        command=self._run_probe, **BTN_HOT)
        self._probe_btn.pack(anchor="w", pady=(8, 0))

        self._set_probe_mode("rectangle")

    def _set_probe_mode(self, mode: str):
        self._probe_mode = mode
        for k, b in self._probe_mode_btns.items():
            b.configure(**(BTN_HOT if k == mode else BTN))

        for w in self._probe_params_frame.winfo_children():
            w.destroy()
        self._probe_param_vars.clear()

        tpl = self._probe_dir / f"{mode}.nc"
        if tpl.exists():
            for varname, val, comment in self._parse_probe_vars(tpl):
                row = tk.Frame(self._probe_params_frame, bg=BLACK)
                row.pack(fill="x", pady=1)
                lbl = (comment or varname)[:24]
                tk.Label(row, text=lbl, font=FONT_SM, bg=BLACK, fg=MID,
                         anchor="w", width=24).pack(side="left")
                sv = tk.StringVar(value=val)
                tk.Entry(row, textvariable=sv, font=FONT_SM, width=8,
                         bg=BLACK, fg=GREEN, insertbackground=GREEN,
                         relief="flat", highlightthickness=1,
                         highlightbackground=DIM, highlightcolor=GREEN
                         ).pack(side="left", padx=(4, 0))
                self._probe_param_vars[varname] = sv

        self._draw_probe_diagram()

    def _parse_probe_vars(self, path: Path) -> list[tuple[str, str, str]]:
        result = []
        for line in path.read_text().splitlines():
            m = self._PROBE_VAR_RE.match(line)
            if m:
                result.append((m.group(1), m.group(2), (m.group(3) or "").strip()))
        return result

    def _draw_probe_diagram(self):
        c = self._probe_canvas
        c.delete("all")
        W, H = 160, 130
        mode = self._probe_mode
        c.create_rectangle(0, 0, W - 1, H - 1, outline=DIM, width=1)

        def arr(x1, y1, x2, y2, col=GREEN):
            c.create_line(x1, y1, x2, y2, fill=col, arrow=tk.LAST, arrowshape=(7, 9, 3))

        if mode == "rectangle":
            mx, my = 24, 18
            c.create_rectangle(mx, my, W - mx, H - my - 10, outline=GREEN, width=1)
            cx, cy = W // 2, (H - 10) // 2
            c.create_text(cx, cy, text="+", fill=GREEN, font=("Courier", 12, "bold"))
            arr(W - mx + 16, cy,       W - mx + 2,  cy)        # →| right face
            arr(mx - 16,     cy,       mx - 2,      cy)        # |← left face
            arr(cx,          my - 14,  cx,           my - 2)   # ↓ back face
            arr(cx,          H-my+4,   cx,           H-my-8)   # ↑ front face
            c.create_text(cx, H - 6, text="find rectangle centre",
                          fill=DIM, font=("Courier", 7))

        elif mode == "corner":
            ox, oy = 52, 102
            c.create_line(ox, 22, ox, oy, fill=GREEN, width=1)   # X face (vertical)
            c.create_line(ox, oy, 148, oy, fill=GREEN, width=1)  # Y face (horizontal)
            c.create_oval(ox - 3, oy - 3, ox + 3, oy + 3, outline=GREEN, fill=GREEN)
            arr(118, oy - 18, ox + 4, oy - 18)   # X probe: approach →left
            arr(ox + 18, 42,  ox + 18, oy - 4)   # Y probe: approach ↓down
            c.create_text(ox + 6, oy + 14, text="corner (probes +X +Y)",
                          fill=DIM, font=("Courier", 7), anchor="w")

        elif mode == "z":
            cx = W // 2
            c.create_line(22, 100, W - 22, 100, fill=GREEN, width=2)
            arr(cx, 20, cx, 94)
            c.create_text(cx + 14, 108, text="Z0", fill=GREEN, font=("Courier", 9, "bold"))
            c.create_text(cx, H - 6, text="set Z zero at surface",
                          fill=DIM, font=("Courier", 7))

    def _patch_probe_template(self, path: Path, overrides: dict[str, str]) -> list[str]:
        out = []
        for line in path.read_text().splitlines():
            m = self._PROBE_VAR_RE.match(line)
            if m and m.group(1) in overrides:
                comment = (m.group(3) or "").strip()
                suffix = f"  ; {comment}" if comment else ""
                out.append(f"#<{m.group(1)}> = {overrides[m.group(1)]}{suffix}")
            else:
                out.append(line)
        return out

    def _run_probe(self):
        if self.ser is None:
            messagebox.showwarning("Probe", "Not connected"); return
        if self._streaming:
            messagebox.showwarning("Probe", "Already streaming"); return
        tpl = self._probe_dir / f"{self._probe_mode}.nc"
        if not tpl.exists():
            messagebox.showerror("Probe", f"Template not found:\n{tpl}"); return
        overrides = {k: v.get() for k, v in self._probe_param_vars.items()}
        patched = self._patch_probe_template(tpl, overrides)
        self._loaded_lines = [strip_comments(ln).strip() for ln in patched
                              if strip_comments(ln).strip()]
        self._loaded_path = str(tpl)
        self._start_stream()

    def _build_position_map(self, parent):
        """Small floating-cross position map, lives inside the jog panel."""
        self._dro = tk.Canvas(parent, width=self._DRO_W, height=self._DRO_H,
                              bg=BLACK, highlightthickness=0, bd=0, relief="flat")
        self._dro.pack(anchor="nw")

        self._dro.create_rectangle(0, 0, self._DRO_W - 1, self._DRO_H - 1, outline=DIM, width=1)
        # Grid every 50mm
        for x in range(0, self._DRO_W + 1, 50):
            self._dro.create_line(x, 0, x, self._DRO_H, fill=DIM, dash=(2, 4))
        for y in range(0, self._DRO_H + 1, 50):
            self._dro.create_line(0, y, self._DRO_W, y, fill=DIM, dash=(2, 4))

        # Origin label + dot
        self._dro.create_text(3, self._DRO_H - 2, text="0,0",
                              fill=DIM, font=("Courier", 7), anchor="sw")
        self._dro.create_rectangle(0, self._DRO_H - 2, 2, self._DRO_H,
                                   fill=MID, outline="")

        # Floating cross — two short lines crossing at current position
        S = 6  # arm length in px
        self._dro_ch = self._dro.create_line(0, 0, 0, 0, fill=GREEN, width=1)
        self._dro_cv = self._dro.create_line(0, 0, 0, 0, fill=GREEN, width=1)

        self._update_dro()

    def _update_dro(self):
        x, y = self._mpos[0], self._mpos[1]
        cx = max(0, min(self._DRO_W, x))
        cy = self._DRO_H - max(0, min(self._DRO_H, y))  # flip Y (canvas Y down)
        S = 6
        self._dro.coords(self._dro_ch, cx - S, cy, cx + S, cy)
        self._dro.coords(self._dro_cv, cx, cy - S, cx, cy + S)

    def _build_sd_panel(self, parent):
        frame = tk.Frame(parent, bg=BLACK)
        frame.pack(side="left", fill="both", expand=True)

        hdr = tk.Frame(frame, bg=BLACK)
        hdr.pack(fill="x", padx=10, pady=(6, 2))
        label(hdr, "── SD CARD ──────────────", GREEN).pack(side="left")

        # File list + stream controls side by side
        mid = tk.Frame(frame, bg=BLACK)
        mid.pack(fill="both", expand=True, padx=10)
        parent = frame  # remap so remaining .pack() calls target the right frame

        # File list (left ~60%)
        lf = tk.Frame(mid, bg=BLACK)
        lf.pack(side="left", fill="both", expand=True)

        sb = tk.Scrollbar(lf, bg=DIM, troughcolor=BLACK, activebackground=GREEN,
                          relief="flat", bd=0, highlightthickness=0,
                          elementborderwidth=0)
        self._lb = tk.Listbox(lf, bg=BLACK, fg=MID, font=FONT_SM,
                              selectbackground=DIM, selectforeground=GREEN,
                              relief="flat", bd=0, highlightthickness=0,
                              activestyle="none", yscrollcommand=sb.set, height=6)
        sb.config(command=self._lb.yview)
        sb.pack(side="right", fill="y")
        self._lb.pack(side="left", fill="both", expand=True)
        self._lb.bind("<<ListboxSelect>>", self._on_sd_select)
        self._lb.bind("<Double-Button-1>", lambda _: self._run_sd())

        # SD controls (right)
        sd_ctrl = tk.Frame(mid, bg=BLACK, width=180)
        sd_ctrl.pack(side="right", fill="y", padx=(8, 0))
        sd_ctrl.pack_propagate(False)

        self._sd_status = label(sd_ctrl, "", MID, anchor="w")
        self._sd_status.pack(anchor="w", pady=(0, 4))

        ctk.CTkButton(sd_ctrl, text="[ ⟳ REFRESH ]", font=FONT_SM, width=140,
                      command=self._sd_refresh, **BTN).pack(fill="x", pady=1)
        ctk.CTkButton(sd_ctrl, text="[ ↑ UPLOAD ]",  font=FONT_SM, width=140,
                      command=self._sd_upload_dialog, **BTN).pack(fill="x", pady=1)

        sep(sd_ctrl, DIM)

        self._file_lbl = label(sd_ctrl, "NO FILE", MID, anchor="w")
        self._file_lbl.pack(anchor="w", pady=(4, 2))

        ctk.CTkButton(sd_ctrl, text="[ BROWSE ]",   font=FONT_SM, width=140,
                      command=self._browse, **BTN).pack(fill="x", pady=1)

        self._run_sd_btn = ctk.CTkButton(sd_ctrl, text="[ ▶ RUN SD ]", font=FONT_SM, width=140,
                                         command=self._run_sd, state="disabled", **BTN_HOT)
        self._run_sd_btn.pack(fill="x", pady=1)

        sep(sd_ctrl, DIM)

        self._start_btn = ctk.CTkButton(sd_ctrl, text="[ ▶ STREAM ]", font=FONT_SM, width=140,
                                        command=self._start_stream, state="disabled", **BTN_HOT)
        self._pause_btn = ctk.CTkButton(sd_ctrl, text="[ PAUSE ]",    font=FONT_SM, width=140,
                                        command=self._toggle_pause, **BTN)
        self._abort_btn = ctk.CTkButton(sd_ctrl, text="[ ABORT ]",    font=FONT_SM, width=140,
                                        command=self._abort_stream, **BTN_RED)
        for b in (self._start_btn, self._pause_btn, self._abort_btn):
            b.pack(fill="x", pady=1)

        self._sd_refresh()

    def _build_jog_panel(self, parent):
        frame = tk.Frame(parent, bg=BLACK)
        frame.pack(side="left", fill="both", expand=True)

        label(frame, "── JOG ──────────────────────────────────────────────", GREEN,
              anchor="w").pack(fill="x", padx=10, pady=(6, 4))

        body = tk.Frame(frame, bg=BLACK)
        body.pack(fill="both", expand=True, padx=10, pady=4)

        self._jog_mode_lbl = label(body, "HOLD TO MOVE  |  SHIFT: FAST  |  CAPSLOCK: Z", MID, anchor="w")
        self._jog_mode_lbl.pack(fill="x", pady=(0, 10))

        pads = tk.Frame(body, bg=BLACK)
        pads.pack(anchor="w")

        def jog_btn(parent, text, axis, direction, w=90, h=44, **pack_kw):
            """tk.Label styled as jog button — reliable press/release on macOS."""
            lbl = tk.Label(parent, text=text, font=FONT_SM, width=w//8, pady=h//8,
                           bg=BLACK, fg=GREEN, relief="flat",
                           highlightthickness=1, highlightbackground=DIM, cursor="hand2")
            lbl.bind("<ButtonPress-1>",   lambda e: self._jog_start(axis, direction, bool(e.state & 0x1)))
            lbl.bind("<ButtonRelease-1>", lambda e: self._jog_stop())
            lbl.bind("<Enter>", lambda e: lbl.config(highlightbackground=GREEN))
            lbl.bind("<Leave>", lambda e: lbl.config(highlightbackground=DIM))
            lbl.pack(**pack_kw)
            return lbl

        # XY cross
        xy = tk.Frame(pads, bg=BLACK)
        xy.pack(side="left")

        r0 = tk.Frame(xy, bg=BLACK); r0.pack()
        tk.Label(r0, width=11, bg=BLACK).pack(side="left", padx=2, pady=2)
        jog_btn(r0, "▲  Y+", "Y",  1, side="left", padx=2, pady=2)

        r1 = tk.Frame(xy, bg=BLACK); r1.pack()
        jog_btn(r1, "◀  X-", "X", -1, side="left", padx=2, pady=2)
        tk.Label(r1, text="·", font=FONT_LG, bg=BLACK, fg=DIM, width=11).pack(side="left", padx=2, pady=2)
        jog_btn(r1, "X+  ▶", "X",  1, side="left", padx=2, pady=2)

        r2 = tk.Frame(xy, bg=BLACK); r2.pack()
        tk.Label(r2, width=11, bg=BLACK).pack(side="left", padx=2, pady=2)
        jog_btn(r2, "▼  Y-", "Y", -1, side="left", padx=2, pady=2)

        # Z column
        z = tk.Frame(pads, bg=BLACK)
        z.pack(side="left", padx=(16, 0), anchor="center")
        label(z, "Z", GREEN).pack(pady=(0, 4))
        jog_btn(z, "▲  Z+", "Z",  1, w=60, pady=2, fill="x")
        jog_btn(z, "▼  Z-", "Z", -1, w=60, pady=2, fill="x")

        # Position map — sits to the right of the Z column
        map_col = tk.Frame(body, bg=BLACK)
        map_col.pack(side="left", padx=(20, 0), anchor="n")
        self._build_position_map(map_col)

        # Keyboard bindings
        for seq in ("<KeyPress-Up>", "<KeyPress-Down>", "<KeyPress-Left>", "<KeyPress-Right>"):
            self.bind(seq, self._jog_key_press)
        for seq in ("<KeyRelease-Up>", "<KeyRelease-Down>", "<KeyRelease-Left>", "<KeyRelease-Right>"):
            self.bind(seq, self._jog_key_release)
        # Shift updates speed mid-jog without stopping
        for seq in ("<KeyPress-Shift_L>", "<KeyPress-Shift_R>"):
            self.bind(seq, lambda e: self._jog_set_rapid(True))
        for seq in ("<KeyRelease-Shift_L>", "<KeyRelease-Shift_R>"):
            self.bind(seq, lambda e: self._jog_set_rapid(False))

    # ── Terminal toggle ────────────────────────────────────────────────────────
    def _toggle_term(self):
        self._term_visible = not self._term_visible
        if self._term_visible:
            self._term_panel.pack(side="left", fill="y", before=self._term_panel.master.winfo_children()[1])
            self._term_toggle.configure(text="[ TERM ▼ ]")
        else:
            self._term_panel.pack_forget()
            self._term_toggle.configure(text="[ TERM ▶ ]")

    # ── Ports ──────────────────────────────────────────────────────────────────
    def _refresh_ports(self):
        ports = [p.device for p in comports()]
        self._port_menu.configure(values=ports)
        if ports and self._port_var.get() not in ports:
            self._port_var.set(ports[0])

    # ── Connection ─────────────────────────────────────────────────────────────
    def _toggle_connect(self):
        self._disconnect() if self.ser else self._connect()

    def _connect(self):
        port = self._port_var.get()
        if not port:
            messagebox.showerror("NO PORT", "Select a serial port first."); return
        try:
            self.ser = serial.Serial(port, BAUD, timeout=SERIAL_TIMEOUT)
        except serial.SerialException as e:
            messagebox.showerror("CONNECTION FAILED", str(e)); self.ser = None; return
        self._reader_stop.clear(); self._reader_pause.set()
        threading.Thread(target=self._reader_loop, name="reader", daemon=True).start()
        self._append(f"=== CONNECTED  {port}  @  {BAUD} BAUD ===", "ok")
        self._apply_state()

    def _disconnect(self):
        if self._streaming:
            self._abort_stream(); time.sleep(0.3)
        self._reader_stop.set()
        if self.ser:
            try: self.ser.close()
            except serial.SerialException: pass
            self.ser = None
        self._append("=== DISCONNECTED ===", "status")
        self._apply_state()

    # ── Serial I/O ─────────────────────────────────────────────────────────────
    def _write_line(self, line: str):
        if self.ser is None: return
        with self._write_lock:
            self.ser.write((line.strip() + "\n").encode()); self.ser.flush()

    def _write_raw(self, data: bytes):
        if self.ser is None: return
        with self._write_lock:
            self.ser.write(data); self.ser.flush()

    def _reader_loop(self):
        buf = b""
        while not self._reader_stop.is_set():
            self._reader_pause.wait()
            try:
                chunk = self.ser.read(1)
            except (serial.SerialException, OSError):
                self._rx_queue.put(("__disconnect__", "")); return
            if not chunk: continue
            buf += chunk
            if chunk == b"\n":
                line = buf.decode(errors="replace").strip(); buf = b""
                if line: self._rx_queue.put(("line", line))

    # ── Capture ────────────────────────────────────────────────────────────────
    def capture_until_ok(self, cmd: str, timeout: float = CAPTURE_TIMEOUT) -> list[str]:
        self._cap_lines = []; self._cap_done.clear(); self._cap_active = True
        self._write_line(cmd); self._cap_done.wait(timeout=timeout)
        self._cap_active = False
        return list(self._cap_lines)

    # ── Drain ──────────────────────────────────────────────────────────────────
    def _drain(self):
        try:
            while True:
                kind, payload = self._rx_queue.get_nowait()
                if kind == "__disconnect__":
                    self._append("=== CONNECTION LOST ===", "error")
                    self.ser = None; self._streaming = False; self._apply_state(); break
                if kind == "__stream_done__":
                    self._append(f"=== {payload.upper()} ===", "ok")
                    self._streaming = False; self._apply_state(); continue
                if kind == "__stream_error__":
                    self._append(f"!!! {payload.upper()}", "error")
                    self._streaming = False; self._apply_state(); continue
                if kind == "__m0_pause__":
                    self._append(f">>> M0 PAUSE  [{payload}]  PRESS RESUME", "pause_banner")
                    self.bell(); self._pause_btn.configure(text="[ RESUME ]")
                    self._status_bar.configure(text=f"OPERATOR HOLD  {payload}", text_color=AMBER); continue
                if kind == "__progress__":
                    self._status_bar.configure(text=f"STREAMING  {payload}", text_color=GREEN); continue
                line = payload
                if self._cap_active:
                    if line.strip().lower() == "ok":
                        self._cap_active = False; self._cap_done.set()
                    else:
                        self._cap_lines.append(line)
                if self._streaming:
                    low = line.lower()
                    if low == "ok" or low.startswith("error") or low.startswith("alarm"):
                        self._ack_queue.put(line)
                if line.startswith("<"):
                    self._parse_status(line)
                self._append(line, line_tag(line))
        except queue.Empty:
            pass
        self.after(50, self._drain)

    def _poll_status(self):
        if self.ser:
            self.ser.write(b"?")
        self.after(200, self._poll_status)

    def _parse_status(self, line: str):
        m = self._STATUS_RE.match(line)
        if not m: return
        px, py, pz = float(m.group(1)), float(m.group(2)), float(m.group(3))
        # If WCO provided, it's WPos — convert to MPos
        if m.group(4) is not None:
            px += float(m.group(4))
            py += float(m.group(5))
            pz += float(m.group(6))
        self._mpos = [px, py, pz]
        self._update_dro()

    # ── Terminal ───────────────────────────────────────────────────────────────
    def _append(self, text: str, tag: str = "default"):
        self._term.configure(state="normal")
        self._term.insert("end", text + "\n", tag)
        self._term.see("end")
        self._term.configure(state="disabled")

    def _send_cmd(self):
        line = self._cmd_var.get().strip()
        if not line or self.ser is None: return
        if self._streaming:
            messagebox.showwarning("BUSY", "Pause the stream first."); return
        self._cmd_history.append(line); self._cmd_hist_idx = -1
        self._cmd_var.set(""); self._append(f"> {line}", "tx"); self._write_line(line)

    def _history_up(self, _event):
        if not self._cmd_history: return
        self._cmd_hist_idx = min(self._cmd_hist_idx + 1, len(self._cmd_history) - 1)
        self._cmd_var.set(self._cmd_history[-(self._cmd_hist_idx + 1)])

    # ── SD Card ────────────────────────────────────────────────────────────────
    def _sd_refresh(self):
        self._sd_status.configure(text="QUERYING...", text_color=AMBER)
        threading.Thread(target=self._sd_do_refresh, daemon=True).start()

    def _sd_do_refresh(self):
        if self.ser is None:
            self.after(0, lambda: self._sd_status.configure(text="NOT CONNECTED", text_color=RED))
            return
        raw   = self.capture_until_ok("$SD/List", timeout=SD_QUERY_TIMEOUT)
        files = [n for l in raw if (n := parse_sd_filename(l)) and is_gcode_file(n)]
        self.after(0, lambda: self._sd_populate(files))

    def _sd_populate(self, files: list[str]):
        history = load_history()
        known   = sorted([(f, history[f]) for f in files if f in history], key=lambda x: x[1], reverse=True)
        unknown = sorted(f for f in files if f not in history)
        ordered = [f for f, _ in known] + unknown
        self._lb.delete(0, "end")
        for f in ordered:
            self._lb.insert("end", f"  {f.upper()}{' [*]' if f in history else ''}")
        n = len(ordered)
        self._sd_status.configure(
            text=f"{n} FILE{'S' if n != 1 else ''}" if n else "NO FILES FOUND",
            text_color=MID if n else AMBER,
        )

    def _on_sd_select(self, _=None):
        has = bool(self._lb.curselection())
        self._run_sd_btn.configure(state="normal" if has else "disabled")

    def _sd_selected(self) -> Optional[str]:
        sel = self._lb.curselection()
        if not sel: return None
        return self._lb.get(sel[0]).strip().removesuffix("[*]").strip().lower()

    def _run_sd(self):
        name = self._sd_selected()
        if not name: return
        if messagebox.askyesno("RUN ON SD", f"Execute  {name}  on SD card?"):
            self._append(f"=== SD RUN: {name.upper()} ===", "msg")
            self._write_line(f"$SD/Run={name}")

    def _sd_upload_dialog(self):
        path = filedialog.askopenfilename(
            title="Choose G-code file to upload",
            filetypes=[("G-code", "*.nc *.gcode *.tap *.ngc"), ("All files", "*.*")],
        )
        if not path: return
        dest = tkinter.simpledialog.askstring(
            "DESTINATION", "Filename on SD card:", initialvalue=Path(path).name)
        if not dest: return
        self._sd_status.configure(text=f"UPLOADING {dest.upper()}...", text_color=AMBER)
        def worker():
            self.sd_upload(path, dest)
            self.after(800, self._sd_refresh)
        threading.Thread(target=worker, daemon=True).start()

    # ── File Streaming ─────────────────────────────────────────────────────────
    def _browse(self):
        path = filedialog.askopenfilename(
            title="Select G-code file",
            filetypes=[("G-code", "*.nc *.gcode *.tap *.ngc"), ("All files", "*.*")],
        )
        if not path: return
        try:
            lines = [l.rstrip("\n") for l in Path(path).read_text().splitlines()
                     if l.strip() and not l.strip().startswith(";")]
        except IOError as e:
            messagebox.showerror("READ ERROR", str(e)); return
        self._loaded_path = path; self._loaded_lines = lines
        name = Path(path).name.upper()
        self._file_lbl.configure(text=f"{name}\n({len(lines)} LINES)", text_color=GREEN)
        self._append(f"=== LOADED  {name}  ({len(lines)} LINES) ===", "ok")
        self._apply_state()

    def _start_stream(self):
        if not self._loaded_lines or self.ser is None: return
        self._stream_abort.clear(); self._stream_paused.set()
        self._streaming = True; self._apply_state()
        threading.Thread(target=self._stream_worker, name="streamer", daemon=True).start()

    def _stream_worker(self):
        total = len(self._loaded_lines)
        for i, line in enumerate(self._loaded_lines):
            self._stream_paused.wait()
            if self._stream_abort.is_set():
                self._rx_queue.put(("__stream_done__", f"Aborted at line {i}/{total}")); return
            self._rx_queue.put(("line", f"> {line}")); self._write_line(line)
            try:
                while True:
                    resp = self._ack_queue.get(timeout=60); low = resp.lower()
                    if low == "ok": break
                    if low.startswith("error") or low.startswith("alarm"):
                        self._rx_queue.put(("__stream_error__", f"Stream error: {resp}")); return
            except queue.Empty:
                self._rx_queue.put(("__stream_error__", "Timeout waiting for ok")); return
            if is_m0(line):
                self._stream_paused.clear()
                self._rx_queue.put(("__m0_pause__", f"{i+1}/{total}"))
                self._stream_paused.wait()
            if i % 5 == 0 or i == total - 1:
                self._rx_queue.put(("__progress__", f"{i+1}/{total}"))
        self._rx_queue.put(("__stream_done__", f"Complete — {total} lines sent"))

    def _toggle_pause(self):
        if not self._streaming: return
        if self._stream_paused.is_set():
            self._stream_paused.clear()
            self._pause_btn.configure(text="[ RESUME ]")
            self._status_bar.configure(text="PAUSED", text_color=AMBER)
        else:
            self._stream_paused.set()
            self._pause_btn.configure(text="[ PAUSE ]")

    def _abort_stream(self):
        self._stream_abort.set(); self._stream_paused.set()

    # ── Jogging ────────────────────────────────────────────────────────────────
    # Pulse interval in ms. Distance per pulse is derived from feed so motion
    # is continuous — pulses chain together in the planner with no gaps.
    # 0x85 on release cancels the in-progress pulse instantly.
    _JOG_INTERVAL = 150  # ms
    _JOG_FEED_SLOW = 200
    _JOG_FEED_FAST = 1000

    def _jog_start(self, axis: str, direction: int, rapid: bool = False):
        if self.ser is None: return
        already = self._jog_active_axis is not None
        self._jog_active_axis = axis
        self._jog_active_dir  = direction
        self._jog_rapid       = rapid
        self._jog_mode_lbl.configure(
            text=f"MOVING  {axis}{'+' if direction > 0 else '-'}  |  "
                 f"{'FAST' if rapid else 'SLOW'}",
            text_color=GREEN,
        )
        if not already:
            self._jog_pulse()

    def _jog_pulse(self):
        if self._jog_active_axis is None or self.ser is None: return
        feed = self._JOG_FEED_FAST if self._jog_rapid else self._JOG_FEED_SLOW
        dist = round(feed * self._JOG_INTERVAL / 60000, 4) * self._jog_active_dir
        sign = "+" if dist >= 0 else ""
        cmd  = f"$J=G91 G21 {self._jog_active_axis}{sign}{dist} F{feed}\n"
        with self._write_lock:
            self.ser.write(cmd.encode())
        self.after(self._JOG_INTERVAL, self._jog_pulse)

    def _jog_stop(self):
        self._jog_active_axis = None
        self._jog_active_dir  = None
        if self.ser:
            self.ser.write(b"\x85")  # real-time cancel — no lock, bypasses buffer
        self._jog_mode_lbl.configure(
            text="HOLD TO MOVE  |  SHIFT: FAST  |  CAPSLOCK: Z", text_color=MID)

    def _jog_set_rapid(self, rapid: bool):
        """Update speed mid-jog (Shift press/release)."""
        self._jog_rapid = rapid
        if self._jog_active_axis:
            self._jog_mode_lbl.configure(
                text=f"MOVING  {self._jog_active_axis}"
                     f"{'+' if self._jog_active_dir and self._jog_active_dir > 0 else '-'}"
                     f"  |  {'FAST' if rapid else 'SLOW'}")

    def _jog_key_press(self, event):
        if str(self.focus_get()) == str(self._cmd_entry): return
        if self.ser is None: return
        if event.keysym in self._keys_down: return  # suppress OS key-repeat
        self._keys_down.add(event.keysym)
        rapid  = bool(event.state & 0x1)
        z_mode = bool(event.state & 0x2)
        mapping = ({"Up": ("Z", 1), "Down": ("Z", -1)} if z_mode else
                   {"Up": ("Y", 1), "Down": ("Y", -1), "Left": ("X", -1), "Right": ("X", 1)})
        if event.keysym in mapping:
            self._jog_start(*mapping[event.keysym], rapid=rapid)

    def _jog_key_release(self, event):
        self._keys_down.discard(event.keysym)
        if not self._keys_down:
            self._jog_stop()

    # ── Quick commands ─────────────────────────────────────────────────────────
    def _send_cmd(self, cmd: str):
        if self.ser is None: return
        self._write_line(cmd)
        self._append(f"> {cmd}", "tx")

    # ── Reset MCU ──────────────────────────────────────────────────────────────
    def _reset_mcu(self):
        if self.ser is None: return
        self._append("=== MCU RESET ===", "msg")
        self.ser.rts = True; self.ser.dtr = False; time.sleep(1); self.ser.rts = False

    # ── State ──────────────────────────────────────────────────────────────────
    def _apply_state(self):
        connected = self.ser is not None
        streaming = self._streaming
        has_file  = bool(self._loaded_lines)

        self._conn_btn.configure(
            text="[ DISCONNECT ]" if connected else "[ CONNECT ]",
            **(BTN_RED if connected else BTN_HOT),
        )
        self._hdr_status.configure(
            text=f"[ ONLINE  {self._port_var.get()} ]" if connected else "[ OFFLINE ]",
            text_color=GREEN if connected else MID,
        )

        def s(w, on): w.configure(state="normal" if on else "disabled")
        s(self._start_btn, connected and has_file and not streaming)
        s(self._pause_btn, streaming)
        s(self._abort_btn, streaming)
        self._cmd_entry.config(state="normal" if (connected and not streaming) else "disabled")

        if not streaming:
            self._pause_btn.configure(text="[ PAUSE ]")
            self._status_bar.configure(text="READY" if connected else "", text_color=MID)

    # ── XModem Upload ──────────────────────────────────────────────────────────
    def sd_upload(self, local_path: str, dest_name: str):
        self._append(f"=== UPLOADING  {Path(local_path).name.upper()}  ->  {dest_name.upper()} ===", "msg")
        self._reader_pause.clear(); time.sleep(0.15)
        self.ser.reset_input_buffer(); self.ser.reset_output_buffer()
        dest_name = dest_name.lstrip("/")
        self._write_line(f"$Xmodem/Receive=/sd/{dest_name}")
        time.sleep(XMODEM_RECEIVE_DELAY)

        def getc(size, timeout=1):
            self.ser.timeout = timeout; d = self.ser.read(size); return d or None
        def putc(data, timeout=1):
            return self.ser.write(data) or None

        success = False
        try:
            with open(local_path, "rb") as f:
                success = XMODEM(getc, putc).send(f, retry=XMODEM_RETRY_COUNT)
        except (IOError, OSError) as e:
            self._rx_queue.put(("line", f"!!! UPLOAD ERROR: {e}"))
        finally:
            time.sleep(0.3); self.ser.reset_input_buffer()
            self.ser.timeout = SERIAL_TIMEOUT; self._reader_pause.set()

        if success:
            self._rx_queue.put(("line", f"=== UPLOAD COMPLETE: {dest_name.upper()} ==="))
            h = load_history(); h[dest_name] = datetime.now().isoformat(); save_history(h)
        else:
            self._rx_queue.put(("line", "!!! XMODEM TRANSFER FAILED"))

    def _on_close(self):
        if self.ser: self._disconnect()
        self.destroy()


if __name__ == "__main__":
    FluidNCApp().mainloop()
