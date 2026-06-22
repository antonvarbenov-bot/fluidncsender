#!/usr/bin/env python3
"""FluidNC Sender v3 - Enhanced CNC Controller UI"""

from __future__ import annotations
import json
import queue
import threading
import time
import tkinter as tk
import tkinter.simpledialog
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, font, messagebox, scrolledtext, ttk
from typing import Callable, Optional

import serial
from serial.tools.list_ports import comports
from xmodem import XMODEM

# ── Application Constants ──────────────────────────────────────────────────────
APP_NAME = "FluidNC Sender"
BAUD = 115200
HISTORY = Path.home() / ".fluidnc_sender" / "sd_history.json"
GCODE_EXTS = {".nc", ".gcode", ".tap", ".ngc", ".gc", ".cnc"}

# Serial communication timeouts
SERIAL_TIMEOUT = 1
CAPTURE_TIMEOUT = 6.0
SD_QUERY_TIMEOUT = 10
SD_SHOW_TIMEOUT = 15
XMODEM_RECEIVE_DELAY = 0.8
XMODEM_RETRY_COUNT = 8

# UI Colors (GitHub Dark Theme)
BG = "#0d1117"
BG2 = "#161b22"
FG = "#c9d1d9"
BORDER = "#30363d"
C_OK = "#3fb950"
C_ERROR = "#f85149"
C_STATUS = "#8b949e"
C_TX = "#58a6ff"
C_MSG = "#d29922"
C_ACCENT = "#238636"
C_DANGER = "#b91c1c"

# Button styling constants
BUTTON_PADDING = {"padx": 8, "pady": 2}
BUTTON_PADDING_LG = {"padx": 10, "pady": 2}


# ── Helper Functions ───────────────────────────────────────────────────────────
def line_tag(line: str) -> str:
    """Determine the display tag/color for a serial response line."""
    s = line.strip()
    if s == "ok":
        return "ok"
    if s.startswith("error") or s.startswith("ALARM"):
        return "error"
    if s.startswith("<"):
        return "status"
    if "MSG:ERR" in s:
        return "error"
    if "MSG:" in s:
        return "msg"
    return "default"


def load_history() -> dict:
    """Load upload history from disk."""
    if not HISTORY.exists():
        return {}
    try:
        return json.loads(HISTORY.read_text())
    except (json.JSONDecodeError, IOError):
        return {}


def save_history(h: dict) -> None:
    """Save upload history to disk."""
    try:
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        HISTORY.write_text(json.dumps(h, indent=2))
    except IOError:
        pass  # Silently ignore history save failures


def strip_comments(line: str) -> str:
    """Remove G-code comments (both parentheses and semicolon style)."""
    out, depth = [], 0
    for ch in line:
        if ch == "(":
            depth += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            continue
        if depth == 0:
            if ch == ";":
                break
            out.append(ch)
    return "".join(out)


def is_m0(line: str) -> bool:
    """Check if line contains M0/M00/M1/M01 (program stop/pause)."""
    return any(t in strip_comments(line).upper().split() for t in ("M0", "M00", "M1", "M01"))


def is_gcode_file(name: str) -> bool:
    """Check if filename is a G-code file."""
    path = Path(name)
    return path.suffix.lower() in GCODE_EXTS and not path.name.startswith(".")


# ── UI Helper ──────────────────────────────────────────────────────────────────
def create_button(parent: tk.Widget, text: str, command: Callable, **kwargs) -> tk.Button:
    """Create a styled button with default theming."""
    defaults = {
        "relief": "flat",
        "font": kwargs.pop("font", None),
        "cursor": "hand2",
        "bg": BG,
        "fg": FG,
    }
    defaults.update(kwargs)
    return tk.Button(parent, text=text, command=command, **defaults)


# ── Main Application ──────────────────────────────────────────────────────────
class FluidNCApp(tk.Tk):
    """Main FluidNC Sender application."""

    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("860x620")
        self.minsize(640, 420)
        self.configure(bg=BG)

        # Serial connection
        self.ser: Optional[serial.Serial] = None
        self._write_lock = threading.Lock()

        # Communication queues
        self._rx_queue: queue.Queue[tuple] = queue.Queue()
        self._ack_queue: queue.Queue[str] = queue.Queue()

        # Reader thread control
        self._reader_stop = threading.Event()
        self._reader_pause = threading.Event()
        self._reader_pause.set()

        # Capture mode (for SD card queries)
        self._cap_lines: list[str] = []
        self._cap_done = threading.Event()
        self._cap_active = False

        # Streaming state
        self._streaming = False
        self._stream_paused = threading.Event()
        self._stream_paused.set()
        self._stream_abort = threading.Event()
        self._loaded_path: Optional[str] = None
        self._loaded_lines: list[str] = []

        # Command history
        self._cmd_history: list[str] = []
        self._cmd_hist_idx = -1

        self._build_widgets()
        self._apply_state()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._drain)

    def _build_widgets(self) -> None:
        """Build the complete UI."""
        mono = font.Font(family="Menlo", size=11)
        mono_sm = font.Font(family="Menlo", size=10)

        # ── Top bar (port selection, connect button) ──
        bar = tk.Frame(self, bg=BG2, pady=6, padx=10)
        bar.pack(fill="x")

        tk.Label(bar, text="Port", bg=BG2, fg=FG, font=mono_sm).pack(side="left")
        self._port_var = tk.StringVar()
        self._port_cb = ttk.Combobox(
            bar, textvariable=self._port_var, width=26, state="readonly"
        )
        self._port_cb.pack(side="left", padx=4)
        ttk.Button(bar, text="⟳", command=self._refresh_ports).pack(side="left")

        self._conn_btn = tk.Button(
            bar,
            text="Connect",
            command=self._toggle_connect,
            bg=C_ACCENT,
            fg="white",
            relief="flat",
            **BUTTON_PADDING_LG,
            font=mono_sm,
            cursor="hand2",
        )
        self._conn_btn.pack(side="left", padx=8)

        self._conn_lbl = tk.Label(bar, text="● Disconnected", fg=C_STATUS, bg=BG2, font=mono_sm)
        self._conn_lbl.pack(side="left")

        create_button(
            bar,
            "Reset MCU",
            self._reset_mcu,
            bg=BG,
            fg=FG,
            font=mono_sm,
            **BUTTON_PADDING,
        ).pack(side="right", padx=4)

        create_button(
            bar,
            "SD Card",
            self._open_sd_window,
            bg=BG,
            fg=FG,
            font=mono_sm,
            **BUTTON_PADDING,
        ).pack(side="right")

        # ── File/Stream bar ──
        fbar = tk.Frame(self, bg=BG, pady=4, padx=10)
        fbar.pack(fill="x")

        self._file_lbl = tk.Label(
            fbar, text="No file loaded", fg=C_STATUS, bg=BG, font=mono_sm, anchor="w"
        )
        self._file_lbl.pack(side="left", fill="x", expand=True)

        self._abort_btn = tk.Button(
            fbar,
            text="Abort",
            command=self._abort_stream,
            bg=C_DANGER,
            fg="black",
            relief="flat",
            **BUTTON_PADDING,
            font=mono_sm,
            cursor="hand2",
        )
        self._abort_btn.pack(side="right", padx=2)

        self._pause_btn = tk.Button(
            fbar,
            text="Pause",
            command=self._toggle_pause,
            bg=BG2,
            fg=FG,
            relief="flat",
            **BUTTON_PADDING,
            font=mono_sm,
            cursor="hand2",
        )
        self._pause_btn.pack(side="right", padx=2)

        self._start_btn = tk.Button(
            fbar,
            text="▶  Stream file",
            command=self._start_stream,
            bg=C_ACCENT,
            fg="white",
            relief="flat",
            **BUTTON_PADDING_LG,
            font=mono_sm,
            cursor="hand2",
        )
        self._start_btn.pack(side="right", padx=2)

        create_button(
            fbar,
            "Browse…",
            self._browse,
            bg=BG2,
            fg=FG,
            font=mono_sm,
            **BUTTON_PADDING,
        ).pack(side="right", padx=4)

        # ── Status bar ──
        self._status_bar = tk.Label(
            self, text="", bg=BG2, fg=C_STATUS, font=mono_sm, anchor="w", padx=10, pady=3
        )
        self._status_bar.pack(fill="x")

        # ── Terminal output ──
        self._term = scrolledtext.ScrolledText(
            self,
            bg=BG,
            fg=FG,
            font=mono,
            insertbackground=FG,
            state="disabled",
            wrap="word",
            relief="flat",
            selectbackground="#264f78",
        )
        self._term.pack(fill="both", expand=True)

        # Configure text tags for different message types
        for tag, color in [
            ("ok", C_OK),
            ("error", C_ERROR),
            ("status", C_STATUS),
            ("tx", C_TX),
            ("msg", C_MSG),
            ("default", FG),
        ]:
            self._term.tag_configure(tag, foreground=color)
        self._term.tag_configure(
            "pause_banner", foreground=C_MSG, font=font.Font(family="Menlo", size=11, weight="bold")
        )

        # ── Command entry ──
        ebar = tk.Frame(self, bg=BG2, pady=6, padx=10)
        ebar.pack(fill="x")
        tk.Label(ebar, text=">", fg=C_TX, bg=BG2, font=mono).pack(side="left")
        self._cmd_var = tk.StringVar()
        self._cmd_entry = tk.Entry(
            ebar,
            textvariable=self._cmd_var,
            bg=BG,
            fg=FG,
            insertbackground=FG,
            font=mono,
            relief="flat",
            highlightthickness=1,
            highlightcolor=C_TX,
            highlightbackground=BORDER,
        )
        self._cmd_entry.pack(side="left", fill="x", expand=True, padx=6)
        self._cmd_entry.bind("<Return>", lambda _: self._send_cmd())
        self._cmd_entry.bind("<Up>", self._history_up)

        tk.Button(
            ebar,
            text="Send",
            command=self._send_cmd,
            bg=C_ACCENT,
            fg="white",
            relief="flat",
            **BUTTON_PADDING_LG,
            font=mono_sm,
            cursor="hand2",
        ).pack(side="right")

        self._refresh_ports()

    # ── Serial Port Management ─────────────────────────────────────────────────
    def _refresh_ports(self) -> None:
        """Refresh available serial ports."""
        ports = [p.device for p in comports()]
        self._port_cb["values"] = ports
        if ports and not self._port_var.get():
            self._port_var.set(ports[0])

    # ── Connection Management ──────────────────────────────────────────────────
    def _toggle_connect(self) -> None:
        """Toggle serial connection."""
        if self.ser is None:
            self._connect()
        else:
            self._disconnect()

    def _connect(self) -> None:
        """Establish serial connection."""
        port = self._port_var.get()
        if not port:
            messagebox.showerror("No port", "Select a serial port first.")
            return

        try:
            self.ser = serial.Serial(port, BAUD, timeout=SERIAL_TIMEOUT)
        except serial.SerialException as e:
            messagebox.showerror("Connection failed", str(e))
            self.ser = None
            return

        self._reader_stop.clear()
        self._reader_pause.set()
        threading.Thread(target=self._reader_loop, name="reader", daemon=True).start()
        self._append(f"=== Connected {port} @ {BAUD} ===", "ok")
        self._apply_state()

    def _disconnect(self) -> None:
        """Close serial connection."""
        if self._streaming:
            self._abort_stream()
            time.sleep(0.3)

        self._reader_stop.set()
        if self.ser:
            try:
                self.ser.close()
            except serial.SerialException:
                pass
            self.ser = None

        self._append("=== Disconnected ===", "status")
        self._apply_state()

    # ── Serial I/O ────────────────────────────────────────────────────────────
    def _write_line(self, line: str) -> None:
        """Send a G-code line."""
        if self.ser is None:
            return
        with self._write_lock:
            self.ser.write((line.strip() + "\n").encode())
            self.ser.flush()

    def _write_raw(self, data: bytes) -> None:
        """Send raw bytes."""
        if self.ser is None:
            return
        with self._write_lock:
            self.ser.write(data)
            self.ser.flush()

    def _reader_loop(self) -> None:
        """Background thread: read serial data and queue it."""
        buf = b""
        while not self._reader_stop.is_set():
            self._reader_pause.wait()
            try:
                chunk = self.ser.read(1)
            except (serial.SerialException, OSError):
                self._rx_queue.put(("__disconnect__", ""))
                return

            if not chunk:
                continue

            buf += chunk
            if chunk == b"\n":
                line = buf.decode(errors="replace").strip()
                buf = b""
                if line:
                    self._rx_queue.put(("line", line))

    # ── Capture Helper (for SD card queries) ───────────────────────────────────
    def capture_until_ok(self, cmd: str, timeout: float = CAPTURE_TIMEOUT) -> list[str]:
        """Send command and capture all output lines until 'ok' is received."""
        self._cap_lines = []
        self._cap_done.clear()
        self._cap_active = True
        self._write_line(cmd)
        self._cap_done.wait(timeout=timeout)
        self._cap_active = False
        return list(self._cap_lines)

    # ── Message Drain (UI update loop) ─────────────────────────────────────────
    def _drain(self) -> None:
        """Process queued messages from reader and streaming threads."""
        try:
            while True:
                kind, payload = self._rx_queue.get_nowait()

                if kind == "__disconnect__":
                    self._append("=== Connection lost ===", "error")
                    self.ser = None
                    self._streaming = False
                    self._apply_state()
                    break

                if kind == "__stream_done__":
                    self._append(f"=== {payload} ===", "ok")
                    self._streaming = False
                    self._apply_state()
                    continue

                if kind == "__stream_error__":
                    self._append(f"!!! {payload}", "error")
                    self._streaming = False
                    self._apply_state()
                    continue

                if kind == "__m0_pause__":
                    self._append(f"⏸  M0 — action needed, then press Resume  [{payload}]", "pause_banner")
                    self.bell()
                    self._pause_btn.config(text="Resume")
                    self._status_bar.config(text=f"Waiting for operator  {payload}", fg=C_MSG)
                    continue

                if kind == "__progress__":
                    self._status_bar.config(text=f"Streaming  {payload}", fg=C_OK)
                    continue

                # Regular serial line
                line = payload

                # Capture mode: collect lines for SD queries
                if self._cap_active:
                    if line.strip().lower() == "ok":
                        self._cap_active = False
                        self._cap_done.set()
                    else:
                        self._cap_lines.append(line)

                # Stream acknowledgment: look for ok/error/alarm responses
                if self._streaming:
                    low = line.lower()
                    if low == "ok" or low.startswith("error") or low.startswith("alarm"):
                        self._ack_queue.put(line)

                self._append(line, line_tag(line))

        except queue.Empty:
            pass

        self.after(50, self._drain)

    # ── Terminal Display ───────────────────────────────────────────────────────
    def _append(self, text: str, tag: str = "default") -> None:
        """Append text to terminal with optional tag/color."""
        self._term.configure(state="normal")
        self._term.insert("end", text + "\n", tag)
        self._term.see("end")
        self._term.configure(state="disabled")

    # ── Command Input ──────────────────────────────────────────────────────────
    def _send_cmd(self) -> None:
        """Send user-entered command."""
        line = self._cmd_var.get().strip()
        if not line or self.ser is None:
            return
        if self._streaming:
            messagebox.showwarning("Busy", "Pause the stream first.")
            return

        self._cmd_history.append(line)
        self._cmd_hist_idx = -1
        self._cmd_var.set("")
        self._append(f"> {line}", "tx")
        self._write_line(line)

    def _history_up(self, _event) -> None:
        """Retrieve previous command from history."""
        if not self._cmd_history:
            return
        self._cmd_hist_idx = min(self._cmd_hist_idx + 1, len(self._cmd_history) - 1)
        self._cmd_var.set(self._cmd_history[-(self._cmd_hist_idx + 1)])

    # ── File Streaming ────────────────────────────────────────────────────────
    def _browse(self) -> None:
        """Browse and load a G-code file."""
        path = filedialog.askopenfilename(
            title="Select G-code file",
            filetypes=[("G-code", "*.nc *.gcode *.tap *.ngc"), ("All files", "*.*")],
        )
        if not path:
            return

        try:
            lines = [
                l.rstrip("\n")
                for l in Path(path).read_text().splitlines()
                if l.strip() and not l.strip().startswith(";")
            ]
        except IOError as e:
            messagebox.showerror("Read error", f"Could not read file: {e}")
            return

        self._loaded_path = path
        self._loaded_lines = lines
        name = Path(path).name
        self._file_lbl.config(text=f"{name}  ({len(lines)} lines)", fg=FG)
        self._append(f"=== Loaded {name} ({len(lines)} lines) ===", "ok")
        self._apply_state()

    def _start_stream(self) -> None:
        """Start streaming loaded G-code file."""
        if not self._loaded_lines or self.ser is None:
            return

        self._stream_abort.clear()
        self._stream_paused.set()
        self._streaming = True
        self._apply_state()
        threading.Thread(target=self._stream_worker, name="streamer", daemon=True).start()

    def _stream_worker(self) -> None:
        """Background thread: stream G-code lines and wait for responses."""
        total = len(self._loaded_lines)
        for i, line in enumerate(self._loaded_lines):
            self._stream_paused.wait()

            if self._stream_abort.is_set():
                self._rx_queue.put(("__stream_done__", f"Aborted at line {i}/{total}"))
                return

            self._rx_queue.put(("line", f"> {line}"))
            self._write_line(line)

            try:
                while True:
                    resp = self._ack_queue.get(timeout=60)
                    low = resp.lower()
                    if low == "ok":
                        break
                    if low.startswith("error") or low.startswith("alarm"):
                        self._rx_queue.put(("__stream_error__", f"Stream error: {resp}"))
                        return
            except queue.Empty:
                self._rx_queue.put(("__stream_error__", "Timeout waiting for ok"))
                return

            # Pause on M0 (program pause)
            if is_m0(line):
                self._stream_paused.clear()
                self._rx_queue.put(("__m0_pause__", f"{i+1}/{total}"))
                self._stream_paused.wait()

            # Report progress periodically
            if i % 5 == 0 or i == total - 1:
                self._rx_queue.put(("__progress__", f"{i+1}/{total}"))

        self._rx_queue.put(("__stream_done__", f"Complete — {total} lines sent"))

    def _toggle_pause(self) -> None:
        """Toggle stream pause."""
        if not self._streaming:
            return

        if self._stream_paused.is_set():
            self._stream_paused.clear()
            self._pause_btn.config(text="Resume")
            self._status_bar.config(text="Paused", fg=C_MSG)
        else:
            self._stream_paused.set()
            self._pause_btn.config(text="Pause")

    def _abort_stream(self) -> None:
        """Abort the current stream."""
        self._stream_abort.set()
        self._stream_paused.set()

    # ── Reset MCU ──────────────────────────────────────────────────────────────
    def _reset_mcu(self) -> None:
        """Reset the MCU via RTS/DTR."""
        if self.ser is None:
            return
        self._append("=== Resetting MCU ===", "msg")
        self.ser.rts = True
        self.ser.dtr = False
        time.sleep(1)
        self.ser.rts = False

    # ── UI State Management ────────────────────────────────────────────────────
    def _apply_state(self) -> None:
        """Update button states based on connection/streaming status."""
        connected = self.ser is not None
        streaming = self._streaming
        has_file = bool(self._loaded_lines)

        def enable_widget(widget: tk.Widget, enabled: bool) -> None:
            widget.config(state="normal" if enabled else "disabled")

        # Update connection button
        self._conn_btn.config(
            text="Disconnect" if connected else "Connect", bg=C_DANGER if connected else C_ACCENT
        )
        self._conn_lbl.config(
            text=f"● {self._port_var.get()}" if connected else "● Disconnected",
            fg=C_OK if connected else C_STATUS,
        )

        # Update streaming buttons
        enable_widget(self._start_btn, connected and has_file and not streaming)
        enable_widget(self._pause_btn, streaming)
        enable_widget(self._abort_btn, streaming)
        enable_widget(self._cmd_entry, connected and not streaming)

        if not streaming:
            self._pause_btn.config(text="Pause")
            self._status_bar.config(text="Ready" if connected else "", fg=C_STATUS)

    # ── SD Card Window ────────────────────────────────────────────────────────
    def _open_sd_window(self) -> None:
        """Open the SD card management window."""
        if self.ser is None:
            messagebox.showinfo("Not connected", "Connect to the controller first.")
            return
        SDCardWindow(self)

    # ── XModem Upload ────────────────────────────────────────────────────────
    def sd_upload(self, local_path: str, dest_name: str) -> None:
        """Upload a file to SD card via XModem."""
        self._append(f"=== Uploading {Path(local_path).name} → {dest_name} ===", "msg")

        # Pause reader to give XModem exclusive port access
        self._reader_pause.clear()
        time.sleep(0.15)
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()

        dest_name = dest_name.lstrip("/")
        self._write_line(f"$Xmodem/Receive=/sd/{dest_name}")
        time.sleep(XMODEM_RECEIVE_DELAY)

        def getc(size, timeout=1):
            self.ser.timeout = timeout
            d = self.ser.read(size)
            return d or None

        def putc(data, timeout=1):
            return self.ser.write(data) or None

        success = False
        try:
            with open(local_path, "rb") as f:
                success = XMODEM(getc, putc).send(f, retry=XMODEM_RETRY_COUNT)
        except (IOError, OSError) as e:
            self._rx_queue.put(("line", f"!!! Upload error: {e}"))
        finally:
            time.sleep(0.3)
            self.ser.reset_input_buffer()
            self.ser.timeout = SERIAL_TIMEOUT
            self._reader_pause.set()  # Always resume reader

        if success:
            self._rx_queue.put(("line", f"=== Upload complete: {dest_name} ==="))
            h = load_history()
            h[dest_name] = datetime.now().isoformat()
            save_history(h)
        else:
            self._rx_queue.put(("line", "!!! XModem transfer failed"))

    def _on_close(self) -> None:
        """Handle window close."""
        if self.ser:
            self._disconnect()
        self.destroy()


# ── SD Card Window ────────────────────────────────────────────────────────────
class SDCardWindow(tk.Toplevel):
    """SD card browser and file management window."""

    def __init__(self, app: FluidNCApp):
        super().__init__(app)
        self.app = app
        self.title("SD Card")
        self.geometry("500x440")
        self.configure(bg=BG)
        self.resizable(True, True)
        self._build()
        self._refresh()

    def _build(self) -> None:
        """Build SD card window UI."""
        mono = font.Font(family="Menlo", size=11)
        mono_sm = font.Font(family="Menlo", size=10)

        # ── Toolbar ──
        bar = tk.Frame(self, bg=BG2, pady=6, padx=10)
        bar.pack(fill="x")

        create_button(
            bar, "⟳  Refresh", self._refresh, bg=BG2, fg=FG, font=mono_sm, **BUTTON_PADDING
        ).pack(side="left")

        create_button(
            bar,
            "↑  Upload",
            self._upload,
            bg=C_ACCENT,
            fg="white",
            font=mono_sm,
            **BUTTON_PADDING_LG,
        ).pack(side="right")

        # ── File list ──
        lf = tk.Frame(self, bg=BG)
        lf.pack(fill="both", expand=True, padx=10, pady=(8, 0))

        tk.Label(
            lf,
            text="G-code files on SD  (newest uploaded first)",
            bg=BG,
            fg=C_STATUS,
            font=mono_sm,
            anchor="w",
        ).pack(fill="x", pady=(0, 4))

        sb = ttk.Scrollbar(lf, orient="vertical")
        self._lb = tk.Listbox(
            lf,
            bg=BG2,
            fg=FG,
            font=mono,
            selectbackground="#264f78",
            selectforeground="white",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            activestyle="none",
            yscrollcommand=sb.set,
        )
        sb.config(command=self._lb.yview)
        sb.pack(side="right", fill="y")
        self._lb.pack(side="left", fill="both", expand=True)
        self._lb.bind("<Double-Button-1>", lambda _: self._run_sd())

        # ── Status and action buttons ──
        bbox = tk.Frame(self, bg=BG, pady=8, padx=10)
        bbox.pack(fill="x")

        self._status = tk.Label(bbox, text="", bg=BG, fg=C_STATUS, font=mono_sm, anchor="w")
        self._status.pack(side="left", fill="x", expand=True)

        create_button(
            bbox,
            "▶  Run on SD",
            self._run_sd,
            bg=C_ACCENT,
            fg="white",
            font=mono_sm,
            **BUTTON_PADDING_LG,
        ).pack(side="right", padx=(4, 0))

        create_button(
            bbox,
            "▶  Stream locally",
            self._stream_local,
            bg=BG2,
            fg=FG,
            font=mono_sm,
            **BUTTON_PADDING_LG,
        ).pack(side="right", padx=4)

        # ── SD job controls ──
        ctrl = tk.Frame(self, bg=BG, padx=10, pady=(0, 8))
        ctrl.pack(fill="x")

        tk.Label(ctrl, text="SD job controls:", bg=BG, fg=C_STATUS, font=mono_sm).pack(
            side="left"
        )

        create_button(
            ctrl,
            "⏸  Hold",
            lambda: self.app._write_raw(b"!"),
            bg=BG2,
            fg=FG,
            font=mono_sm,
            **BUTTON_PADDING,
        ).pack(side="left", padx=(8, 2))

        create_button(
            ctrl,
            "▶  Resume",
            lambda: self.app._write_raw(b"~"),
            bg=BG2,
            fg=FG,
            font=mono_sm,
            **BUTTON_PADDING,
        ).pack(side="left", padx=2)

        create_button(
            ctrl,
            "■  Stop",
            self._stop_sd_job,
            bg=C_DANGER,
            fg="white",
            font=mono_sm,
            **BUTTON_PADDING,
        ).pack(side="left", padx=2)

        create_button(
            ctrl,
            "Status",
            lambda: self.app._write_line("$SD/Status"),
            bg=BG2,
            fg=FG,
            font=mono_sm,
            **BUTTON_PADDING,
        ).pack(side="left", padx=2)

    def _stop_sd_job(self) -> None:
        """Stop SD job: hold, then soft reset."""
        self.app._write_raw(b"!")
        time.sleep(0.5)
        self.app._write_raw(b"\x18")  # Ctrl-X soft reset

    def _refresh(self) -> None:
        """Refresh SD card file list."""
        self._status.config(text="Querying SD card…", fg=C_STATUS)
        self.update_idletasks()
        threading.Thread(target=self._do_refresh, daemon=True).start()

    def _do_refresh(self) -> None:
        """Background: query SD card and populate list."""
        raw = self.app.capture_until_ok("$SD/List", timeout=SD_QUERY_TIMEOUT)
        files = [l.strip() for l in raw if is_gcode_file(l.strip())]
        self.after(0, lambda: self._populate(files))

    def _populate(self, files: list[str]) -> None:
        """Populate file list sorted by upload history."""
        history = load_history()

        known = [(f, history[f.lstrip("/")]) for f in files if f.lstrip("/") in history]
        unknown = [f for f in files if f.lstrip("/") not in history]
        known.sort(key=lambda x: x[1], reverse=True)
        ordered = [f for f, _ in known] + sorted(unknown)

        self._lb.delete(0, "end")
        for f in ordered:
            mark = " ✓" if f.lstrip("/") in history else ""
            self._lb.insert("end", f"  {f.lstrip('/')}{mark}")

        n = len(ordered)
        self._status.config(
            text=(
                f"{n} file{'s' if n != 1 else ''}"
                + ("  · ✓ = uploaded from here" if history else "")
                if n
                else "No G-code files found on SD"
            ),
            fg=C_STATUS if n else C_MSG,
        )

    def _selected(self) -> Optional[str]:
        """Get the selected filename."""
        sel = self._lb.curselection()
        if not sel:
            messagebox.showinfo("No selection", "Select a file first.")
            return None
        return self._lb.get(sel[0]).strip().rstrip("✓").strip()

    def _run_sd(self) -> None:
        """Run selected file on SD card."""
        name = self._selected()
        if not name:
            return
        if messagebox.askyesno(
            "Run on SD",
            f"Run  {name}  from SD card?\n\n"
            "Use the job controls in this window to Hold / Resume / Stop.",
        ):
            self.app._append(f"=== SD Run: {name} ===", "msg")
            self.app._write_line(f"$SD/Run=/{name}")

    def _stream_local(self) -> None:
        """Load SD file locally via $SD/Show and stream it."""
        name = self._selected()
        if not name:
            return
        if not messagebox.askyesno(
            "Stream locally",
            f"Fetch  {name}  from SD and stream it over USB?\n\n"
            "This uses $SD/Show to download the file contents,\n"
            "then streams line-by-line from this computer.",
        ):
            return
        self._status.config(text=f"Fetching {name}…", fg=C_MSG)
        threading.Thread(target=self._do_stream_local, args=(name,), daemon=True).start()

    def _do_stream_local(self, name: str) -> None:
        """Background: fetch and stream SD file locally."""
        lines = self.app.capture_until_ok(f"$SD/Show=/{name}", timeout=SD_SHOW_TIMEOUT)
        if not lines:
            self.after(0, lambda: messagebox.showerror("Empty", f"No content received for {name}"))
            return

        # Load into streamer and start
        self.app._loaded_path = name
        self.app._loaded_lines = [l for l in lines if l.strip() and not l.strip().startswith(";")]
        self.app.after(
            0,
            lambda: (
                self.app._file_lbl.config(
                    text=f"{name}  ({len(self.app._loaded_lines)} lines)", fg=FG
                ),
                self.app._apply_state(),
                self.app._start_stream(),
                self.destroy(),
            ),
        )

    def _upload(self) -> None:
        """Browse and upload file to SD card."""
        path = filedialog.askopenfilename(
            parent=self,
            title="Choose G-code file to upload",
            filetypes=[("G-code", "*.nc *.gcode *.tap *.ngc"), ("All files", "*.*")],
        )
        if not path:
            return

        dest = tkinter.simpledialog.askstring(
            "Destination name", "Filename on SD card:", initialvalue=Path(path).name, parent=self
        )
        if not dest:
            return

        self._status.config(text=f"Uploading {dest}…", fg=C_MSG)

        def worker():
            self.app.sd_upload(path, dest)
            self.after(800, self._refresh)

        threading.Thread(target=worker, daemon=True).start()


def main():
    """Launch the application."""
    FluidNCApp().mainloop()


if __name__ == "__main__":
    main()
