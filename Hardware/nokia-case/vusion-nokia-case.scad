// Minimal Nokia-3310-style case for the UU340 (Vusion 2.6") tag.
//
// Portrait screen, decorative keypad below it, one CR2450 held by the PCB's
// existing clips, and a horizontal lanyard slot through the solid top bar.
// Two printed parts: a front shell and a snap-on back cover.
//
// Coordinates: front view, x right, y up, z = 0 at the outer front face, +z
// toward the back. The PCB sits at z = pcb_z; the panel faces the front.
//
// OpenSCAD 2021.01.
//   openscad -D 'part="front"' -o stl/vusion-nokia-case-front.stl this.scad
//   openscad -D 'part="back"'  -o stl/vusion-nokia-case-back.stl  this.scad

/* ============================ EDIT HERE ============================ */

// Body
W          = 47.0;
H          = 130.0;
body_r     = 10.0;
wall       = 2.2;

// Measured UU340 stack
pcb_w      = 36.6;
pcb_h      = 76.1;
pcb_t      = 0.88;
pcb_r      = 2.0;
panel_w    = 36.3;
panel_h    = 71.82;
panel_t    = 1.18;
panel_x_off = 0.15;   // panel from PCB left edge
panel_y_off = 1.35;   // panel from PCB bottom edge
cell_d     = 24.5;
cell_t     = 5.0;
cell_lift  = 1.1;     // PCB clips hold the cell this far off the PCB
cell_clear = 0.3;     // cell to inside of back cover
cell_fit_clear = 0.20; // radial clearance in back-cover pocket
cell_pocket_ring_t = 1.4;
cell_pocket_h = 4.2;  // pocket ring height off the back plate
cell_seat_h = cell_clear - 0.05;  // rear support pad under the cell
cell_seat_d = cell_d - 0.8;
cell_x_rel = 18.3;    // cell centre from PCB left edge
cell_slot  = 0;       // 0 = lower PCB spot, 1 = upper PCB spot
// Two PCB cell centres, measured from the FPC/bottom edge of the PCB:
// 25.2 and 50.9 mm (25.7 mm apart), both centred across the 36.6 mm width.
cell_y_rel = (cell_slot == 0) ? 25.2 : pcb_h - 25.2;

// PCB placement in the body
pcb_x0     = (W - pcb_w)/2;
pcb_y0     = 40.83;

// Stack heights
front_t    = 1.6;
back_t     = 1.6;
pcb_z      = front_t + panel_t;
cell_z     = pcb_z + pcb_t + cell_lift;
shell_depth = cell_z + cell_t + cell_clear;
D          = shell_depth + back_t;

// Front window (0.15 mm clearance all round the panel)
window_clear = 0.15;
win_r      = 1.15;

// Lanyard slot through the top bar
slot_w     = 16.0;
slot_h     = 5.0;
slot_cy    = 124.0;

// Front cavity (stops below the lanyard slot so the bar stays solid)
cav_y1     = 118.0;
cav_r      = body_r - wall;

// PCB locator ribs and front stops
loc_clear  = 0.15;
loc_t      = 0.8;
rail_t     = 1.0;
loc_z1     = pcb_z + pcb_t + 0.09;
stop_h     = panel_t;

// Decorative keypad grooves on the outer front face
key_w      = 8.6;
key_h      = 4.6;
key_gap_x  = 2.0;
key_gap_y  = 1.6;
key_x0     = 8.6;
key_row0   = 9.0;
nav_w      = 15.4;
nav_h      = 4.6;
nav_y0     = 33.8;
nav_r      = 2.3;
groove_w   = 0.55;
groove_d   = 0.5;

// Back-cover locating ring and snap tabs
plug_clear = 0.25;
ring_t     = 1.2;
ring_h     = 3.0;
tab_t      = 0.8;
tab_w      = 4.0;
tab_len    = 6.5;
tab_gap    = 0.6;
nib_protrude = 0.60;
nib_w      = 2.8;
nib_release_len = 0.35;
nib_flat_len = 0.25;
nib_lead_len = 0.50;
snap_ys    = [40.0, 95.0];
snap_pocket_w = 3.2;
snap_pocket_h = 1.4;
snap_z     = 5.0;
snap_clear = 0.05;

// Finger notch in the bottom of the back plate
finger_r   = 3.0;
finger_cy  = -1.0;

part = "assembly";     // front | back | assembly

/* =================================================================== */

$fn = 48;

panel_x0 = pcb_x0 + panel_x_off;
panel_y0 = pcb_y0 + panel_y_off;
panel_x1 = panel_x0 + panel_w;
panel_y1 = panel_y0 + panel_h;

win_x0 = panel_x0 - window_clear;
win_y0 = panel_y0 - window_clear;
win_w  = panel_w + 2*window_clear;
win_h  = panel_h + 2*window_clear;

cell_cx = pcb_x0 + cell_x_rel;
cell_cy = pcb_y0 + cell_y_rel;

notch_x0 = pcb_x0 + 8.0;
notch_x1 = pcb_x0 + 32.8;
notch_d  = 0.9;

plug_x0 = wall + plug_clear;
plug_x1 = W - wall - plug_clear;
plug_y0 = wall + plug_clear;
plug_y1 = cav_y1 - plug_clear;
plug_w  = plug_x1 - plug_x0;
plug_h  = plug_y1 - plug_y0;
plug_r  = body_r - wall - plug_clear;

tab_x0 = plug_x0;
tab_tip_z = back_t + tab_len;
nib_x  = tab_x0 - nib_protrude;
nib_z0 = D - (snap_z + snap_pocket_h/2 - snap_clear);
nib_z1 = nib_z0 + nib_release_len;
nib_z2 = nib_z1 + nib_flat_len;
nib_z3 = nib_z2 + nib_lead_len;
pad_tip_z = D - (pcb_z + pcb_t);

assert(W > pcb_w, "body narrower than PCB");
assert(panel_x0 > win_x0 && panel_x1 < win_x0 + win_w, "panel X window");
assert(panel_y0 > win_y0 && panel_y1 < win_y0 + win_h, "panel Y window");
assert(cell_cx - cell_d/2 > pcb_x0, "cell overhangs PCB left");
assert(cell_cx + cell_d/2 < pcb_x0 + pcb_w, "cell overhangs PCB right");
assert(cell_slot == 0 || cell_slot == 1, "cell_slot must be 0 or 1");
assert(cell_cx - cell_d/2 - cell_fit_clear - cell_pocket_ring_t > wall,
       "cell pocket hits left wall");
assert(cell_cx + cell_d/2 + cell_fit_clear + cell_pocket_ring_t < W - wall,
       "cell pocket hits right wall");
assert(notch_x0 > pcb_x0 && notch_x1 < pcb_x0 + pcb_w, "notch position");
assert(pcb_x0 + pcb_w < plug_x1 - ring_t, "PCB hits back ring");
assert(pcb_y0 + pcb_h < cav_y1, "PCB hits cavity top");
assert(cav_y1 <= slot_cy - slot_h/2 - 3.0, "lanyard bottom wall too thin");
assert(H >= slot_cy + slot_h/2 + 3.0, "lanyard top wall too thin");
assert(groove_d < front_t, "keypad groove cuts through front");
assert(nib_z0 > D - (snap_z + snap_pocket_h/2) - 0.01, "nib below pocket");
assert(nib_z3 < D - (snap_z - snap_pocket_h/2) + 0.01, "nib above pocket");
assert(tab_tip_z > nib_z3 + 0.2, "snap tab tip too short");

module rrect(w, h, r) {
  if (r <= 0) square([w, h]);
  else hull()
    for (x = [r, w - r], y = [r, h - r])
      translate([x, y]) circle(r = r);
}

module rr_at(x0, y0, w, h, r) {
  translate([x0, y0]) rrect(w, h, r);
}

module body_2d() {
  rrect(W, H, body_r);
}

module cavity_2d() {
  rr_at(wall, wall, W - 2*wall, cav_y1 - wall, cav_r);
}

module slot_2d() {
  rr_at(W/2 - slot_w/2, slot_cy - slot_h/2, slot_w, slot_h, slot_h/2);
}

module window_2d() {
  rr_at(win_x0, win_y0, win_w, win_h, win_r);
}

module groove_ring(x0, y0, w, h, r) {
  difference() {
    rr_at(x0, y0, w, h, r);
    rr_at(x0 + groove_w, y0 + groove_w,
          w - 2*groove_w, h - 2*groove_w,
          max(0.01, r - groove_w));
  }
}

module keypad_2d() {
  for (row = [0:3])
    for (col = [0:2])
      translate([key_x0 + col*(key_w + key_gap_x),
                 key_row0 + row*(key_h + key_gap_y)])
        groove_ring(0, 0, key_w, key_h, 1.2);
  nav_x0 = (W - nav_w)/2;
  translate([nav_x0, nav_y0])
    groove_ring(0, 0, nav_w, nav_h, nav_r);
}

module front_stops() {
  // Top stop
  translate([pcb_x0 + 1.0, panel_y1 + window_clear, front_t])
    cube([pcb_w - 2.0, pcb_y0 + pcb_h - 0.18 - (panel_y1 + window_clear),
          stop_h]);
  // Bottom stops beside the FPC notch
  translate([pcb_x0 + 1.2, pcb_y0 + 0.15, front_t])
    cube([6.5, panel_y0 - window_clear - (pcb_y0 + 0.15), stop_h]);
  translate([38.1, pcb_y0 + 0.15, front_t])
    cube([2.4, panel_y0 - window_clear - (pcb_y0 + 0.15), stop_h]);
}

module side_rails() {
  y0 = pcb_y0 + 1.2;
  y1 = pcb_y0 + pcb_h - 1.2;
  // left
  translate([pcb_x0 - loc_clear - rail_t, y0, front_t])
    cube([rail_t, y1 - y0, loc_z1 - front_t]);
  // right
  translate([pcb_x0 + pcb_w + loc_clear, y0, front_t])
    cube([rail_t, y1 - y0, loc_z1 - front_t]);
}

module end_locators() {
  x0 = pcb_x0 + 1.0;
  xw = pcb_w - 2.0;
  // Top edge locator
  translate([x0, pcb_y0 + pcb_h + loc_clear, front_t])
    cube([xw, loc_t, loc_z1 - front_t]);
  // Bottom edge locators, outside the FPC notch
  translate([pcb_x0 + 1.2, pcb_y0 - loc_clear - loc_t, front_t])
    cube([6.5, loc_t, loc_z1 - front_t]);
  translate([38.1, pcb_y0 - loc_clear - loc_t, front_t])
    cube([2.4, loc_t, loc_z1 - front_t]);
}

module snap_pockets() {
  // Through-slots in the left and right walls, mirrored
  for (yc = snap_ys) {
    translate([-1, yc - snap_pocket_w/2, snap_z - snap_pocket_h/2])
      cube([wall + 1.2, snap_pocket_w, snap_pocket_h]);
    translate([W, 0, 0]) mirror([1, 0, 0])
      translate([-1, yc - snap_pocket_w/2, snap_z - snap_pocket_h/2])
        cube([wall + 1.2, snap_pocket_w, snap_pocket_h]);
  }
}

module front_shell() {
  union() {
    difference() {
      linear_extrude(height = shell_depth) body_2d();
      translate([0, 0, front_t])
        linear_extrude(height = shell_depth - front_t + 1) cavity_2d();
      translate([0, 0, -1])
        linear_extrude(height = front_t + 2) window_2d();
      translate([0, 0, -1])
        linear_extrude(height = shell_depth + 2) slot_2d();
      translate([0, 0, -0.1])
        linear_extrude(height = groove_d + 0.1) keypad_2d();
      snap_pockets();
    }
    front_stops();
    side_rails();
    end_locators();
  }
}

module ring_2d() {
  difference() {
    rr_at(plug_x0, plug_y0, plug_w, plug_h, plug_r);
    rr_at(plug_x0 + ring_t, plug_y0 + ring_t,
          plug_w - 2*ring_t, plug_h - ring_t + 40,
          max(0.01, plug_r - ring_t));
  }
}

module plug_ring() {
  difference() {
    translate([0, 0, back_t])
      linear_extrude(height = ring_h) ring_2d();
    for (yc = snap_ys) {
      gap_w = tab_w + 2*tab_gap;
      translate([plug_x0 - 0.2, yc - gap_w/2, back_t])
        cube([ring_t + 0.4, gap_w, ring_h + 1]);
      translate([plug_x1 - ring_t - 0.2, yc - gap_w/2, back_t])
        cube([ring_t + 0.4, gap_w, ring_h + 1]);
    }
  }
}

module left_snap(yc) {
  union() {
    translate([tab_x0, yc - tab_w/2, back_t - 0.1])
      cube([tab_t, tab_w, tab_len + 0.1]);
    nib_profile = [
      [tab_x0, nib_z0],
      [nib_x, nib_z1],
      [nib_x, nib_z2],
      [tab_x0, nib_z3],
      [tab_x0 + 0.05, nib_z3],
      [tab_x0 + 0.05, nib_z0]
    ];
    translate([0, yc + nib_w/2, 0])
      rotate([90, 0, 0])
        linear_extrude(height = nib_w)
          polygon(points = nib_profile);
  }
}

module snap_tabs() {
  for (yc = snap_ys) {
    left_snap(yc);
    translate([W, 0, 0]) mirror([1, 0, 0]) left_snap(yc);
  }
}

module press_pads() {
  z0 = back_t;
  h  = pad_tip_z - back_t;
  translate([pcb_x0 + 1.0, panel_y1 + window_clear, z0])
    cube([pcb_w - 2.0, pcb_y0 + pcb_h - 0.18 - (panel_y1 + window_clear), h]);
  translate([pcb_x0 + 1.2, pcb_y0 + 0.15, z0])
    cube([6.5, panel_y0 - window_clear - (pcb_y0 + 0.15), h]);
  translate([38.1, pcb_y0 + 0.15, z0])
    cube([2.4, panel_y0 - window_clear - (pcb_y0 + 0.15), h]);
}

module cell_pocket() {
  z = back_t - 0.1;
  inner_d = cell_d + 2*cell_fit_clear;
  outer_d = inner_d + 2*cell_pocket_ring_t;
  difference() {
    translate([cell_cx, cell_cy, z])
      cylinder(h = cell_pocket_h + 0.1, d = outer_d, $fn = 64);
    translate([cell_cx, cell_cy, z - 0.1])
      cylinder(h = cell_pocket_h + 0.3, d = inner_d, $fn = 64);
  }
  translate([cell_cx, cell_cy, z])
    cylinder(h = cell_seat_h + 0.1, d = cell_seat_d, $fn = 64);
}

module back_cover() {
  difference() {
    union() {
      linear_extrude(height = back_t) body_2d();
      plug_ring();
      snap_tabs();
      press_pads();
      cell_pocket();
    }
    translate([0, 0, -1])
      linear_extrude(height = back_t + 2) slot_2d();
    translate([W/2, finger_cy, -1])
      cylinder(h = back_t + 2, d = 2*finger_r);
  }
}

module pcb_ghost() {
  color("darkgreen", 0.45)
    translate([0, 0, pcb_z])
      linear_extrude(height = pcb_t)
        difference() {
          rr_at(pcb_x0, pcb_y0, pcb_w, pcb_h, pcb_r);
          translate([notch_x0, pcb_y0 - 0.01])
            square([notch_x1 - notch_x0, notch_d + 0.01]);
        }
}

module panel_ghost() {
  color("gray", 0.55)
    translate([0, 0, front_t])
      linear_extrude(height = panel_t)
        rr_at(panel_x0, panel_y0, panel_w, panel_h, 1.0);
}

module cell_ghost() {
  color("silver", 0.65)
    translate([cell_cx, cell_cy, cell_z])
      cylinder(h = cell_t, d = cell_d);
}

module assembly() {
  front_shell();
  translate([0, 0, D]) mirror([0, 0, 1]) back_cover();
  pcb_ghost();
  panel_ghost();
  cell_ghost();
}

module selected() {
  if (part == "front") front_shell();
  else if (part == "back") back_cover();
  else assembly();
}

selected();
