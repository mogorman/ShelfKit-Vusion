// UU340 (Vusion 2.6" tag) PCB reference model, measured from the fiducial photos.
//
// Coordinates: pad/component side up, origin at the PCB lower-left in that view,
// x right, y up. The screen/panel sits on the opposite side (negative z here).
//
// Print `part="pcb"` flat to compare 1:1 with a real board: outline, left-edge
// notch, 1.8 mm locator holes and the 15 pogo pad centres (1.2 mm holes).
//
// Hardware check: PCB 76.1 x 36.6 x 0.88, corners r2, locator holes 1.8.
//
// OpenSCAD 2021.01.  openscad -D 'part="pcb"' -o uu340-reference.stl this.scad

/* ============================ EDIT HERE ============================ */

// PCB (measured)
pcb_l   = 76.1;
pcb_w   = 36.6;
pcb_t   = 0.88;
pcb_r   = 2.0;

// Left-edge FPC relief/notch (measured)
notch_x  = 0.90;
notch_y0 = 8.0;
notch_y1 = 32.8;

// Locator holes (pad-side-up view, from PCB lower-left)
locator_holes = [[38.15, 13.60], [38.15, 10.05]];
locator_d     = 1.8;

// Pad grid (all 15 physical pads; measured centres)
left_cols  = [32.50, 34.50];
right_cols = [41.75, 43.75, 45.75];
pad_rows   = [13.60, 11.62, 9.62];
pad_hole_d = 1.2;

// Panel/front module (opposite side; measured offset, centred in Y)
panel_l  = 71.82;
panel_w  = 36.3;
panel_t  = 1.18;
panel_x0 = 1.35;
panel_y0 = (pcb_w - panel_w) / 2;

// Print part: assembly | pcb | panel
part = "pcb";

/* =================================================================== */

$fn = 48;

module rounded_rect(w, h, r) {
  hull()
    for (x = [r, w - r], y = [r, h - r])
      translate([x, y]) circle(r = r);
}

module pcb_outline_2d() {
  difference() {
    rounded_rect(pcb_l, pcb_w, pcb_r);
    translate([-0.01, notch_y0])
      square([notch_x + 0.01, notch_y1 - notch_y0]);
  }
}

module pcb_holes_2d() {
  for (p = locator_holes)
    translate(p) circle(d = locator_d);
  for (x = concat(left_cols, right_cols))
    for (y = pad_rows)
      translate([x, y]) circle(d = pad_hole_d);
}

module pcb_solid() {
  linear_extrude(height = pcb_t)
    difference() {
      pcb_outline_2d();
      pcb_holes_2d();
    }
}

module panel_solid() {
  linear_extrude(height = panel_t)
    translate([panel_x0, panel_y0])
      rounded_rect(panel_l, panel_w, 1.0);
}

module pads_ghost() {
  for (x = concat(left_cols, right_cols))
    for (y = pad_rows)
      translate([x, y, pcb_t])
        cylinder(h = 0.04, d = 1.0);
}

module assembly() {
  color("darkgreen") pcb_solid();
  color("gray") translate([0, 0, -panel_t]) panel_solid();
  color("gold") pads_ghost();
}

module selected() {
  if (part == "assembly") assembly();
  else if (part == "pcb") pcb_solid();
  else if (part == "panel") panel_solid();
}

selected();
