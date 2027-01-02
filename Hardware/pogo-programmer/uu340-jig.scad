// UU340 (Vusion 2.6") drop-in pogo programmer jig
//
// Screen side up, component/pad side down. The operator drops the tag into the
// frame pocket and presses it down onto 9 P50-E2 pins. The pin carrier is a
// 4-slat stack clamped between two M3x12 jaws; the stack sits in the Y carriage,
// which sits in the X carriage. One M3 screw pushes each axis against an
// integral printed leaf spring.
//
// Hardware (fully threaded):

//   4x M3x20 pan/socket screws   frame + base -> bottom plate
//   2x M3x12                     slat clamp jaws (self-tap into back jaw)
//   1x M3x12                     X push screw (self-tap into base wall)
//   1x M3x20                     Y push screw (self-tap into X carriage)
//   9x P50-E2 pogo pins          0.68 barrel, 16.55 overall
//
// Assembly: the X/Y leaf springs print 2 mm preloaded; flex each spring
// inward by hand while lowering its carriage past the mating wall.
//
// Coordinates: jig view (screen up), x right, y up, PCB underside at z=0.
// Pad side of the reference model is flipped: y_jig = 36.6 - y_ref.
//
// OpenSCAD 2021.01. Export parts with export-uu340-jig-stl.sh.

/* ============================ EDIT HERE ============================ */

// PCB (jig orientation)
pcb_l   = 76.1;
pcb_w   = 36.6;
pcb_t   = 0.88;
pcb_r   = 2.0;
notch_x  = 0.90;
notch_y0 = 3.8;     // 36.6 - reference y1 (32.8)
notch_y1 = 28.6;    // 36.6 - reference y0 (8.0)

// Connected pads only (9)
signals = [
  [34.50, 23.00],   // RX
  [41.75, 23.00],   // 3V3
  [32.50, 24.98],   // TX
  [34.50, 24.98],   // DBG_ENA
  [32.50, 26.98],   // RST
  [34.50, 26.98],   // PB3
  [41.75, 26.98],   // DATA
  [43.75, 26.98],   // CLK
  [45.75, 26.98]    // GND
];

// Outer envelope / frame
margin  = 12.0;
wall    = 6.0;
outer_l = pcb_l + 2*margin;   // 100.1
outer_w = pcb_w + 2*margin;   // 60.6
pcb_clear = 0.40;   // per side at pocket floor
pocket_flare = 1.025; // tapered lead-in at pocket top

// Finger relief through the front long side. X span matches the base's
// 24 mm tail/wire opening so it sits along the same part of the long side.
finger_x0 = 27.0;
finger_x1 = 51.0;
finger_y1 = 2.0;    // reaches 2 mm under the tag edge

// Pin / slat geometry
pin_d      = 0.68;
pin_len    = 16.55;
pin_tip    = 1.0;       // rest tip above PCB underside; compressed to 0
pin_ch     = 0.72;
slat_l     = 29.5;
slat_w     = 5.98;
slat_z0    = -11.0;
slat_z1    = -4.0;
slat_t     = slat_z1 - slat_z0;
slat_x0    = 24.2;
slat_x1    = 53.7;
slat_y0    = 22.0;
slat_y1    = 27.98;
row_ys     = [23.0, 24.98, 26.98];
clamp_xs   = [28.2, 50.0];
clamp_z    = -7.5;
clamp_d    = 3.4;
clamp_pilot = 2.7;
clamp_jaw_x0 = 24.2;
clamp_jaw_l  = 29.5;

// Carriages
x_z0 = -15.0;
x_z1 = -9.0;
x_x0 = 2.0;
x_x1 = 76.1;
x_y0 = 10.0;
x_y1 = 40.0;
y_z0 = -13.0;
y_z1 = -9.0;
y_x0 = 22.5;
y_x1 = 55.5;
y_y0 = 19.0;
y_y1 = 32.0;
y_pocket_x0 = 22.35;
y_pocket_x1 = 55.65;
y_pocket_y0 = 12.0;
y_pocket_y1 = 34.0;
slat_recess_x0 = 24.0;
slat_recess_x1 = 53.9;
slat_recess_y0 = 21.8;
slat_recess_y1 = 28.18;

// Bottom plate
plate_t = 4.0;
plate_z0 = -21.0;
plate_screw_pilot = 2.7;
// Slot under the 9-pin grid for the female DuPont connector bodies (adjust
// to suit the connector housings); locked in by the 4 mm plate thickness.
dupont_slot_x0 = 30.8;
dupont_slot_x1 = 47.5;
dupont_slot_y0 = 21.2;
dupont_slot_y1 = 28.8;
dupont_slot_r  = 2.5;

// Printed leaf springs: 1.2 mm thick (3 perimeters), 2 mm installed preload

// Screw positions / pilot sizes
corner_xy = [[-6.0, -6.0], [82.1, -6.0], [-6.0, 42.6], [82.1, 42.6]];
frame_screw_clear = 3.4;
frame_screw_cb    = 5.8;
frame_screw_cb_d  = 3.0;
base_screw_clear  = frame_screw_clear;
x_pilot_d = 2.7;
y_pilot_d = 2.7;

// Push screws
x_screw_y = 25.0;
x_screw_z = -11.5;
y_screw_x = 39.1;
y_screw_z = -11.5;
y_base_slot_w = 8.0;
y_base_slot_h = 3.4;

// PCB / panel ghosts (assembly only)
panel_l  = 71.82;
panel_w  = 36.3;
panel_t  = 1.18;
panel_x0 = 1.35;
panel_y0 = (pcb_w - panel_w)/2;

part = "assembly";

/* =================================================================== */

$fn = 48;

assert(abs(slat_l - (slat_x1 - slat_x0)) < 1e-6, "slat_l mismatch");
assert(abs(slat_w - (slat_y1 - slat_y0)) < 1e-6, "slat_w mismatch");
assert(pin_ch > pin_d && pin_ch <= pin_d + 0.10, "pin channel diameter");
assert(y_pocket_x0 < y_x0 && y_pocket_x1 > y_x1, "Y pocket X clearance missing");
assert(slat_recess_x0 < slat_x0 && slat_recess_x1 > slat_x1, "slat recess X clearance missing");
assert(slat_recess_y0 < slat_y0 && slat_recess_y1 > slat_y1, "slat recess Y clearance missing");

module rrect(w, h, r) {
  if (r <= 0) square([w, h]);
  else hull()
    for (x = [r, w - r], y = [r, h - r])
      translate([x, y]) circle(r = r);
}

// PCB material at clearance off (offset outward, notch clearance kept)
module pcb_cavity_2d(off) {
  difference() {
    translate([-off, -off])
      rrect(pcb_l + 2*off, pcb_w + 2*off, pcb_r + off);
    translate([-1, notch_y0 + off])
      square([notch_x - off + 1, (notch_y1 - notch_y0) - 2*off]);
  }
}

module pcb_outline_2d() {
  difference() {
    rrect(pcb_l, pcb_w, pcb_r);
    translate([-1, notch_y0]) square([notch_x + 1, notch_y1 - notch_y0]);
  }
}

module corner_pads_2d() {
  // extend 3 mm into the frame rim so the pads are solidly unioned
  for (p = [[-3, -3], [pcb_l - 5, -3], [-3, pcb_w - 4], [pcb_l - 5, pcb_w - 4]])
    translate(p) square([8, 7]);
}

module frame() {
  difference() {
    translate([-margin, -margin, -5])
      cube([outer_l, outer_w, 7]);

    // top drop-in pocket, flared toward the mouth
    translate([pcb_l/2, pcb_w/2, 0])
      linear_extrude(height = 3, scale = pocket_flare)
        translate([-pcb_l/2, -pcb_w/2, 0])
          pcb_cavity_2d(pcb_clear);

    // open underside except four corner support pads
    translate([0, 0, -6])
      linear_extrude(height = 6.001)
        difference() {
          pcb_cavity_2d(pcb_clear);
          corner_pads_2d();
        }

    // large finger relief on the front long side, aligned with the base hole
    translate([finger_x0, -margin - 1, -6])
      cube([finger_x1 - finger_x0, margin + 1 + finger_y1, 9]);

    // frame -> base screws
    for (p = corner_xy) {
      translate([p[0], p[1], -6]) cylinder(h = 10, d = frame_screw_clear);
      translate([p[0], p[1], -1]) cylinder(h = frame_screw_cb_d + 0.1, d = frame_screw_cb);
    }
  }
}

module base_body() {
  difference() {
    translate([-margin, -margin, -17])
      cube([outer_l, outer_w, 12]);

    // open cavity, floor top at z=-15
    translate([-margin + wall, -margin + wall, -15])
      cube([outer_l - 2*wall, outer_w - 2*wall, 11]);

    // pin tail / wire opening
    translate([27, 18, -18]) cube([24, 14, 4]);

    // Y push screw slot in back wall
    translate([y_screw_x - y_base_slot_w/2, 42.1, y_screw_z - y_base_slot_h/2])
      cube([y_base_slot_w, 7, y_base_slot_h]);
  }
}

module base() {
  difference() {
    union() {
      base_body();

      // corner bosses around the frame screws
      for (p = corner_xy)
        translate([p[0], p[1], -17]) cylinder(h = 12, d = 8);

      // X carriage guide rails
      translate([-margin + wall, 7.0, -15])
        cube([outer_l - 2*wall, 2.75, 2]);
      translate([-margin + wall, 40.25, -15])
        cube([outer_l - 2*wall, 2.35, 2]);
    }

    // frame -> base clearance holes (screws anchor in the bottom plate)
    for (p = corner_xy)
      translate([p[0], p[1], -18])
        cylinder(h = 14, d = base_screw_clear);

    // X push screw pilot in right wall
    translate([81.5, x_screw_y, x_screw_z]) rotate([0, 90, 0])
      cylinder(h = 7.2, d = x_pilot_d);
  }
}

module bottom_plate() {
  difference() {
    translate([-margin, -margin, plate_z0])
      cube([outer_l, outer_w, plate_t]);

    for (p = corner_xy)
      translate([p[0], p[1], plate_z0 - 1])
        cylinder(h = plate_t + 2, d = plate_screw_pilot);

    translate([0, 0, plate_z0 - 1])
      linear_extrude(height = plate_t + 2)
        translate([dupont_slot_x0, dupont_slot_y0])
          rrect(dupont_slot_x1 - dupont_slot_x0,
                dupont_slot_y1 - dupont_slot_y0,
                dupont_slot_r);
  }
}

module slat_plate(y0, y1) {
  difference() {
    translate([slat_x0, y0, slat_z0])
      cube([slat_l, y1 - y0, slat_t]);
    // half-channels at any row on this plate's boundaries
    for (ry = row_ys)
      if (ry >= y0 - 0.001 && ry <= y1 + 0.001)
        for (s = signals)
          if (abs(s[1] - ry) < 0.001)
            translate([s[0], ry, slat_z0 - 1])
              cylinder(h = slat_t + 2, d = pin_ch);
    // clamp screw clearance holes
    for (cx = clamp_xs)
      translate([cx, y0 - 1, clamp_z]) rotate([-90, 0, 0])
        cylinder(h = (y1 - y0) + 2, d = clamp_d);
  }
}

module slat1() { slat_plate(22.0, 23.0); }
module slat2() { slat_plate(23.0, 24.98); }
module slat3() { slat_plate(24.98, 26.98); }
module slat4() { slat_plate(26.98, 27.98); }

module slat_clamp_front() {
  difference() {
    translate([clamp_jaw_x0, 20.3, slat_z0]) cube([clamp_jaw_l, 1.5, slat_t]);
    for (cx = clamp_xs)
      translate([cx, 19.8, clamp_z]) rotate([-90, 0, 0])
        cylinder(h = 2.5, d = clamp_d);
  }
}

module slat_clamp_back() {
  difference() {
    translate([clamp_jaw_x0, 28.18, slat_z0]) cube([clamp_jaw_l, 3.82, slat_t]);
    for (cx = clamp_xs)
      translate([cx, 27.7, clamp_z]) rotate([-90, 0, 0])
        cylinder(h = 5.0, d = clamp_pilot);
  }
}

// X return leaf: root at x=-2, rest pad to x=-8, preloaded 2 mm by wall at x=-6
module x_leaf_2d() {
  translate([-8.0, 16.0]) square([5.6, 1.6]);          // contact nub
  translate([-3.2, 15.2]) square([2.4, 3.2]);          // free pad
  translate([-2.6, 16.0]) square([1.2, 16.0]);         // leaf
  translate([-2.6, 31.0]) square([5.6, 2.0]);          // root neck into carriage
}

module x_spring() {
  translate([0, 0, x_z0])
    linear_extrude(height = 4.0)
      x_leaf_2d();
}

module x_carriage() {
  difference() {
    union() {
      translate([x_x0, x_y0, x_z0])
        cube([x_x1 - x_x0, x_y1 - x_y0, x_z1 - x_z0]);
      x_spring();
    }

    // Y carriage pocket (2 mm floor; 4 mm walls)
    translate([y_pocket_x0, y_pocket_y0, -13])
      cube([y_pocket_x1 - y_pocket_x0, y_pocket_y1 - y_pocket_y0, 5]);

    // central opening for tails / wires
    translate([30, 20, -16])
      cube([18, 10, 9]);

    // Y push screw pilot through back wall (self-tap M3)
    translate([y_screw_x, 33.5, y_screw_z]) rotate([-90, 0, 0])
      cylinder(h = 7.0, d = y_pilot_d);
  }
}

// Y return leaf: root at y=15, rest pad to y=10, preloaded 2 mm by wall at y=12
module y_leaf_2d() {
  translate([30.6, 10.0]) square([1.8, 4.8]);          // contact nub
  translate([28.8, 13.4]) square([3.4, 3.2]);          // free pad
  translate([30.5, 14.4]) square([17.0, 1.2]);         // leaf
  translate([46.5, 14.4]) square([3.0, 5.6]);          // root neck into carriage
}

module y_spring() {
  translate([0, 0, y_z0])
    linear_extrude(height = 3.8)
      y_leaf_2d();
}

module y_carriage() {
  difference() {
    union() {
      translate([y_x0, y_y0, y_z0])
        cube([y_x1 - y_x0, y_y1 - y_y0, y_z1 - y_z0]);
      y_spring();
    }

    // stack pocket: slats and clamp jaws sit 2 mm deep, 0.2 mm side clearance
    translate([slat_recess_x0, 20.2, slat_z0])
      cube([slat_recess_x1 - slat_recess_x0,
            11.8, 3]);

    // central tail / wire opening under the slat stack
    translate([30, 22, y_z0 - 1])
      cube([18, 6, (y_z1 - y_z0) + 2]);

  }
}

module slat_stack() {
  slat1(); slat2(); slat3(); slat4();
}

module pins_ghost() {
  color("silver", 0.7)
    for (s = signals)
      translate([s[0], s[1], pin_tip - pin_len])
        cylinder(h = pin_len, d = pin_d);
}

module pcb_ghost() {
  color("darkgreen", 0.75)
    linear_extrude(height = pcb_t)
      pcb_outline_2d();
  color("gray", 0.7)
    translate([panel_x0, panel_y0, pcb_t])
      linear_extrude(height = panel_t)
        rrect(panel_l, panel_w, 1.0);
}

module assembly() {
  color("dimgray") base();
  color("darkslategray") bottom_plate();
  color("gray") x_carriage();
  color("lightgray") y_carriage();
  color("steelblue") slat_stack();
  color("orange") slat_clamp_front();
  color("orange") slat_clamp_back();
  color("palegreen") frame();
  pcb_ghost();
  pins_ghost();
}

module selected() {
  if (part == "assembly") assembly();
  else if (part == "frame") translate([0, 0, 5]) frame();
  else if (part == "base") translate([0, 0, 17]) base();
  else if (part == "bottom_plate") translate([0, 0, 21]) bottom_plate();
  else if (part == "x_carriage") translate([0, 0, 15]) x_carriage();
  else if (part == "y_carriage") translate([0, 0, 13]) y_carriage();
  else if (part == "slat1") translate([0, 0, 11]) slat1();
  else if (part == "slat2") translate([0, 0, 11]) slat2();
  else if (part == "slat3") translate([0, 0, 11]) slat3();
  else if (part == "slat4") translate([0, 0, 11]) slat4();
  else if (part == "slat_clamp_front") translate([0, 0, 11]) slat_clamp_front();
  else if (part == "slat_clamp_back") translate([0, 0, 11]) slat_clamp_back();
}

selected();
