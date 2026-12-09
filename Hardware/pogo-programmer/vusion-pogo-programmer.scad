// Vusion 2.6" (UU340) pogo-pin programmer — hand-held puck
//
// Contacts the test pads on the COMPONENT side of the tag. You press the puck
// onto the pad cluster by hand; the two locator posts drop into the 1.8 mm
// alignment holes. Only the 9 wired pads get pins; the "NO Connect" pads are
// skipped. 0.68 mm (P50) pogo pins, wires solder to the tails on top.
//
// Layout matches the board photo:
//   group 1 (left), rows x cols 3x2,   group 2 (right), rows x cols 3x3,
//   two 1.8 mm holes in one middle column of two rows.
// Coordinates below are (x, y) in mm, (0,0) = group-1 top-left (NO Connect) pad.
//   x -> right, y -> down toward the board's bottom edge.
//
// OpenSCAD 2021.01.   openscad -o puck.stl vusion-pogo-programmer.scad
// Part to show/export: "puck", "ghost", or "both".

/* ============================ EDIT HERE ============================ */

pitch = 2.0;      // mm, pad grid pitch (both axes)
pad_d = 1.2;      // test-pad diameter
X2    = 9.4;      // group-2 column offset from group 1 (mm), measured from photo
g2_dy = 0.0;      // group-2 row offset (mm); photo shows ~-0.15, negligible

// Connected pads only (9).  (row,col) -> (x,y):
//   group 1: x = col*2, y = row*2
//   group 2: x = X2 + col*2, y = g2_dy + row*2
signals = [
  ["RX",      1 * pitch, 0 * pitch],              // row0 col1
  ["TX",      0 * pitch, 1 * pitch],              // row1 col0
  ["DBG_ENA", 1 * pitch, 1 * pitch],              // row1 col1
  ["RST",     0 * pitch, 2 * pitch],              // row2 col0
  ["PB3",     1 * pitch, 2 * pitch],              // row2 col1
  ["3V3",     X2 + 0 * pitch, g2_dy + 0 * pitch], // row0 col0
  ["DATA",    X2 + 0 * pitch, g2_dy + 2 * pitch], // row2 col0
  ["CLK",     X2 + 1 * pitch, g2_dy + 2 * pitch], // row2 col1
  ["GND",     X2 + 2 * pitch, g2_dy + 2 * pitch]  // row2 col2
];

// Two 1.8 mm alignment holes: one column, two rows (photo-measured).
hole_d = 1.8;
holes  = [[5.65, 0.0], [5.65, 3.5]];

// Pogo pins (P50, 0.68 mm barrel)
pin_barrel_d       = 0.68;
pin_bore_d         = 0.72;   // barrel + press fit; ream with 0.72 mm drill
pin_tip_protrusion = 0.6;    // tips below the face; spring compresses on press
puck_t             = 7.0;    // puck thickness

// Locator posts (go into the 1.8 mm holes)
post_d          = 1.7;       // ~1.6 printed, fits 1.8 hole
post_protrusion = 2.5;
post_root       = 2.0;

// Body margins
mx    = 2.5;                 // beyond pads in x
my_lo = 1.2;                 // toward board interior (components are above this)
my_hi = 2.0;                 // toward board bottom edge (open)
corner_r = 1.0;
chamfer  = 0.5;

part = "puck";               // "puck" | "ghost" | "both"

/* =================================================================== */

$fn = 64;

assert(len(signals) == 9, "expected 9 wired pads");

all_x = concat([for (s = signals) s[1]], [for (h = holes) h[0]]);
all_y = concat([for (s = signals) s[2]], [for (h = holes) h[1]]);
xmin  = min(all_x) - mx;
xmax  = max(all_x) + mx;
ymin  = min(all_y) - my_lo;
ymax  = max(all_y) + my_hi;
body_l = xmax - xmin;
body_w = ymax - ymin;
cx = (xmin + xmax) / 2;
cy = (ymin + ymax) / 2;

echo(str("wired pads: ", len(signals)));
echo(str("DBG_ENA->GND c2c: ", sqrt(pow(signals[8][1] - signals[2][1], 2) + pow(signals[8][2] - signals[2][2], 2))));
echo(str("3V3->DATA c2c: ", sqrt(pow(signals[6][1] - signals[5][1], 2) + pow(signals[6][2] - signals[5][2], 2))));
echo(str("overall width (outer): ", max(all_x) - min(all_x) + pad_d));
echo(str("hole spacing: ", sqrt(pow(holes[1][0] - holes[0][0], 2) + pow(holes[1][1] - holes[0][1], 2))));

module rounded_prism(l, w, h, r) {
  hull()
    for (x = [-l/2 + r, l/2 - r], y = [-w/2 + r, w/2 - r])
      translate([x, y, 0]) cylinder(h = h, r = r);
}

module puck() {
  difference() {
    union() {
      translate([cx, cy, 0])
        rounded_prism(body_l, body_w, puck_t, corner_r);

      for (h = holes)
        translate([h[0], h[1], -post_protrusion])
          cylinder(h = post_protrusion + post_root, d = post_d);
    }

    for (s = signals) {
      // pin bore through the puck
      translate([s[1], s[2], -1])
        cylinder(h = puck_t + 2, d = pin_bore_d);
      // top lead-in countersink
      translate([s[1], s[2], puck_t - chamfer])
        cylinder(h = chamfer + 0.01, d1 = pin_bore_d, d2 = pin_bore_d + 0.5);
    }
  }
}

module ghost() {
  color("darkgreen", 0.35)
    translate([cx, cy, -0.8])
      rounded_prism(body_l, body_w, 0.6, corner_r);
  color("gold")
    for (s = signals)
      translate([s[1], s[2], 0]) cylinder(h = 0.05, d = pad_d);
  color("black")
    for (h = holes)
      translate([h[0], h[1], 0]) cylinder(h = 0.05, d = hole_d);
  color("silver", 0.6)
    for (s = signals)
      translate([s[1], s[2], -pin_tip_protrusion])
        cylinder(h = puck_t + pin_tip_protrusion, d = pin_barrel_d);
}

if (part == "puck" || part == "both") puck();
if (part == "ghost" || part == "both") ghost();
