// Vusion 2.6" (UU340) label back tray
//
// Holds the tag PCB with a slight snap on the two short ends and one CR2450
// coin cell in the left cell position. The PCB's existing battery clips retain
// the cell; the tray only gives it a through-hole and a pocket. The right cell
// position is left blank. The e-paper panel is not enclosed.
//
// Coordinate frame: x = PCB left -> right, y = PCB bottom -> top, z = 0 at the
// outside/back face, +z toward the display. The PCB component side is at
// pcb_z; the panel sits on the PCB front.
//
// OpenSCAD 2021.01.
//   openscad -D 'part="tray"'     -o stl/vusion-label-holder.stl this.scad
//   openscad -D 'part="template"' -o stl/vusion-label-holder-template.svg this.scad
// Part to show: "tray", "assembly", or "template".

/* ============================ EDIT HERE ============================ */

// PCB (measured)
pcb_l = 76.1;
pcb_w = 36.6;
pcb_t = 0.88;
pcb_r = 2.0;

// Tray
wall_t      = 1.2;    // end-wall thickness; the wall is the snap spring
pcb_clear   = 0.2;    // pocket clearance around the PCB
plate_t     = 2.0;    // back plate
corner_r    = 2.0;    // outer plate corner radius
support_w   = 1.0;    // corner posts under the PCB
rail_w      = 2.0;    // bottom support rail width

// Snap (left/right short ends only)
lip         = 0.30;   // how far the lip overlaps the PCB front
lip_h       = 0.60;   // lip height
lead        = 0.60;   // lead-in height above the lip
tab_w       = 6.0;    // snap tab width
slot_w      = 0.4;    // slot on each side of a tab
tab_base    = 1.0;    // attached height at the plate

// CR2450 (left position, from the PCB lower-left)
cell_d      = 24.5;
cell_t      = 5.0;
cell_lift   = 1.1;    // clips hold the cell this far off the PCB
cell_clear  = 0.3;    // cell to back plate
cell_hole_d = 25.5;   // through-hole in the back plate
cell_x      = 25.2;
cell_y      = 18.3;
cell_x_right = pcb_l - cell_x;   // blank right position, for the template

// FPC / connector opening in the left end wall
fpc_w       = 18.0;   // 16.4 x 4 mm connector; extra clearance is fine
fpc_y       = 18.3;   // vertically centred

// PCB locator holes (1.8 mm), from the PCB lower-left
pegs_on     = true;
peg_xy      = [[40.2, 11.7], [40.2, 15.2]];
peg_d       = 1.6;
peg_boss_d  = 2.0;
peg_lead    = 0.6;

// Panel ghost (for the assembly view only)
panel_l     = 71.82;
panel_w     = 36.3;
panel_t     = 1.18;

part = "tray";        // tray | assembly | template

/* =================================================================== */

$fn = 64;

outer_l = pcb_l + 2*pcb_clear + 2*wall_t;
outer_w = pcb_w + 0.4;                 // 0.4 top clearance, bottom edge flush

pcb_x0  = wall_t + pcb_clear;
pcb_y0  = 0;
pcb_z   = plate_t + cell_clear + cell_t + cell_lift;
pcb_front = pcb_z + pcb_t;

lip_top = pcb_front + lip_h;
wall_top = lip_top + lead;

cell_cx = pcb_x0 + cell_x;
cell_cy = pcb_y0 + cell_y;
cell_right_cx = pcb_x0 + cell_x_right;

lip_protrude = pcb_clear + lip;

assert(pcb_l > 0 && pcb_w > 0 && pcb_t > 0, "PCB dimensions must be positive");
assert(cell_hole_d > cell_d, "cell hole must clear the cell");
assert(cell_cx - cell_hole_d/2 > wall_t, "cell hole hits the left wall");
assert(cell_cy - cell_hole_d/2 > 0, "cell hole hits the bottom edge");
assert(cell_cy + cell_hole_d/2 < outer_w, "cell hole hits the top edge");
assert(fpc_w < outer_w, "FPC opening is wider than the tray");
assert(lip + pcb_clear < wall_t, "snap lip protrudes more than the wall");
assert(tab_w + 2*slot_w < fpc_y - fpc_w/2, "left bottom tab does not fit");

echo(str("PCB ", pcb_l, " x ", pcb_w, " x ", pcb_t));
echo(str("outer ", outer_l, " x ", outer_w, " x ", wall_top));
echo(str("cell hole ", cell_hole_d, " at (", cell_cx, ", ", cell_cy, ")"));
echo(str("PCB z ", pcb_z, "..", pcb_front, ", wall top ", wall_top));
for (p = peg_xy)
  echo(str("peg at (", pcb_x0 + p[0], ", ", pcb_y0 + p[1], ")"));

module rounded_rect_2d(w, h, r) {
  hull()
    for (x = [r, w - r], y = [r, h - r])
      translate([x, y]) circle(r = r);
}

module plate() {
  linear_extrude(plate_t)
    rounded_rect_2d(outer_l, outer_w, corner_r);
}

module end_walls() {
  // left and right full-height end walls
  translate([0, 0, 0]) cube([wall_t, outer_w, wall_top]);
  translate([outer_l - wall_t, 0, 0])
    cube([wall_t, outer_w, wall_top]);

  // four corner posts under the PCB; clear of the snap tabs
  for (x = [wall_t, outer_l - wall_t - support_w])
    for (y = [0.2, outer_w - 0.2 - support_w])
      translate([x, y, 0]) cube([support_w, support_w, pcb_z]);

  // bottom rail under the PCB edge
  translate([pcb_x0, 0, 0]) cube([pcb_l, rail_w, pcb_z]);
}

module lip_block(x_face, x_tip, y0, y1) {
  xlo = min(x_face, x_tip);
  xhi = max(x_face, x_tip);
  hull() {
    translate([x_face - 0.01, y0, pcb_front - lip_protrude])
      cube([0.02, y1 - y0, 0.02]);
    translate([xlo, y0, pcb_front])
      cube([xhi - xlo, y1 - y0, lip_h]);
    translate([x_face - 0.01, y0, wall_top])
      cube([0.02, y1 - y0, 0.02]);
  }
}

left_tabs = [
  [(fpc_y - fpc_w/2)/2 - tab_w/2, (fpc_y - fpc_w/2)/2 + tab_w/2],
  [(fpc_y + fpc_w/2 + outer_w)/2 - tab_w/2,
   (fpc_y + fpc_w/2 + outer_w)/2 + tab_w/2]
];
right_tabs = [
  [4.0, 4.0 + tab_w],
  [outer_w - 4.0 - tab_w, outer_w - 4.0]
];

module snap_tabs() {
  for (t = left_tabs)
    lip_block(wall_t, wall_t + lip_protrude, t[0], t[1]);
  for (t = right_tabs)
    lip_block(outer_l - wall_t, outer_l - wall_t - lip_protrude, t[0], t[1]);
}

module snap_slots() {
  for (t = left_tabs) {
    translate([-0.1, t[0] - slot_w, tab_base])
      cube([wall_t + 0.2, slot_w, wall_top - tab_base + 0.1]);
    translate([-0.1, t[1], tab_base])
      cube([wall_t + 0.2, slot_w, wall_top - tab_base + 0.1]);
  }
  for (t = right_tabs) {
    translate([outer_l - wall_t - 0.1, t[0] - slot_w, tab_base])
      cube([wall_t + 0.2, slot_w, wall_top - tab_base + 0.1]);
    translate([outer_l - wall_t - 0.1, t[1], tab_base])
      cube([wall_t + 0.2, slot_w, wall_top - tab_base + 0.1]);
  }
}

module pegs() {
  if (pegs_on)
    for (p = peg_xy) {
      x = pcb_x0 + p[0];
      y = pcb_y0 + p[1];
      translate([x, y, plate_t])
        cylinder(h = 2.0, d = peg_boss_d);
      translate([x, y, plate_t])
        cylinder(h = pcb_front - 0.1 - plate_t, d = peg_d);
      translate([x, y, pcb_front - 0.1 - peg_lead])
        cylinder(h = peg_lead + 0.01, d1 = peg_d, d2 = peg_d - 0.6);
    }
}

module cell_hole() {
  translate([cell_cx, cell_cy, -0.1])
    cylinder(h = plate_t + 0.2, d = cell_hole_d);
  translate([cell_cx, cell_cy, 0])
    cylinder(h = 0.8, d1 = cell_hole_d + 1.6, d2 = cell_hole_d);
  translate([cell_cx, cell_cy, plate_t - 0.8])
    cylinder(h = 0.8, d1 = cell_hole_d, d2 = cell_hole_d + 1.6);
}

module fpc_notch() {
  translate([-0.1, fpc_y - fpc_w/2, -0.1])
    cube([wall_t + 0.3, fpc_w, wall_top + 0.2]);
}

module tray() {
  difference() {
    union() {
      plate();
      end_walls();
      snap_tabs();
      pegs();
    }
    cell_hole();
    fpc_notch();
    snap_slots();
  }
}

module board_ghost() {
  color("green", 0.35)
    translate([pcb_x0, pcb_y0, pcb_z])
      linear_extrude(pcb_t)
        rounded_rect_2d(pcb_l, pcb_w, pcb_r);
}

module cell_ghost() {
  color("silver", 0.6)
    translate([cell_cx, cell_cy, plate_t + cell_clear])
      cylinder(h = cell_t, d = cell_d);
}

module panel_ghost() {
  color("gray", 0.35)
    translate([pcb_x0 + (pcb_l - panel_l)/2,
               pcb_y0 + (pcb_w - panel_w)/2,
               pcb_front])
      cube([panel_l, panel_w, panel_t]);
}

module outline_round(w, h, r, t = 0.2) {
  difference() {
    rounded_rect_2d(w, h, r);
    translate([t, t])
      rounded_rect_2d(w - 2*t, h - 2*t, max(0.01, r - t));
  }
}

module ring(d, t = 0.2) {
  difference() {
    circle(d = d);
    circle(d = d - 2*t);
  }
}

module template() {
  union() {
    difference() {
      rounded_rect_2d(outer_l, outer_w, corner_r);
      translate([0.3, 0.3])
        rounded_rect_2d(outer_l - 0.6, outer_w - 0.6, corner_r - 0.3);
      translate([-0.2, fpc_y - fpc_w/2])
        square([wall_t + 0.5, fpc_w]);
    }
    translate([pcb_x0, pcb_y0])
      outline_round(pcb_l, pcb_w, pcb_r, 0.25);
    translate([cell_cx, cell_cy]) {
      ring(cell_hole_d, 0.25);
      ring(cell_d, 0.15);
    }
    translate([cell_right_cx, cell_cy])
      ring(cell_d, 0.15);
    for (p = peg_xy)
      translate([pcb_x0 + p[0], pcb_y0 + p[1]])
        ring(1.8, 0.2);

    translate([cell_cx - 12, cell_cy + 14.5])
      text("CR2450", size = 3, halign = "center");
    translate([cell_right_cx - 10, cell_cy + 14.5])
      text("BLANK", size = 3, halign = "center");
    translate([pcb_x0 + 9, pcb_y0 - 3.5])
      text("PCB", size = 3, halign = "center");
  }
}

module selected() {
  if (part == "tray") tray();
  else if (part == "assembly") {
    tray();
    board_ghost();
    cell_ghost();
    panel_ghost();
  } else if (part == "template") template();
}

selected();
