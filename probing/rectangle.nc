; Rectangle Centre Probe — outside probing
; Sets X0 Y0 at part centre, Z0 at surface.
; Position probe roughly over the centre of the part before running.
;
#<rectanglex>=30           ; Part X span (mm)
#<rectangley>=30           ; Part Y span (mm)
#<xoffset>=0               ; Probe X offset from spindle (mm)
#<yoffset>=0               ; Probe Y offset from spindle (mm)
#<seek_rate>=350           ; Seek rate (mm/min)
#<feed_rate>=80            ; Fine feed rate (mm/min)
#<retract>=2               ; Retract distance (mm)
#<zdrop>=7                 ; Z drop for XY probing (mm)
#<work_probe_min_mm>=-80   ; Max Z travel / G53 limit
#<safe_z_mpos_mm>=-1.0     ; Safe Z for XY moves (G53)

#<was_metric>=#<_metric>

G21
G49

; --- Z surface ---
G38.2 G53 Z#<work_probe_min_mm> F#<seek_rate>
G53 G1 Z[#<_abs_z>+#<retract>] F200
G38.2 G53 Z#<work_probe_min_mm> F#<feed_rate> P0
G10 L20 P1 Z0
G4 P0.1
G91
G0 Z5

; --- X probing ---
G0 X[#<rectanglex>/2]
G0 Z-#<zdrop>

; Right face: approach from +X, probe in -X
G38.2 X-50 F#<seek_rate>
G1 X#<retract> F300
G38.2 X-5 F#<feed_rate>
#<x_left>=#5061
G4 P0.1
G1 X#<retract> F300
G1 Z#<zdrop> F500

; Left face: cross over, approach from -X, probe in +X
G1 X[-#<rectanglex>] F1000
G1 Z-#<zdrop> F400
G38.2 X30 F#<seek_rate>
G1 X[-#<retract>] F300
G38.2 X5 F#<feed_rate>
#<x_right>=#5061
G1 X[-#<retract>] F300
G1 Z#<zdrop> F400

; Set X centre
#<x_center>=[[#<x_left>+#<x_right>]/2]
G90
G53 G1 X#<x_center> F800
G10 L20 P1 X#<xoffset>
G4 P0.1

; --- Y probing ---
G91
G1 Y[-#<rectangley>/2] F800
G1 Z-#<zdrop> F400

; Back face: approach from -Y, probe in +Y
G38.2 Y30 F#<seek_rate>
G1 Y[-#<retract>] F300
G38.2 Y5 F#<feed_rate>
#<y_back>=#5062
G1 Y[-#<retract>] F300
G1 Z#<zdrop> F400

; Front face: cross over, approach from +Y, probe in -Y
G1 Y#<rectangley> F1000
G1 Z-#<zdrop> F400
G38.2 Y-30 F#<seek_rate>
G1 Y#<retract> F300
G38.2 Y-5 F#<feed_rate>
#<y_front>=#5062
G1 Y#<retract> F300
G1 Z#<zdrop> F400

; Set Y centre
#<y_center>=[[#<y_back>+#<y_front>]/2]
G90
G53 G1 Y#<y_center> F800
G10 L20 P1 Y#<yoffset>

; --- Done: move to X0 Y0, 5mm above surface ---
G53 G0 Z#<safe_z_mpos_mm>
G54 G1 X0 Y0 F1000
G1 Z5 F400

o100 if [#<was_metric> EQ 0]
  G20
o100 endif
