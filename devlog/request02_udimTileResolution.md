# Request 02 - Per-UDIM tile texel resolution (2026-12-03)

## Request
Add an option in Texel Density to change the texel resolution of individual UDIM tiles. It should raise texel density in a new way, not by scaling the shells or the object.

## Changes
- New `core/udim_texel.py`. Each UDIM tile gets its own texture resolution, stored in the scene on the `uvtkTileResolutions` network node. Density is measured at each shell's own tile resolution, so a tile's density can go up with no UV or geometry change.
  - `set_tile_resolution`, `clear_tile_resolutions`, `measure_tiles`
  - `fit_resolutions`: smallest power of two per tile that reaches a target density
  - `boost`: moves selected shells, unscaled, to a free tile at 2x/4x resolution. If the whole tile is selected, raises that tile's resolution instead.
  - `get_density` / `set_density`: tile-aware get and set
  - `export_manifest`: JSON for Substance/Mari setup
- Texel Density section in the panel: tile table with a resolution drop-down per tile, *Tile-aware density* group, *Boost selected shells* group.
- All failures raise `UVToolError`. Each action is one undo step, and the stored resolutions undo with it.

## Tested (mayapy 2027)
Density matches Maya's `texGetTexelDensity` at the default size. Boost skips occupied tiles, doubles density and leaves the other shells unchanged. Undo restores both the UVs and the stored resolution. The tile table, combo boxes and buttons ran offscreen.

## To check in Maya
- Open UVED > Texel Density > Scan Tiles, change a tile to 4096 and check that its Density doubles.
- Substance Painter does not read the JSON automatically. Set each tile's resolution in the Texture Set settings from the exported list.

## Fix: Maya crashed and used up all memory (2026-12-03)
**Cause:** *Set (scale)* and *Boost Density* called `polyEditUV` once per shell, and so does Maya's own `texSetTexelDensity`. On a dense mesh each call keeps more undo data, and the growth speeds up. On a 250k-face mesh, 200 calls used about 1 GB. An asset with a few thousand shells used up all RAM and crashed Maya.

**Fix:**
- The new UV positions are computed with numpy and written with one `setAttr` per mesh: to the shape's UV points when the mesh has no history, otherwise to the nearest `polyTweakUV`. Each write is read back. If the result is wrong (for example, a later history node overrides it), the write is restored and retried on a fresh tweak node, or a `UVToolError` is raised. It is one undo step.
- Shell measuring no longer builds a per-shell Python object with its geometry; it's one numpy pass per mesh. Scan and Boost read the whole scene, so this matters for them.
- UV shells are found with a numpy connected-components pass instead of `MFnMesh.getUvShellsIds`. On 40,000 shells Maya's call took 24 s and this takes 0.01 s, with identical shells on every test mesh.
- Tile resolution combos ignore the mouse wheel unless clicked into. Before, scrolling the panel over the table kept changing resolutions and rescanning the scene.

**Measured (mayapy 2027):** 250k faces with 2,500 shells: Set 4.4 s / +180 MB, Boost 3.4 s, Scan 0.6 s, undo under 1 s. Panel with 3 meshes x 40,000 shells: Scan 2.9 s, Boost 12 s, Set 6 s, peak memory 834 MB, no crash. Results match Maya's own Set Texel Density to 1e-7 on meshes with no history, with history, skinned, and on a second UV set.

**Note:** the original *Set* button above the tile table still calls Maya's own `texSetTexelDensity`, which has the same per-shell cost.
