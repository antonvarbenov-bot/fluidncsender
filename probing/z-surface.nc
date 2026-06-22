; Z Surface Probe — sets Z0 at the probed surface
; Position probe above the surface before running.
;
#<seek_rate>=350           ; Seek rate (mm/min)
#<feed_rate>=80            ; Fine feed rate (mm/min)
#<retract>=2               ; Retract distance (mm)
#<work_probe_min_mm>=-80   ; Max Z travel / G53 limit

G21
G49

G38.2 G53 Z#<work_probe_min_mm> F#<seek_rate>
G53 G1 Z[#<_abs_z>+#<retract>] F200
G38.2 G53 Z#<work_probe_min_mm> F#<feed_rate>
G10 L20 P1 Z0
G4 P0.1
G91
G0 Z5
G90
