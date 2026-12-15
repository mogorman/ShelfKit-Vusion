// Vusion 2.6" (UU340) pogo programmer — v5
//
// Compact carrier: 4 plates stacked 1/2/2/1 mm = 6 mm, 3 rows at 2 mm pitch
// (y = 0, 2, 4), pins down. Each guide peg is ONE complete peg owned by a single
// plate; the neighbouring plate has a small relief so the faces still clamp flat
// together (peg bulges into the relief).
//
// The strap (two pieces on +/-Y) holds the plates for their full height and is
// U-shaped at the screw holes (end extensions toward the stack), like the
// header_holder-clamp example. Tabs are extended so the M3 head/insert holes are
// fully surrounded.
//
// Pin/peg placement matches the board:
//   row0 y=0 : RX, +3V3
//   row1 y=2 : TX, DBG_ENA
//   row2 y=4 : RST, PB3, DATA, CLK, GND
//   guide pegs (1.8 mm board holes): (5.65, 0) and (5.65, 3.5)
//
// Parts: plate1..4, strap_head, strap_nut, assembly
// Hardware: 9x 0.68 mm pins, 2x M3x16-20, 2x M3 heat-set inserts, 2x 1 mm dowels.
//
// OpenSCAD 2021.01.  openscad -D 'part="plate2"' -o plate2.stl this.scad

/* ============================ EDIT HERE ============================ */

pin_d    = 0.68;
ch       = 0.68;
tip      = 1.0;
pin_len  = 14.0;

cap_t      = 1.0;
row_pitch  = 2.0;
carrier_h  = 8.0;
carrier_l  = 15.24;

row0_x = [2.0, 9.4];
row1_x = [0.0, 2.0];
row2_x = [0.0, 2.0, 9.4, 11.4, 13.4];

// peg owners / reliefs (complete peg on one plate, relief on the neighbour)
peg0 = [5.65, 0.0];    // owned by plate2, relief in plate1
peg1 = [5.65, 3.5];    // owned by plate3, relief in plate4
peg_d    = 1.6;
peg_prot = 2.5;
peg_overlap = 1.0;     // how far the peg reaches up into its plate
rel_clear   = 0.15;    // relief clearance around the bulge
rel_d   = peg_d + 2*rel_clear;
rel_h   = peg_overlap + 0.2;

dowel_x  = [3.5, 7.5];
dowel_d  = 1.0;
dowel_z  = 4.0;

// strap
y_fit      = 0.25;
cw         = 4.0;
tab        = 8.0;
ext        = 2.0;    // end extension toward the stack (makes the U)
bolt_clear = 3.4;
head_d     = 6.0;
head_depth = 2.5;
insert_d   = 4.2;
insert_depth = 2.5;
insert_recess = 0.8;
insert_cb  = 5.0;

flip_x = true;

part = "assembly";  // assembly | plate1..4 | strap_head | strap_nut

/* =================================================================== */

$fn = 48;

x0  = (carrier_l - 13.4) / 2;
cx0 = -x0;
cx1 = 13.4 + x0;
yA = -cap_t - y_fit/2;
yB = 2*row_pitch + cap_t + y_fit/2;
zs = carrier_h/2;
xs = [cx0 - tab/2, cx1 + tab/2];

assert(ch >= pin_d - 0.06 && ch <= pin_d + 0.10, "channel dia out of range");
assert(insert_depth + insert_recess <= cw, "insert deeper than strap");
echo(str("carrier ", carrier_l, " x ", yB - yA, " (fit ", y_fit, ") x ", carrier_h));
echo(str("pegs: plate2 owns ", peg0, ", plate3 owns ", peg1));
echo(str("strap tab ", tab, " ext ", ext, " screws ", xs));

module peg_cyl(p) { translate([p[0], p[1], -peg_prot]) cylinder(h = peg_prot + peg_overlap, d = peg_d); }
module rel_cyl(p) { translate([p[0], p[1], -0.1]) cylinder(h = rel_h + 0.2, d = rel_d); }

module comb_plate(ya, yb, faces, own, rel) {
  difference() {
    union() {
      translate([cx0, ya, 0]) cube([carrier_l, yb - ya, carrier_h]);
      for (p = own) peg_cyl(p);
    }
    for (f = faces) for (x = f[1])
      translate([x, f[0], -0.6]) cylinder(h = carrier_h + 1.2, d = ch);
    for (p = rel) rel_cyl(p);
    for (dx = dowel_x)
      translate([dx, ya - 0.1, dowel_z]) rotate([-90,0,0])
        cylinder(h = (yb - ya) + 0.2, d = dowel_d);
  }
}

module plate1() { comb_plate(-cap_t, 0, [[0.0, row0_x]], [], [peg0]); }
module plate2() { comb_plate(0, row_pitch, [[0.0, row0_x], [row_pitch, row1_x]], [peg0], []); }
module plate3() { comb_plate(row_pitch, 2*row_pitch, [[row_pitch, row1_x], [2*row_pitch, row2_x]], [peg1], []); }
module plate4() { comb_plate(2*row_pitch, 2*row_pitch + cap_t, [[2*row_pitch, row2_x]], [], [peg1]); }

// ---- strap ---------------------------------------------------------
module strap_head() {   // -Y jaw: base + U end extensions toward +Y
  difference() {
    union() {
      translate([cx0 - tab, yA - cw, 0]) cube([(cx1 + tab) - (cx0 - tab), cw, carrier_h]);
      translate([cx0 - tab, yA, 0]) cube([tab, ext, carrier_h]);
      translate([cx1, yA, 0]) cube([tab, ext, carrier_h]);
    }
    for (sx = xs) {
      translate([sx, yA - cw - 0.1, zs]) rotate([-90,0,0])
        cylinder(h = cw + ext + 0.2, d = bolt_clear);
      translate([sx, yA - cw - 0.05, zs]) rotate([-90,0,0])
        cylinder(h = head_depth + 0.1, d = head_d);
    }
  }
}

module strap_nut() {    // +Y jaw: base + U end extensions toward -Y
  difference() {
    union() {
      translate([cx0 - tab, yB, 0]) cube([(cx1 + tab) - (cx0 - tab), cw, carrier_h]);
      translate([cx0 - tab, yB - ext, 0]) cube([tab, ext, carrier_h]);
      translate([cx1, yB - ext, 0]) cube([tab, ext, carrier_h]);
    }
    for (sx = xs) {
      translate([sx, yB - ext - 0.1, zs]) rotate([-90,0,0])
        cylinder(h = ext + 0.2, d = bolt_clear);           // clearance through the U extension
      translate([sx, yB, zs]) rotate([-90,0,0])
        cylinder(h = insert_recess + 0.1, d = insert_cb);
      translate([sx, yB + insert_recess, zs]) rotate([-90,0,0])
        cylinder(h = insert_depth + 0.1, d = insert_d);
    }
  }
}

// ---- visualization -------------------------------------------------
module pins_ghost() {
  color("silver", 0.7)
    for (x = row0_x) translate([x, 0, -tip]) cylinder(h = pin_len, d = pin_d);
  color("silver", 0.7)
    for (x = row1_x) translate([x, 2, -tip]) cylinder(h = pin_len, d = pin_d);
  color("silver", 0.7)
    for (x = row2_x) translate([x, 4, -tip]) cylinder(h = pin_len, d = pin_d);
  color("orange", 0.7)
    for (dx = dowel_x) translate([dx, -cap_t - 0.1, dowel_z]) rotate([-90,0,0])
      cylinder(h = (yB - yA) + 0.2, d = dowel_d);
}

module assembly() {
  plate1(); plate2(); plate3(); plate4();
  strap_head(); strap_nut();
  pins_ghost();
}

module selected() {
  if (part == "assembly") assembly();
  else if (part == "plate1") plate1();
  else if (part == "plate2") plate2();
  else if (part == "plate3") plate3();
  else if (part == "plate4") plate4();
  else if (part == "strap_head") strap_head();
  else if (part == "strap_nut") strap_nut();
}

if (flip_x) mirror([1, 0, 0]) selected();
else selected();
