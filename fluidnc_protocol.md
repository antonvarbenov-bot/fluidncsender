# FluidNC Serial Protocol Reference

Baud: 115200, 8N1. All commands terminated with `\n`.

## Real-time commands (single byte, no newline, bypass buffer)

| Byte | Hex  | Effect |
|------|------|--------|
| `!`  | 0x21 | Feed hold (pause motion) |
| `~`  | 0x7E | Cycle start / resume |
| `?`  | 0x3F | Status report (immediate) |
| `0x85` | —  | Jog cancel (decelerate to stop, clears jog buffer) |
| `0x18` | —  | Soft reset (ctrl-X) |

Send with `ser.write(b"\x85")` — no lock needed, no newline.

## Status report (`?` response)

```
<Idle|WPos:0.000,80.000,10.540|Bf:15,128|FS:0,0|Ov:100,100,100>
<Run|WPos:...|FS:200,0>
<Alarm|WPos:...|>
```

States: `Idle`, `Run`, `Hold`, `Jog`, `Alarm`, `Door`, `Check`, `Home`, `Sleep`

## Jogging

```
$J=G91 G21 X+10 F200
```

- `G91` — relative move
- `G21` — millimetres
- Axis+distance: `X+10`, `Y-5.5`, `Z+0.1`
- `F` — feed rate in mm/min
- FluidNC replies `ok` on receipt (before move completes)
- Cancel mid-move: send `0x85`
- Jog planner buffer: ~15 slots. Back-pressure via delayed `ok` if full.
- Confirmed working: pulsed approach — send small command every 150ms,
  `0x85` on release for instant stop.

## Homing

```
$H          # full home cycle
$H X        # home X only (if supported)
```

## Alarm / unlock

```
$X          # clear alarm (unlock). Required after e-stop or limit trip.
$A          # list alarm descriptions
$A=5        # description of alarm 5
```

## SD card

```
$SD/List            # list files → [FILE: name.nc|SIZE:12345]
$SD/Run=deploy.nc   # run file from SD (NO leading slash in filename)
$SD/Delete=file.nc  # delete file
```

File list format: `[FILE: deploy.nc|SIZE:12345]`  
Parse with: `re.compile(r'^\[FILE:\s*([^|]+)\|', re.IGNORECASE)`

**Confirmed bug to avoid:** `$SD/Run=/deploy.nc` (with leading slash) does NOT work.

## Settings

```
$$          # dump all settings
$<key>      # read one setting, e.g. $Stepper/MaxRate
$<key>=val  # write setting
$G          # current gcode modal state
$#          # work coordinate offsets (G54–G59, G28, G30, TLO, PRB)
```

## G-code streaming (line-by-line)

1. Send one line + `\n`
2. Wait for `ok` (or `error:N`) before sending next
3. Strip comments `(...)` and `;` before sending
4. `M0` / `M01` — program pause (wait for operator resume)
5. `error:8` — planner buffer full (sending too fast)

## MCU reset (hardware)

Toggle RTS/DTR on the serial port — equivalent to pressing reset button.
```python
ser.rts = True; ser.dtr = False; time.sleep(1); ser.rts = False
```

## XMODEM upload

1. Send `$Xmodem/Receive=filename.nc\n`
2. Wait ~0.8s for FluidNC to enter receive mode
3. Pause serial reader thread (give XMODEM exclusive access)
4. Transfer via XMODEM protocol
5. Resume reader thread
