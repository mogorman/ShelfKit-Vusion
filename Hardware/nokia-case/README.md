# UU340 Nokia-style case

Minimal two-part Nokia-3310-style case for the UU340 (Vusion 2.6") tag. The
screen is portrait with the FPC/notch edge at the bottom, a decorative keypad
sits below it, and the snap-on back cover has a circular pocket that locates
and backs the single CR2450. The PCB's existing clips make the electrical
contact. A horizontal lanyard slot passes through the solid top bar.

## Files

| File | Purpose |
|---|---|
| `vusion-nokia-case.scad` | Parametric OpenSCAD model (`part="front"`, `"back"`, `"assembly"`) |
| `export-stl.sh` | Exports both printable parts |
| `stl/vusion-nokia-case-front.stl` | Front shell |
| `stl/vusion-nokia-case-back.stl` | Snap-on back cover |

## Dimensions

| Item | Value |
|---|---|
| Outer size | 47 × 130 × 11.66 mm |
| Screen window | 36.6 × 72.12 mm, 0.15 mm clearance around panel |
| Lanyard slot | 16 × 5 mm horizontal, centre (23.5, 124); 3.5 mm wall above and below |
| CR2450 spots | 25.2 and 50.9 mm from the PCB FPC/bottom edge, centred across the 36.6 mm width (25.7 mm apart) |
| CR2450 pocket | Ø24.9 mm inner pocket at (23.5, 66.03) for the default lower spot; 1.4 mm ring wall, 4.2 mm high |
| CR2450 support | 0.25 mm rear seat pad, leaving 0.05 mm to the cell |
| Front cavity | 2.2 mm walls, 10.06 mm deep, stops below the lanyard slot |
| Back cover | 1.6 mm plate with locating ring, press pads and four snap tabs |
| Snap pockets | Through-slots in both side walls at y = 40 and 95 mm |

The keypad outlines and navigation pill are 0.5 mm deep cosmetic grooves only;
there are no key openings.

## Print

- **Front shell:** print front face down (outer face on the bed).
- **Back cover:** print outside face down; the ring, tabs and press pads grow upward.
- PLA or PETG, 0.2 mm layers, 3 perimeters, 20–30% infill.
- No supports intended. The snap-nib overhang is 0.6 mm and the keypad grooves
  bridge 0.55 mm.
- Do not mirror either part.

## Assembly

1. Lower the panel/PCB into the front shell from the back, panel toward the
   front window, FPC/notch at the bottom, cell side rearward.
2. The side rails and top/bottom locator ribs set the board position; the top
   and bottom stops hold the PCB against the panel plane.
3. Put the CR2450 into the PCB clips, or into the circular pocket in the back
   cover. The pocket ring centres it and its rear seat pad backs it; the PCB
   clips make contact. The case adds no battery contacts.
4. Press the back cover on until the four snap nibs click into the side slots.
   Its press pads clamp the PCB against the front stops, and the pocket keeps
   the cell centred.
5. To open, lift the cover at the bottom finger notch and peel it off.

`cell_slot = 0` uses the lower PCB spot (25.2 mm from the FPC edge);
`cell_slot = 1` uses the upper spot (50.9 mm from the FPC edge).

## Fit checks

If the first print does not fit, change the top block of the SCAD:

| Symptom | Change |
|---|---|
| PCB tight between side rails or end locators | increase `loc_clear` (0.15 → 0.20) |
| PCB rattles | decrease `loc_clear` (0.15 → 0.10) |
| Panel opening shows too much gap | decrease `window_clear` (0.15 → 0.10) |
| Back cover loose | increase `nib_protrude` (0.60 → 0.65) |
| Back cover too hard to snap | decrease `nib_protrude` (0.60 → 0.55) or `tab_t` (0.8 → 0.7) |
| Cell tight in pocket | increase `cell_fit_clear` (0.20 → 0.25) |
| Cell loose in pocket | decrease `cell_fit_clear` (0.20 → 0.15) |
| Cell too close to back cover | increase `cell_clear` |
| Lanyard slot too tight | increase `slot_h` or `slot_w` |

## Export

```sh
./export-stl.sh
```

or directly:

```sh
openscad -D 'part="front"' -o stl/vusion-nokia-case-front.stl vusion-nokia-case.scad
openscad -D 'part="back"'  -o stl/vusion-nokia-case-back.stl  vusion-nokia-case.scad
```
