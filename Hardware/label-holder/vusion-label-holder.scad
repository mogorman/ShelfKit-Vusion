// Vusion 2.6" (UU340) label back tray
//
// variant = "label":      back tray with one CR2450 pocket; PCB snaps in on
//                         the two short ends; panel stays exposed.
// variant = "programmer": same tray with no coin-cell hole. The floor has a
//                         drop-in socket for the v5 pogo carrier (plates +
//                         strap), pins/pegs up. The bare PCB drops in
//                         component-side down and its weight sits on the pins.
//
// Coordinate frame: x = PCB left -> right (display view), y = PCB bottom ->
// top, z = 0 at the outside/back face, +z toward the display. The PCB
// component side is at pcb_z; the panel sits on the PCB front.
//
// OpenSCAD 2021.01.
//   openscad -D 'variant="label"'      -D 'part="tray"' -o stl/vusion-label-holder.stl this.scad
//   openscad -D 'variant="programmer"' -D 'part="tray"' -o stl/vusion-programmer-holder.stl this.scad
// Part to show: "tray", "assembly", or "template".

/* ============================ EDIT HERE ============================ */

variant = "label";     // label | programmer

// PCB (measured)
pcb_l = 76.1;
pcb_w = 36.6;
pcb_t = 0.88;
pcb_r = 2.0;

// Tray
wall_t      = 1.2;
pcb_clear   = 0.2;
corner_r    = 2.0;
support_w   = 1.0;
rail_w      = 2.0;

// Snap (left/right short ends only)
lip         = 0.30;
lip_h       = 0.60;
lead        = 0.60;
tab_w       = 6.0;
slot_w      = 0.4;
tab_base    = 1.0;

// CR2450 - label variant only. This is the component-side left cell, which is
// on the right in the display view (the board is seen from the front).
cell_d      = 24.5;
cell_t      = 5.0;
cell_lift   = 1.1;
cell_clear  = 0.3;
cell_hole_d = 25.5;
cell_x      = 50.9;
cell_y      = 18.3;
cell_x_right = pcb_l - cell_x;

// FPC / connector opening on the right end wall
fpc_w       = 18.0;
fpc_y       = 18.3;

// Tray locator holes (1.8 mm) - label variant only; the programmer locates
// the board with the pogo carrier's own guide pegs.
pegs_on     = (variant == "label");
peg_xy      = [[35.9, 11.7], [35.9, 15.2]];
peg_d       = 1.6;
peg_boss_d  = 2.0;
peg_lead    = 0.6;

// v5 pogo carrier cartridge - programmer variant only
carrier_strap_l = 31.24;
carrier_strap_w = 14.25;
carrier_h       = 8.0;
pin_tip         = 1.0;
socket_x        = 34.85;   // pad cluster centre, PCB coords
socket_y        = 13.2;
rim_clear       = 0.25;
rim_wall        = 2.0;
rim_h           = 2.0;
pocket_l        = 18.0;
pocket_w        = 9.0;
pocket_depth    = 5.0;
cable_w         = 8.0;
cable_depth     = 4.0;

// Pogo pin positions in PCB coordinates (v5 carrier, display-view orientation)
pins_xy = [
  [39.55, 15.2], [32.15, 15.2],
  [41.55, 13.2], [39.55, 13.2],
  [41.55, 11.2], [39.55, 11.2], [32.15, 11.2], [30.15, 11.2], [28.15, 11.2]
];

// Panel ghost (label assembly view only)
panel_l     = 71.82;
panel_w     = 36.3;
panel_t     = 1.18;

part = "tray";         // tray | assembly | template

/* =================================================================== */

$fn = 64;

plate_t = (variant == "programmer") ? 6.0 : 2.0;

outer_l = pcb_l + 2*pcb_clear + 2*wall_t;
outer_w = pcb_w + 0.4;

pcb_x0  = wall_t + pcb_clear;
pcb_y0  = 0;
pcb_z   = (variant == "programmer")
          ? plate_t + carrier_h + pin_tip
          : plate_t + cell_clear + cell_t + cell_lift;
pcb_front = pcb_z + pcb_t;

lip_top = pcb_front + lip_h;
wall_top = lip_top + lead;

cell_cx = pcb_x0 + cell_x;
cell_cy = pcb_y0 + cell_y;
cell_right_cx = pcb_x0 + cell_x_right;
blank_cx = cell_right_cx;

scx = pcb_x0 + socket_x;
scy = pcb_y0 + socket_y;

rim_inner_l = carrier_strap_l + 2*rim_clear;
rim_inner_w = carrier_strap_w + 2*rim_clear;
rim_outer_l = rim_inner_l + 2*rim_wall;
rim_outer_w = rim_inner_w + 2*rim_wall;

lip_protrude = pcb_clear + lip;

assert(pcb_l > 0 && pcb_w > 0 && pcb_t > 0, "PCB dimensions must be positive");
assert(cell_hole_d > cell_d, "cell hole must clear the cell");
assert(cell_cx - cell_hole_d/2 > wall_t, "cell hole hits the left wall");
assert(cell_cx + cell_hole_d/2 < outer_l - wall_t, "cell hole hits the right wall");
assert(cell_cy - cell_hole_d/2 > 0, "cell hole hits the bottom edge");
assert(cell_cy + cell_hole_d/2 < outer_w, "cell hole hits the top edge");
assert(fpc_w < outer_w, "FPC opening is wider than the tray");
assert(lip + pcb_clear < wall_t, "snap lip protrudes more than the wall");
assert(tab_w + 2*slot_w < fpc_y - fpc_w/2, "bottom right tab does not fit");
assert(scx - rim_outer_l/2 > wall_t, "socket hits the left wall");
assert(scx + rim_outer_l/2 < outer_l - wall_t, "socket hits the right wall");
assert(scy - rim_outer_w/2 > rail_w, "socket hits the bottom rail");
assert(scy + rim_outer_w/2 < outer_w, "socket hits the top edge");
if (variant == "programmer")
  assert(pocket_depth < plate_t, "carrier tails deeper than the base");

echo(str("variant ", variant));
echo(str("PCB ", pcb_l, " x ", pcb_w, " x ", pcb_t));
echo(str("outer ", outer_l, " x ", outer_w, " x ", wall_top));
echo(str("PCB z ", pcb_z, "..", pcb_front, ", wall top ", wall_top));
if (variant == "label")
  echo(str("cell hole ", cell_hole_d, " at (", cell_cx, ", ", cell_cy, ")"));
else
  echo(str("carrier socket at (", scx, ", ", scy, "), rim ", rim_outer_l, " x ", rim_outer_w));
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
  translate([0, 0, 0]) cube([wall_t, outer_w, wall_top]);
  translate([outer_l - wall_t, 0, 0])
    cube([wall_t, outer_w, wall_top]);

  for (x = [wall_t, outer_l - wall_t - support_w])
    for (y = [0.2, outer_w - 0.2 - support_w])
      translate([x, y, 0]) cube([support_w, support_w, pcb_z]);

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
  [1.65, 1.65 + tab_w],
  [outer_w - 1.65 - tab_w, outer_w - 1.65]
];
right_tabs = [
  [(fpc_y - fpc_w/2)/2 - tab_w/2, (fpc_y - fpc_w/2)/2 + tab_w/2],
  [(fpc_y + fpc_w/2 + outer_w)/2 - tab_w/2,
   (fpc_y + fpc_w/2 + outer_w)/2 + tab_w/2]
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
  translate([outer_l - wall_t - 0.2, fpc_y - fpc_w/2, -0.1])
    cube([wall_t + 0.3, fpc_w, wall_top + 0.2]);
}

module carrier_rim() {
  difference() {
    translate([scx - rim_outer_l/2, scy - rim_outer_w/2, plate_t])
      cube([rim_outer_l, rim_outer_w, rim_h]);
    translate([scx - rim_inner_l/2, scy - rim_inner_w/2, plate_t - 0.1])
      cube([rim_inner_l, rim_inner_w, rim_h + 0.2]);
  }
}

module carrier_pocket() {
  translate([scx - pocket_l/2, scy - pocket_w/2, plate_t - pocket_depth])
    cube([pocket_l, pocket_w, pocket_depth + 0.1]);
}

module carrier_groove() {
  translate([scx - cable_w/2, -0.1, plate_t - cable_depth])
    cube([cable_w, scy + 0.1, cable_depth + rim_h + 0.1]);
}

module tray() {
  difference() {
    union() {
      plate();
      end_walls();
      snap_tabs();
      pegs();
      if (variant == "programmer") carrier_rim();
    }
    if (variant == "label") cell_hole();
    if (variant == "programmer") {
      carrier_pocket();
      carrier_groove();
    }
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

module carrier_pegs_ghost() {
  color("orange", 0.75)
    for (p = peg_xy)
      translate([pcb_x0 + p[0], pcb_y0 + p[1], plate_t + carrier_h])
        cylinder(h = 2.5, d = peg_d);
}

module carrier_pins_ghost() {
  color("silver", 0.8)
    for (p = pins_xy)
      translate([pcb_x0 + p[0], pcb_y0 + p[1], plate_t + carrier_h])
        cylinder(h = pin_tip, d = 0.68);
}

module carrier_ghost() {
  color("blue", 0.22)
    translate([scx - carrier_strap_l/2, scy - carrier_strap_w/2, plate_t])
      cube([carrier_strap_l, carrier_strap_w, carrier_h]);
  carrier_pegs_ghost();
  carrier_pins_ghost();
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

module template_base() {
  difference() {
    rounded_rect_2d(outer_l, outer_w, corner_r);
    translate([0.3, 0.3])
      rounded_rect_2d(outer_l - 0.6, outer_w - 0.6, corner_r - 0.3);
    translate([outer_l - wall_t - 0.5, fpc_y - fpc_w/2])
      square([wall_t + 0.7, fpc_w]);
  }
}

module template_label() {
  union() {
    template_base();
    translate([pcb_x0, pcb_y0])
      outline_round(pcb_l, pcb_w, pcb_r, 0.25);
    translate([cell_cx, cell_cy]) {
      ring(cell_hole_d, 0.25);
      ring(cell_d, 0.15);
    }
    translate([blank_cx, cell_cy])
      ring(cell_d, 0.15);
    for (p = peg_xy)
      translate([pcb_x0 + p[0], pcb_y0 + p[1]])
        ring(1.8, 0.2);

    translate([cell_cx - 12, cell_cy + 14.5])
      text("CR2450", size = 3, halign = "center");
    translate([blank_cx - 10, cell_cy + 14.5])
      text("BLANK", size = 3, halign = "center");
    translate([pcb_x0 + 9, pcb_y0 - 3.5])
      text("PCB", size = 3, halign = "center");
  }
}

module template_programmer() {
  union() {
    template_base();
    translate([pcb_x0, pcb_y0])
      outline_round(pcb_l, pcb_w, pcb_r, 0.25);
    translate([scx - rim_outer_l/2, scy - rim_outer_w/2])
      outline_round(rim_outer_l, rim_outer_w, 0.01, 0.25);
    translate([scx - rim_inner_l/2, scy - rim_inner_w/2])
      outline_round(rim_inner_l, rim_inner_w, 0.01, 0.2);
    translate([scx - carrier_strap_l/2, scy - carrier_strap_w/2])
      outline_round(carrier_strap_l, carrier_strap_w, 0.01, 0.2);
    translate([scx - pocket_l/2, scy - pocket_w/2])
      outline_round(pocket_l, pocket_w, 0.01, 0.2);
    translate([scx - cable_w/2, 0])
      outline_round(cable_w, scy, 0.01, 0.2);
    for (p = peg_xy)
      translate([pcb_x0 + p[0], pcb_y0 + p[1]])
        ring(1.8, 0.2);
    translate([scx - 10, scy - rim_outer_w/2 - 4])
      text("POGO", size = 3, halign = "center");
    translate([pcb_x0 + 9, pcb_y0 - 3.5])
      text("PCB", size = 3, halign = "center");
  }
}

module template() {
  if (variant == "label") template_label();
  else template_programmer();
}

module selected() {
  if (part == "tray") tray();
  else if (part == "assembly") {
    tray();
    board_ghost();
    if (variant == "label") {
      cell_ghost();
      panel_ghost();
    } else {
      carrier_ghost();
    }
  } else if (part == "template") template();
}

selected();
