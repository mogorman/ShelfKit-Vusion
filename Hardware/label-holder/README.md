# Vusion 2.6" label back tray

Parametric OpenSCAD back tray for the UU340 tag PCB. It holds one CR2450 in
the left cell position, leaves the right position blank, and snaps the PCB in
on the two short ends only. The e-paper panel is not enclosed.

## Files

| File | Purpose |
|---|---|
| `vusion-label-holder.scad` | Parametric model (`part="tray"`, `"assembly"`, `"template"`) |
| `export-stl.sh` | Exports the print STL and the 1:1 SVG template |
| `stl/vusion-label-holder.stl` | Generated print part |
| `stl/vusion-label-holder-template.svg` | Generated 1:1 paper template |

## Measured dimensions

| Item | Value |
|---|---|
| PCB | 76.1 × 36.6 × 0.88 mm |
| Left CR2450 centre | 25.2 mm from PCB left edge, 18.3 mm from bottom |
| Cell | CR2450, 24.5 mm × 5.0 mm |
| Cell lift off PCB | 1.1 mm |
| Left cell hole | 25.5 mm through the back plate |
| Right cell | Blank; no hole |
| FPC/connector opening | 18 mm slot in the left end wall, vertically centred |
| Snap sides | Left/right 36.6 mm ends only |
| Outer size | 78.9 × 37.0 × 10.5 mm |

The cell centre comes from the 12.6 mm clip distance plus the 12.25 mm cell
radius. That also puts it about 15 mm from the 1.8 mm locator holes.

## Print

- Print with the back plate on the bed and the open side up.
- PETG or PLA, 0.2 mm layers, 3 perimeters, 20–30% infill.
- No supports: the snap lips and underside clearances are chamfered.
- The left FPC notch and the cell hole are open to the bed.

## Assembly

1. Fit the CR2450 into the left battery clips; the PCB clips retain it.
2. Lower the PCB into the tray with the FPC through the left slot and the cell
   through the 25.5 mm hole.
3. Press the two ends down; the four snap tabs catch the PCB front.
4. The right cell position stays empty. The tray plate covers it.

To remove the PCB, press the left/right snap tabs outward and lift the board.
The tray does not retain the cell; the PCB clips do. The hole is the clearance
and access path.

## Fit checks

The template is the cheap pre-print check. Print
`stl/vusion-label-holder-template.svg` at 1:1, then lay the PCB and a CR2450 on
it. Check:

- the PCB outline and the two 1.8 mm locator holes,
- the 25.5 mm cell hole against the left cell,
- the 18 mm FPC notch on the left edge.

If the fit is wrong, edit the top block of the SCAD:

| Symptom | Change |
|---|---|
| PCB too tight in the pocket | increase `pcb_clear` (0.2 → 0.25) |
| PCB rattles | decrease `pcb_clear` (0.2 → 0.15) |
| Snap too hard | decrease `lip` (0.30 → 0.25) |
| Snap too loose | increase `lip` (0.30 → 0.35) |
| Cell hole misaligned | adjust `cell_x` / `cell_y` |
| Locator pegs bind | set `pegs_on = false`, or correct `peg_xy` |

`peg_xy` is measured from the PCB lower-left corner:

```
[[40.2, 11.7], [40.2, 15.2]]
```

If those absolute positions are not accurate, leave the pegs off; the end
tabs and the bottom rail still hold the board, but the cell alignment then
depends on the end walls.

## Export

```sh
./export-stl.sh
```

or directly:

```sh
openscad -D 'part="tray"'     -o stl/vusion-label-holder.stl vusion-label-holder.scad
openscad -D 'part="template"' -o stl/vusion-label-holder-template.svg vusion-label-holder.scad
```
