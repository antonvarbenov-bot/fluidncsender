# FluidNC Sender

A desktop GUI app (Python/Tkinter) for controlling CNC machines running FluidNC firmware over serial (USB).

## What it does
- Connects to a FluidNC controller over serial at 115200 baud
- Streams G-code files line-by-line, waiting for `ok` before each next line
- Manages SD card files: list, run, upload via XMODEM, or stream locally via `$SD/Show`
- Handles M0/M01 program pauses with a resume prompt
- Dark GitHub-style UI

## Project layout
- `app.py` — entire application, ~1000 lines, two classes:
  - `FluidNCApp` — main window, serial I/O, streaming engine
  - `SDCardWindow` — SD card browser popup
- `FluidNC Sender.command` — macOS launcher script
- `fluidnc_sender.log` — runtime log (not committed)

## Key architecture notes
- Serial reading runs in a background thread (`_reader_loop`), puts messages on `_rx_queue`
- UI drains `_rx_queue` every 50ms via `_drain()` (tkinter `after` loop)
- G-code streaming runs in its own thread (`_stream_worker`), uses `_ack_queue` for ok/error responses
- During XMODEM upload, the reader thread is **paused** (`_reader_pause.clear()`) to give XModem exclusive serial access
- Capture mode (`capture_until_ok`) temporarily intercepts serial lines for SD card queries

## How to run
```
python3 app.py
```
Requires: `pyserial`, `xmodem` (`pip install pyserial xmodem`)

## Conventions
- No external frameworks — plain stdlib + pyserial + xmodem
- All UI must be touched from the main thread only; background threads post to `_rx_queue`
- Constants at the top of `app.py` (timeouts, colors, baud rate)
