// Vusion 2.6" (UU340) pogo-pin programmer — hand-held puck
// Contact pads on the component side of the tag; press onto the pad row by hand.
// 0.68 mm (P50) pogo pins. Wires solder to the exposed tails on top.
//
// OpenSCAD 2021.01.  Render:  openscad -o puck.stl vusion-pogo-programmer.scad
// Part to show/export: "puck", "ghost", or "both".
//
// Coordinate frame: x = along the pad row (+x to the right),
// y = across the row, z = up (body above the board, pads at z = 0).

/* ============================ EDIT HERE ============================ */

// Pad row (component side). Order left -> right as printed on the board.
pitch        = 2.0;   // mm between adjacent pads
pad_d        = 1.2;   // test-pad diameter
gap_3v3_data = 5.5;    // +3V3 -> DATA centre-to-centre (the 1.8 mm holes sit in this gap)

pads = [
  ["RX",                      0.0],
  ["TX",              1 * pitch],
  ["DBG_ENA",         2 * pitch],
  ["RST",             3 * pitch],
  ["PB3",             4 * pitch],
  ["3V3",             5 * pitch],
  ["DATA",   5 * pitch + gap_3v3_data],
  ["CLK",    6 * pitch + gap_3v3_data],
  ["GND",    7 * pitch + gap_3v3_data]
];

// Pogo pins (P50, 0.68 mm barrel)
pin_barrel_d      = 0.68;
pin_bore_d        = 0.72;   // barrel + press fit; ream with a 0.72 mm drill
pin_tip_protrusion = 0.6;   // tips stick out below the face (spring compresses on press)
puck_t            = 7.0;    // puck thickness

// Locator posts into the two 1.8 mm PCB holes.
// Measure the hole centres on your board, set post_xy and posts = true.
// post_xy is in the same frame as pads (mm): [[x,y],[x,y]].
posts           = false;
post_d          = 1.7;      // prints as ~1.6, fits a 1.8 mm hole
post_protrusion = 2.5;      // how far below the face the posts reach
post_root       = 2.0;      // how far the posts grow up into the puck
post_xy         = [[0,0],[0,0]];   // TODO: measure, e.g. [[11.0,1.5],[13.0,1.5]]

// Puck body
end_margin     = 2.5;
side_margin    = 4.0;   // body width is 2x this; shift body_y_offset to clear parts above the row
body_y_offset  = 0.0;   // +y = toward the board interior (components); -y = toward board edge
corner_r       = 1.0;
chamfer        = 0.5;

part = "puck";   // "puck" | "ghost" | "both"

/* =================================================================== */

$fn = 64;

// ---- sanity checks -------------------------------------------------
assert(len(pads) == 9, "expected 9 pads");
assert(posts == false || post_xy[0] != post_xy[1], "set the two post positions");
echo(str("pads: ", len(pads)));
echo(str("pitch (want 2.0): ", pads[1][1] - pads[0][1]));
echo(str("3V3->DATA (want 5.5): ", pads[6][1] - pads[5][1]));
echo(str("DBG_ENA->GND: ", pads[8][1] - pads[2][1]));

minx = pads[0][1];
maxx = pads[len(pads) - 1][1];
row_span = maxx - minx;
body_l = row_span + 2 * end_margin;
body_w = 2 * side_margin;
cx = (minx + maxx) / 2;

module rounded_prism(l, w, h, r) {
  hull() {
    for (x = [-l/2 + r, l/2 - r], y = [-w/2 + r, w/2 - r])
      translate([x, y, 0]) cylinder(h = h, r = r);
  }
}

module puck() {
  difference() {
    union() {
      translate([cx, body_y_offset, 0])
        rounded_prism(body_l, body_w, puck_t, corner_r);

      if (posts)
        for (p = post_xy)
          translate([p[0], p[1], -post_protrusion])
            cylinder(h = post_protrusion + post_root, d = post_d);
    }

    // pin bores + top lead-in chamfer
    for (p = pads) {
      translate([p[1], 0, -1])
        cylinder(h = puck_t + 2, d = pin_bore_d);
      // top countersink for easy insertion
      translate([p[1], 0, puck_t - chamfer])
        cylinder(h = chamfer + 0.01, d1 = pin_bore_d, d2 = pin_bore_d + 0.5);
    }
  }
}

module ghost() {
  color("darkgreen", 0.35)
    translate([cx, body_y_offset, -0.8])
      rounded_prism(body_l, body_w, 0.6, corner_r);
  color("gold")
    for (p = pads)
      translate([p[1], 0, 0]) cylinder(h = 0.05, d = pad_d);
  if (posts)
    color("black")
      for (p = post_xy)
        translate([p[0], p[1], 0]) cylinder(h = 0.05, d = 1.8);
  color("silver", 0.6)
    for (p = pads)
      translate([p[1], 0, -pin_tip_protrusion])
        cylinder(h = puck_t + pin_tip_protrusion, d = pin_barrel_d);
}

if (part == "puck" || part == "both") puck();
if (part == "ghost" || part == "both") ghost();
