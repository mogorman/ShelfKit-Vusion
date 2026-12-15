// Vusion 2.6" (UU340) pogo programmer — v3, compact header-replacement carrier
//
// Goal: drop into the Printables "Flash adapter with pogo test pins" (122176)
// where its 1x6 Dupont header (~15.24 x 2.54) normally sits. The adapter is a
// clamshell whose top has two tabs that squeeze the header along Y; this carrier
// is sized to that seat (~15.24 x 6) and uses the same tabs (or a dab of glue)
// to clamp, so no M3 bolts are needed in the small part.
//
// Tolerance fix carried over from v2: the pins do NOT go in deep 0.72 mm holes.
// They sit in open half-grooves between thin plates. With 3 rows at 2 mm pitch
// the stack is 1 + 2 + 2 + 1 = 6 mm thick:
//   plate1 (1mm) | plate2 (2mm) | plate3 (2mm) | plate4 (1mm)
//   row0 at y=1  | row1 at y=3  | row2 at y=5
// Pins are vertical (Z), tips DOWN toward the PCB, tails up for soldering.
//
// Pin x positions are the same board grid as v2 (mirrored across X):
//   row0 : RX, +3V3
//   row1 : TX, DBG_ENA
//   row2 : RST, PB3, DATA, CLK, GND
//
// Print: plate1/plate4 flat; plate2/plate3 standing on their long edge (both
// grooved faces vertical). Assemble with the two 1 mm alignment dowels; squeeze
// with the adapter tabs, or glue.
//
// OpenSCAD 2021.01.   openscad -D 'part="plate2"' -o plate2.stl this.scad

/* ============================ EDIT HERE ============================ */

pin_d      = 0.68;
ch         = 0.68;   // half-groove channel dia (=pin for snug; 0.64-0.66 for grip)

carrier_l  = 15.24;  // along the header length (X)
cap_t      = 1.0;    // outer plate thickness (Y)
row_pitch  = 2.0;    // row spacing (Y)
carrier_h  = 8.0;    // height (Z)

tip        = 1.0;    // pin protrusion below the carrier bottom
pin_len    = 14.0;

x0         = (carrier_l - 13.4) / 2;   // centre the 13.4 mm pin span

row0_x = [2.0, 9.4];
row1_x = [0.0, 2.0];
row2_x = [0.0, 2.0, 9.4, 11.4, 13.4];

yv0 = cap_t;
yv1 = cap_t + row_pitch;
yv2 = cap_t + 2 * row_pitch;

dowels   = true;
dowel_d  = 1.0;
dowel_x  = [6.0, 7.5];
dowel_z  = carrier_h / 2;

flip_x = true;   // matches the board orientation used in v2

part = "assembly";   // assembly | plate1 | plate2 | plate3 | plate4

/* =================================================================== */

$fn = 48;

npins = len(row0_x) + len(row1_x) + len(row2_x);
assert(npins == 9, "expected 9 pins");
assert(ch >= pin_d - 0.06 && ch <= pin_d + 0.10, "channel dia out of range");

width = cap_t + 2*row_pitch + cap_t;   // total Y
echo(str("pins: ", npins));
echo(str("carrier: ", carrier_l, " x ", width, " x ", carrier_h, " mm"));
echo(str("row pitch: ", row_pitch, "  (rows at y=", yv0, ",", yv1, ",", yv2, ")"));
echo(str("pin span x: ", x0, "..", x0+13.4));
echo(str("tail above carrier: ", pin_len - (tip + carrier_h), " mm"));
assert(pin_len - (tip + carrier_h) > 0, "pin too short for carrier height");

module carrier_plate(ya, yb, faces) {
  difference() {
    translate([0, ya, 0]) cube([carrier_l, yb - ya, carrier_h]);
    for (f = faces) for (px = f[1])
      translate([x0 + px, f[0], -0.6]) cylinder(h = carrier_h + 1.2, d = ch);
    if (dowels)
      for (dx = dowel_x)
        translate([dx, ya - 0.1, dowel_z]) rotate([-90,0,0])
          cylinder(h = (yb - ya) + 0.2, d = dowel_d);
  }
}

module plate1() { carrier_plate(0,   yv0, [[yv0, row0_x]]); }
module plate2() { carrier_plate(yv0, yv1, [[yv0, row0_x], [yv1, row1_x]]); }
module plate3() { carrier_plate(yv1, yv2, [[yv1, row1_x], [yv2, row2_x]]); }
module plate4() { carrier_plate(yv2, yv2 + cap_t, [[yv2, row2_x]]); }

module pins_ghost() {
  color("silver", 0.7)
    for (px = row0_x) translate([x0+px, yv0, -tip]) cylinder(h = pin_len, d = pin_d);
  color("silver", 0.7)
    for (px = row1_x) translate([x0+px, yv1, -tip]) cylinder(h = pin_len, d = pin_d);
  color("silver", 0.7)
    for (px = row2_x) translate([x0+px, yv2, -tip]) cylinder(h = pin_len, d = pin_d);
  if (dowels)
    color("orange", 0.7)
      for (dx = dowel_x)
        translate([dx, -0.1, dowel_z]) rotate([-90,0,0]) cylinder(h = width + 0.2, d = dowel_d);
}

module assembly() {
  plate1(); plate2(); plate3(); plate4();
  pins_ghost();
}

module selected() {
  if (part == "assembly") assembly();
  else if (part == "plate1") plate1();
  else if (part == "plate2") plate2();
  else if (part == "plate3") plate3();
  else if (part == "plate4") plate4();
}

if (flip_x) mirror([1, 0, 0]) selected();
else selected();
