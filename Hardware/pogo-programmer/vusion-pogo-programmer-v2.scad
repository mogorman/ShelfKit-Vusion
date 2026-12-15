// Vusion 2.6" (UU340) pogo programmer — v2, bolted layered "comb" loader
//
// Problem this solves: v1 needed deep 0.72 mm bores in one block, which FDM
// can't hold. Here each pin sits in an OPEN half-groove on a plate face; two
// facing plates clamp the pin when the stack is bolted. Open grooves print far
// more accurately than small deep holes, and bolt tension sets the grip.
//
// Layout is the same 3-row / 9-signal grid as v1:
//   row0 y=0 : RX(2), +3V3(9.4)
//   row1 y=2 : TX(0), DBG_ENA(2)
//   row2 y=4 : RST(0), PB3(2), DATA(9.4), CLK(11.4), GND(13.4)
//   locator holes (1.8 mm): (5.65,0) and (5.65,3.5)
//
// Parts (render one at a time with `part`):
//   plateA plateB plateC plateD  -> comb plates
//   base                         -> locator base (final orientation)
//   base_print                   -> base flipped so the posts print up (use this)
//   assembly                     -> ghost of the whole loader (not for print)
//
// Print orientation (important):
//   - plateB / plateC: print as exported, standing on their 24.5 x 2 edge, so the
//     grooves on BOTH vertical faces print cleanly without support.
//   - plateA / plateD: lay flat on the plain large face with the grooved face UP
//     (rotate 90 deg about x). The bolt/insert holes then print vertically, clean.
//   - base: print "base_print" flat; it is flipped for printing, turn it back
//     (posts down) when you assemble.
//
// Hardware:
//   - 2x M3 bolts (~16-20 mm) into 2x M3 heat-set inserts in plateA (openings on
//     plateA's +y face, installed before stacking).
//   - 2x 2 mm dowels through the along-y dowel holes (registration).
//   - 9x 0.68 mm pogo pins.
//   - 2x printed/steel 1.6 mm locator posts are printed on the base.
//   - The 122176 adapter's M3x30 + 8 mm spring presses the loader down (reused).
//
// Assembly: insert the insert into plateA; lay pins in the grooves while you
// stack A,B,C,D; slide in the 2 dowels and tighten the 2 M3 bolts. Glue/press
// the comb onto the base so the pin tips pass through the base clearance holes.
//
// OpenSCAD 2021.01.  openscad -D 'part="plateB"' -o plateB.stl this.scad

/* ============================ EDIT HERE ============================ */

pin_d      = 0.68;   // pogo barrel dia
ch         = 0.68;   // channel dia: =pin for a snug clamp, 0.64-0.66 for interference grip,
                     // 0.72 + a dab of CA if your printer runs small
tip        = 1.0;    // rest protrusion below the base (compresses when pressed)
travel     = 2.0;    // pogo pin travel; tip must stay below this so it can't bottom out
pin_len    = 14.0;   // pogo pin overall length (14 mm pin, 2 mm travel)

row_pitch  = 2.0;
plate_h    = 7.0;    // comb plate height (z)
end_t      = 6.5;    // end plate thickness (y) — recessed M3 heat-set insert
base_t     = 2.0;

xm         = -6.0;   // comb x extent
xM         = 18.5;

bolt_x     = [-2.5, 15.8];   // along-y clamp bolt positions
bolt_clear = 3.2;
head_d     = 6.0;
head_depth = 2.5;
insert_d   = 4.2;    // M3 heat-set insert body
insert_depth = 5.0;  // insert body depth
insert_recess = 1.0; // flange recess below the mating face
insert_cb  = 5.0;    // flange counterbore dia

dowel_y_x  = [5.0, 7.8];   // along-y registration dowels (x positions)
dowel_d    = 2.05;

z_bolt_off  = 3.4;   // bolt axis height above comb bottom
z_dowel_off = 1.6;   // dowel axis height above comb bottom

row0 = [2.0, 9.4];
row1 = [0.0, 2.0];
row2 = [0.0, 2.0, 9.4, 11.4, 13.4];

sig  = [[2,0],[0,2],[2,2],[0,4],[2,4],[9.4,0],[9.4,4],[11.4,4],[13.4,4]];

hole_d    = 1.8;
post_d    = 1.6;
post_prot = 2.5;
hole_xy   = [[5.65, 0.0], [5.65, 3.5]];  // board's 1.8 mm locator holes
base_hole_d = 0.9;   // pin clearance through the base (tight -> registers comb)

part = "assembly";   // assembly | plateA | plateB | plateC | plateD | base | base_print

/* =================================================================== */

$fn = 48;

// ---- checks --------------------------------------------------------
assert(len(sig) == 9, "expected 9 signal pads");
assert(ch >= pin_d - 0.06 && ch <= pin_d + 0.10, "channel dia out of range");
assert(insert_depth + insert_recess <= end_t, "heat-set insert deeper than the end plate");
for (bx = bolt_x) for (s = sig)
  assert(abs(bx - s[0]) > bolt_clear/2 + ch/2 + 0.2, "clamp bolt collides with a pin");
for (dx = dowel_y_x) for (s = sig)
  assert(abs(dx - s[0]) > dowel_d/2 + ch/2 + 0.1, "dowel collides with a pin");

echo(str("pins: ", len(sig)));
echo(str("DBG_ENA->GND c2c: ", sqrt(pow(sig[8][0]-sig[2][0],2)+pow(sig[8][1]-sig[2][1],2))));
echo(str("3V3->DATA c2c: ", sqrt(pow(sig[6][0]-sig[5][0],2)+pow(sig[6][1]-sig[5][1],2))));
echo(str("overall width outer: ", 13.4 - 0.0 + 1.2));
echo(str("hole spacing: ", 3.5));
echo(str("tail above comb: ", pin_len - (tip + base_t + plate_h), " mm (want > 0)"));
echo(str("pin: ", pin_len, " mm, travel ", travel, ", rest protrusion ", tip, ", usable compression ", travel - tip));
assert(pin_len - (tip + base_t + plate_h) > 0, "pogo pin too short for the stack");
assert(tip < travel - 0.2, "tip protrusion too large: pin would bottom out before the base seats");

// ---- comb plate ----------------------------------------------------
module comb_plate(ya, yb, faces, bolt_mode, head_cb, zb) {
  z1 = zb + plate_h;
  difference() {
    translate([xm, ya, zb]) cube([xM - xm, yb - ya, plate_h]);

    // open half-groove channels (centred on the mating face, run along z)
    for (f = faces) for (x = f[1])
      translate([x, f[0], zb - 0.6]) cylinder(h = plate_h + 1.2, d = ch);

    // clamp bolt holes (along y) + insert / head counterbore
    if (bolt_mode == "insert")
      for (bx = bolt_x) {
        // recessed flange counterbore (keeps the mating face flat for plateB)
        translate([bx, -insert_recess, zb + z_bolt_off]) rotate([-90,0,0])
          cylinder(h = insert_recess + 0.1, d = insert_cb);
        // insert body hole
        translate([bx, -insert_recess - insert_depth, zb + z_bolt_off]) rotate([-90,0,0])
          cylinder(h = insert_depth + 0.1, d = insert_d);
      }
    if (bolt_mode == "clear")
      for (bx = bolt_x)
        translate([bx, ya - 0.1, zb + z_bolt_off]) rotate([-90,0,0])
          cylinder(h = (yb - ya) + 0.2, d = bolt_clear);
    if (head_cb)
      for (bx = bolt_x)
        translate([bx, yb - head_depth, zb + z_bolt_off]) rotate([-90,0,0])
          cylinder(h = head_depth + 0.1, d = head_d);

    // registration dowels (along y)
    for (dx = dowel_y_x)
      translate([dx, ya - 0.1, zb + z_dowel_off]) rotate([-90,0,0])
        cylinder(h = (yb - ya) + 0.2, d = dowel_d);
  }
}

module plateA(zb) { comb_plate(-end_t, 0, [[0.0, row0]], "insert", false, zb); }
module plateB(zb) { comb_plate(0, row_pitch, [[0.0, row0], [row_pitch, row1]], "clear", false, zb); }
module plateC(zb) { comb_plate(row_pitch, 2*row_pitch, [[row_pitch, row1], [2*row_pitch, row2]], "clear", false, zb); }
module plateD(zb) { comb_plate(2*row_pitch, 2*row_pitch + end_t, [[2*row_pitch, row2]], "clear", true, zb); }

// ---- base ----------------------------------------------------------
// Flat plate with the locator posts (down) and tight pin clearance holes.
// The comb is glued on top; the pins passing through these holes register it.
module base() {
  bx0 = xm - 2.0; bx1 = xM + 2.0;       // footprint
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

// ---- visualization -------------------------------------------------
module pins_ghost() {
  color("silver", 0.7)
    for (s = sig)
      translate([s[0], s[1], -tip]) cylinder(h = pin_len, d = pin_d);
}

module assembly() {
  base();
  plateA(base_t); plateB(base_t); plateC(base_t); plateD(base_t);
  pins_ghost();
}

// ---- output --------------------------------------------------------
// mirror across x (left<->right) for every part
mirror([1, 0, 0]) {
  if (part == "assembly") assembly();
  else if (part == "plateA") plateA(0);
  else if (part == "plateB") plateB(0);
  else if (part == "plateC") plateC(0);
  else if (part == "plateD") plateD(0);
  else if (part == "base") base();
  else if (part == "base_print")
    translate([0, 0, base_t]) rotate([180, 0, 0]) base();
}
