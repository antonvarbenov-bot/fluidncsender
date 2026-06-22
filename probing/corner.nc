; Corner Probe — probes X face then Y face of a corner
; Position probe slightly outside the corner (past both faces) before running.
; Probe moves in +X then +Y to find the faces.
;
#<xoffset>=0       ; X work offset to apply at corner (mm)
#<yoffset>=0       ; Y work offset to apply at corner (mm)
#<seek_rate>=350   ; Seek rate (mm/min)
#<feed_rate>=80    ; Fine feed rate (mm/min)
#<retract>=2       ; Retract distance (mm)
#<zdrop>=7         ; Z drop for probing (mm)
#<approach>=20     ; XY approach distance (mm)

G21
G91

; Probe X face (move in +X)
G0 Z-#<zdrop>
G38.2 X#<approach> F#<seek_rate>
G1 X[-#<retract>] F300
G38.2 X10 F#<feed_rate>
#<x_pos>=#5061
G1 X[-#<retract>] F300
G0 Z#<zdrop>

; Probe Y face (move in +Y)
G0 Z-#<zdrop>
G38.2 Y#<approach> F#<seek_rate>
G1 Y[-#<retract>] F300
G38.2 Y10 F#<feed_rate>
#<y_pos>=#5062
G1 Y[-#<retract>] F300
G0 Z#<zdrop>

; Set work X0 Y0 at probed corner
G90
G53 G1 X#<x_pos> F500
G53 G1 Y#<y_pos> F500
G10 L20 P1 X#<xoffset>
G10 L20 P1 Y#<yoffset>
G4 P0.1
