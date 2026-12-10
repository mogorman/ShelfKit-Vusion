// Vusion 2.6" (UU340) pogo programmer — v4
//
// Based on v2 (same pin placement, same 1.8 mm guide posts) but the plate stack
// is held by an external two-jaw clamp (idea from ~/Downloads/header_holder -
// clamp.stl). The two jaws sit on +/-Y, span the plates for their full height,
// and are pulled together by 2x M3x30 screws in the X-end tabs -> squeezes the
// plates along Y and grips the pins.
//
// The jaws' inner faces are set to the stack width + a small tolerance
// (y_fit); tightening the screws closes that gap (the "a bit tight" grip).
// The end tabs put the screws just outside the plate length so they never pass
// through the pin field.
//
// Parts (render one at a time):
//   plateA plateB plateC plateD  -> comb plates (open half-grooves)
//   base / base_print            -> locator base with the 1.8 mm guide posts
//   clamp_head                   -> -Y jaw: M3 clearance + head counterbore
//   clamp_nut                    -> +Y jaw: M3 heat-set insert pockets
//   assembly                     -> ghost of everything (not for print)
//
// Hardware: 9x 0.68 mm pogo pins, 2x M3x30, 2x M3 heat-set inserts,
//           2x 2 mm dowels (plate alignment).
//
// OpenSCAD 2021.01.  openscad -D 'part="plateB"' -o plateB.stl this.scad

/* ============================ EDIT HERE ============================ */

pin_d      = 0.68;
ch         = 0.68;   // half-groove channel dia (=pin; 0.64-0.66 for grip)
tip        = 1.0;
travel     = 2.0;
pin_len    = 14.0;

row_pitch  = 2.0;
plate_h    = 7.0;
end_t      = 6.5;
base_t     = 2.0;

xm         = -6.0;
xM         = 18.5;

dowel_y_x   = [5.0, 7.8];
dowel_d     = 2.05;
z_dowel_off = 1.6;

row0 = [2.0, 9.4];
row1 = [0.0, 2.0];
row2 = [0.0, 2.0, 9.4, 11.4, 13.4];
sig  = [[2,0],[0,2],[2,2],[0,4],[2,4],[9.4,0],[9.4,4],[11.4,4],[13.4,4]];

hole_d    = 1.8;
post_d    = 1.6;
post_prot = 2.5;
hole_xy   = [[5.65, 0.0], [5.65, 3.5]];
base_hole_d = 0.9;

// clamp
cw         = 5.0;    // jaw thickness (Y)
y_fit      = 0.25;   // total width tolerance across the stack
tab        = 4.0;    // X-end tab length holding the screws
bolt_clear = 3.4;    // M3 clearance
head_d     = 6.0;
head_depth = 2.5;
insert_d   = 4.2;
insert_depth = 3.5;
insert_recess = 1.0;
insert_cb  = 5.0;

flip_x = true;       // mirror across X (matches the board, as in v2)

part = "assembly";   // assembly | plateA..D | base | base_print | clamp_head | clamp_nut

/* =================================================================== */

$fn = 48;

stack_x = xM - xm;
stack_y = (2*row_pitch + end_t) - (-end_t);
yA = -end_t - y_fit/2;                     // -Y jaw inner face
yB = (2*row_pitch + end_t) + y_fit/2;       // +Y jaw inner face
zs = base_t + plate_h/2;                    // screw axis height
xs = [xm - tab/2, xM + tab/2];              // screw X positions (in the tabs)

assert(len(sig) == 9, "expected 9 pads");
assert(ch >= pin_d - 0.06 && ch <= pin_d + 0.10, "channel dia out of range");
assert(insert_depth + insert_recess <= cw, "insert deeper than the jaw");
for (sx = xs) for (s = sig)
  assert(abs(sx - s[0]) > bolt_clear/2 + ch/2 + 0.3, "clamp screw too close to a pin");

echo(str("pins: ", len(sig), "  stack: ", stack_x, " x ", stack_y, " x ", plate_h));
echo(str("clamp inner width Y: ", yB - yA, " (stack ", stack_y, ", fit ", y_fit, ")"));
echo(str("pin: ", pin_len, " mm, tail above plates: ", pin_len - (tip + base_t + plate_h)));

// ---- comb plates ---------------------------------------------------
module comb_plate(ya, yb, faces, zb) {
  difference() {
    translate([xm, ya, zb]) cube([xM - xm, yb - ya, plate_h]);
    for (f = faces) for (x = f[1])
      translate([x, f[0], zb - 0.6]) cylinder(h = plate_h + 1.2, d = ch);
    for (dx = dowel_y_x)
      translate([dx, ya - 0.1, zb + z_dowel_off]) rotate([-90,0,0])
        cylinder(h = (yb - ya) + 0.2, d = dowel_d);
  }
}

module plateA(zb) { comb_plate(-end_t, 0, [[0.0, row0]], zb); }
module plateB(zb) { comb_plate(0, row_pitch, [[0.0, row0], [row_pitch, row1]], zb); }
module plateC(zb) { comb_plate(row_pitch, 2*row_pitch, [[row_pitch, row1], [2*row_pitch, row2]], zb); }
module plateD(zb) { comb_plate(2*row_pitch, 2*row_pitch + end_t, [[2*row_pitch, row2]], zb); }

// ---- base ----------------------------------------------------------
module base() {
  bx0 = xm - 2.0; bx1 = xM + 2.0;
  by0 = -8.0;     by1 = 11.5;
  difference() {
    union() {
      translate([bx0, by0, 0]) cube([bx1 - bx0, by1 - by0, base_t]);
      for (h = hole_xy)
        translate([h[0], h[1], -post_prot]) cylinder(h = post_prot + 0.1, d = post_d);
    }
    for (s = sig)
      translate([s[0], s[1], -0.1]) cylinder(h = base_t + 0.2, d = base_hole_d);
  }
}

// ---- clamp jaws ----------------------------------------------------
module clamp_head(zb) {   // -Y jaw, screws enter from its outer face
  zc = zb + plate_h/2;
  difference() {
    translate([xm - tab, yA - cw, zb]) cube([stack_x + 2*tab, cw, plate_h]);
    for (sx = xs) {
      translate([sx, yA - cw - 0.1, zc]) rotate([-90,0,0])
        cylinder(h = cw + 0.2, d = bolt_clear);
      translate([sx, yA - cw - 0.05, zc]) rotate([-90,0,0])
        cylinder(h = head_depth + 0.1, d = head_d);
    }
  }
}

module clamp_nut(zb) {    // +Y jaw, heat-set inserts open toward the stack
  zc = zb + plate_h/2;
  difference() {
    translate([xm - tab, yB, zb]) cube([stack_x + 2*tab, cw, plate_h]);
    for (sx = xs) {
      translate([sx, yB, zc]) rotate([-90,0,0])
        cylinder(h = insert_recess + 0.1, d = insert_cb);
      translate([sx, yB + insert_recess, zc]) rotate([-90,0,0])
        cylinder(h = insert_depth + 0.1, d = insert_d);
    }
  }
}

// ---- visualization -------------------------------------------------
module pins_ghost() {
  color("silver", 0.7)
    for (s = sig)
      translate([s[0], s[1], -tip]) cylinder(h = pin_len, d = pin_d);
  color("orange", 0.7)
    for (dx = dowel_y_x)
      translate([dx, -end_t - 0.1, base_t + z_dowel_off]) rotate([-90,0,0])
        cylinder(h = stack_y + 0.2, d = dowel_d);
}

module assembly() {
  base();
  plateA(base_t); plateB(base_t); plateC(base_t); plateD(base_t);
  clamp_head(base_t); clamp_nut(base_t);
  pins_ghost();
}

module selected() {
  if (part == "assembly") assembly();
  else if (part == "plateA") plateA(0);
  else if (part == "plateB") plateB(0);
  else if (part == "plateC") plateC(0);
  else if (part == "plateD") plateD(0);
  else if (part == "base") base();
  else if (part == "base_print")
    translate([0, 0, base_t]) rotate([180, 0, 0]) base();
  else if (part == "clamp_head") clamp_head(0);
  else if (part == "clamp_nut") clamp_nut(0);
}

if (flip_x) mirror([1, 0, 0]) selected();
else selected();
