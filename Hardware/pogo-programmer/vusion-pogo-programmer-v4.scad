// Vusion 2.6" (UU340) pogo programmer — v4
//
// Compact carrier (v3-style): 4 plates stacked 1/2/2/1 mm = 6 mm, 3 rows at
// 2 mm pitch (y = 0, 2, 4), pins down. Guide pegs live ON the plates (no base).
// A two-piece STRAP on +/-Y clamps the plates; its X-end tabs are extended so
// the M3 head/insert holes are fully surrounded (no broken-out wall).
//
// Pin/peg placement matches v2 / the board:
//   row0 y=0 : RX, +3V3
//   row1 y=2 : TX, DBG_ENA
//   row2 y=4 : RST, PB3, DATA, CLK, GND
//   guide pegs (1.8 mm board holes): (5.65, 0) and (5.65, 3.5)
//
// Parts (render one at a time):
//   plate1 plate2 plate3 plate4  -> carrier plates (pegs split across interfaces)
//   strap_head                   -> -Y strap: M3 clearance + head counterbore
//   strap_nut                    -> +Y strap: M3 heat-set inserts
//   assembly                     -> ghost (not for print)
//
// Hardware: 9x 0.68 mm pins, 2x M3 x ~20, 2x M3 heat-set inserts, 2x 1 mm dowels.
//
// OpenSCAD 2021.01.  openscad -D 'part="plate2"' -o plate2.stl this.scad

/* ============================ EDIT HERE ============================ */

pin_d    = 0.68;
ch       = 0.68;
tip      = 1.0;
pin_len  = 14.0;

cap_t      = 1.0;    // outer plate thickness
row_pitch  = 2.0;
carrier_h  = 8.0;    // full height (strap supports this)
carrier_l  = 15.24;  // header-seat length

row0_x = [2.0, 9.4];
row1_x = [0.0, 2.0];
row2_x = [0.0, 2.0, 9.4, 11.4, 13.4];

pegs     = [[5.65, 0.0], [5.65, 3.5]];  // board guide holes (x,y)
peg_d    = 1.6;
peg_prot = 2.5;

dowel_x  = [3.5, 7.5];   // along-Y alignment dowels (pin-free x)
dowel_d  = 1.0;
dowel_z  = 4.0;

// strap
y_fit      = 0.25;   // width tolerance across the stack
cw         = 4.0;    // strap thickness
tab        = 8.0;    // X-end extension so the M3 holes are fully surrounded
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

x0  = (carrier_l - 13.4) / 2;    // 0.92 -> carrier x from -x0 .. 13.4+x0
cx0 = -x0;
cx1 = 13.4 + x0;

yA = -cap_t - y_fit/2;                    // -Y strap inner face (stack bottom = -cap_t)
yB = 2*row_pitch + cap_t + y_fit/2;        // +Y strap inner face (stack top = 4+cap_t)
zs = carrier_h/2;
xs = [cx0 - tab/2, cx1 + tab/2];

assert(ch >= pin_d - 0.06 && ch <= pin_d + 0.10, "channel dia out of range");
assert(insert_depth + insert_recess <= cw, "insert deeper than strap");
echo(str("carrier ", carrier_l, " x ", yB - yA, " (fit ", y_fit, ") x ", carrier_h));
echo(str("guide pegs: ", pegs));
echo(str("strap tab: ", tab, "  screw xs: ", xs));

// ---- plates (pegs are clipped into each plate's Y slab) ------------
module clipped_peg(px, py, ya, yb) {
  intersection() {
    translate([px, py, -peg_prot]) cylinder(h = peg_prot + 0.05, d = peg_d);
    translate([-100, ya, -50]) cube([100 + cx1 + 50, yb - ya, 100]);  // Y slab
  }
}

module comb_plate(ya, yb, faces) {
  union() {
    difference() {
      translate([cx0, ya, 0]) cube([carrier_l, yb - ya, carrier_h]);
      for (f = faces) for (x = f[1])
        translate([x, f[0], -0.6]) cylinder(h = carrier_h + 1.2, d = ch);
      for (dx = dowel_x)
        translate([dx, ya - 0.1, dowel_z]) rotate([-90,0,0])
          cylinder(h = (yb - ya) + 0.2, d = dowel_d);
    }
    for (pg = pegs)
      if (pg[1] > ya - peg_d/2 && pg[1] < yb + peg_d/2)
        clipped_peg(pg[0], pg[1], ya, yb);
  }
}

module plate1() { comb_plate(-cap_t, 0, [[0.0, row0_x]]); }
module plate2() { comb_plate(0, row_pitch, [[0.0, row0_x], [row_pitch, row1_x]]); }
module plate3() { comb_plate(row_pitch, 2*row_pitch, [[row_pitch, row1_x], [2*row_pitch, row2_x]]); }
module plate4() { comb_plate(2*row_pitch, 2*row_pitch + cap_t, [[2*row_pitch, row2_x]]); }

// ---- strap ---------------------------------------------------------
module strap_head() {   // -Y jaw, screws enter from its outer face
  zc = zs;
  difference() {
    translate([cx0 - tab, yA - cw, 0]) cube([(cx1 + tab) - (cx0 - tab), cw, carrier_h]);
    for (sx = xs) {
      translate([sx, yA - cw - 0.1, zc]) rotate([-90,0,0])
        cylinder(h = cw + 0.2, d = bolt_clear);
      translate([sx, yA - cw - 0.05, zc]) rotate([-90,0,0])
        cylinder(h = head_depth + 0.1, d = head_d);
    }
  }
}

module strap_nut() {    // +Y jaw, inserts open toward the stack
  zc = zs;
  difference() {
    translate([cx0 - tab, yB, 0]) cube([(cx1 + tab) - (cx0 - tab), cw, carrier_h]);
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
