# HowTo: Procedural Studio Lighting Rig (Solaris & Python)

[Python LOP source](lighting_rig_lop.py)
[Mood presets source](lighting_moods.py)
[HDA builder source](build_lighting_hda.py)

*Goals:*
- learn how to measure the world-space bounding box of an asset on a USD stage from Python
- learn how to author `UsdLux` lights (`RectLight`, `DistantLight`) and aim them with `UsdGeom.Xformable` xform ops
- learn how to derive a classic three-point (Key/Fill/Rim) rig procedurally from an asset's scale
- learn how to expose an artist-friendly parameter interface and named "mood" presets on a Houdini Digital Asset

## Concept

A studio lighting setup is usually rebuilt by hand for every asset: the moment a
larger or smaller model is dropped in, the lights are in the wrong place, the
shadows are too hard or too soft, and the exposure drifts. The geometry of a
good three-point rig, however, is almost entirely a function of one thing - the
size of the thing being lit.

This HowTo builds a small Solaris (LOPs) tool that watches whatever asset flows
into it, measures its bounding box, and programmatically authors a Key, Fill and
Rim light spaced and balanced for that asset. Distances scale with the asset
radius, intensities are compensated for the inverse-square falloff so exposure
stays roughly constant as the asset grows or shrinks, and the overall look is
chosen from named presets - "Moody", "High-Key Commercial" and "Dramatic" -
that the artist can cycle through. Two extra knobs (key azimuth and elevation)
let the artist swing the main light around without touching anything else.

## How it works

### Measuring the incoming asset

[lighting_rig_lop.py](lighting_rig_lop.py) runs inside a *Python LOP*, where
Houdini injects `hou`, `node` and the editable stage via `node.editableStage()`.
The first job is to find out how big the asset is. `compute_bounds(stage,
prim_path)` uses a `UsdGeom.BBoxCache` (configured for the `default` and
`render` purposes) and `ComputeWorldBound(prim)` so that instancing and the full
xform hierarchy are taken into account. From the aligned range it derives:

- `center` - the midpoint of the box, where every light aims;
- `size` - the extent on each axis;
- `radius` - half the box diagonal, a stable single number that does not
  collapse to zero for thin or flat assets the way a single-axis half-size
  would.

If the prim is missing or the bound is empty, a unit box at the origin is
returned so the rig still builds on an empty stage.

### Placing the lights on a spherical rig

Each light sits on an imaginary sphere around the asset. `spherical_to_cartesian(
radius, azimuth_deg, elevation_deg)` converts an azimuth/elevation pair into a
Y-up cartesian offset (azimuth `0` is straight in front on +Z, positive azimuth
sweeps toward +X, elevation lifts toward +Y). The distance of each light is a
multiple of the asset radius:

- the **Key** sits at the artist's chosen azimuth and elevation, about four
  radii out;
- the **Fill** sits on the opposite shoulder (azimuth offset of about -110
  degrees), lower and a little further away;
- the **Rim** sits behind the asset (azimuth + ~165 degrees) and slightly above,
  to graze the silhouette.

`aim_rotation(from_pos, target)` then builds the rotation that points each
light at the asset centre. A `UsdLux` light emits down its local `-Z` axis, so
the function builds a look-at matrix with `Gf.Matrix4d().SetLookAt(...)`, takes
its inverse rotation, and decomposes it into clean XYZ Euler angles. Those land
on the light via an `xformOp:rotateXYZ`, alongside an `xformOp:translate` for
the position. Any pre-existing ops are cleared first so repeated cooks never
stack duplicate ops.

### Deriving intensity from scale (inverse-square aware)

When the asset doubles in size the lights move twice as far away, and a small
area source's irradiance falls off with the square of distance. To keep the lit
asset at a constant brightness, `_distance_compensated_intensity(...)` scales
each light's base intensity by `(distance / reference_distance) ** 2`. The Key
gets the reference intensity; the Fill is the Key divided by the mood's
key/fill ratio; the Rim is the Key multiplied by the mood's rim ratio. A
`DistantLight` rim is not distance-attenuated, so it is only oriented, not
scaled by falloff. Area-light width and height also scale with the radius, so a
big asset gets a physically larger, softer source.

### How the mood presets reshape the rig

[lighting_moods.py](lighting_moods.py) is a pure-Python module (no `hou` or USD
dependency) that holds the look recipes in `MOODS`. Each preset is expressed as
*ratios* and *physical-ish* quantities so it stays independent of the asset's
absolute scale:

- `key_fill_ratio` controls contrast - high for "Dramatic", near 1 for the
  shadowless "High-Key Commercial" product look;
- `rim_ratio` sets how much the back light separates the asset from the
  background;
- `key_kelvin` / `fill_kelvin` / `rim_kelvin` are colour temperatures, converted
  to linear RGB by `kelvin_to_rgb(kelvin)` (a Tanner Helland black-body fit) and
  written to each light's `inputs:color`;
- `key_spread` / `fill_spread` soften the area-light edges;
- `key_elevation` suggests where the main light wants to sit;
- `exposure` is a stop-style offset (each stop doubles intensity).

`get_mood(name)` resolves a key case-insensitively and tolerantly of spaces and
hyphens, so the human label `"High-Key Commercial"` maps to the
`high_key_commercial` preset, and falls back to a default rather than raising -
which keeps the rig robust while a LOP is cooking. `build_three_point(stage,
center, radius, params)` ties everything together: it resolves the mood colours
and intensities, then defines and places the Key, Fill and Rim lights under a
single `/lighting_rig` scope.

### Building the HDA

[build_lighting_hda.py](build_lighting_hda.py) runs from Houdini's Python shell
and builds the asset programmatically. It creates a LOP subnetwork, wires the
subnet input through a Python LOP (which embeds the rig script) to the subnet
output, and builds a `hou.ParmTemplateGroup` with a target-prim field, a
`key_angle` and `key_elevation` `FloatParmTemplate` slider, an `intensity_mult`
slider, and a `mood` `MenuParmTemplate` whose tokens and labels come straight
from `lighting_moods.MOODS`. The mood menu has a callback that fires
`hou.phm().recook(kwargs)`, and the attached `PythonModule` provides `recook`,
which force-cooks the inner Python LOP so the look updates the instant a new
mood is picked. Finally it calls `subnet.createDigitalAsset(...)`.

## Using it in Houdini

Build the asset from the Python shell (Windows > Python Shell):

```python
import sys
sys.path.append("/path/to/houdini/procedural_lighting_rig")

import build_lighting_hda
build_lighting_hda.main()
```

Drop the resulting *procedural_lighting_rig* asset into a `/stage` (Solaris)
context and wire it after an asset import (a *Reference* or *SceneImport* LOP).
Leave *Target Prim* empty to light the stage default prim, pick a *Lighting
Mood*, and swing the *Key Angle* / *Key Elevation* sliders to taste. Because the
rig is rebuilt from the bounds on every cook, swapping the upstream asset for a
larger or smaller one re-spaces and re-balances the lights automatically.

To author a rig directly (for example from your own Python LOP body) you can
call into the module functions:

```python
import lighting_rig_lop
import lighting_moods

center, size, radius = lighting_rig_lop.compute_bounds(stage, "/asset")
params = {
    "key_angle": 35.0,
    "key_elevation": 45.0,
    "intensity_mult": 1.0,
    "mood": lighting_moods.get_mood("dramatic"),
}
lights = lighting_rig_lop.build_three_point(stage, center, radius, params)
print(lights)  # {'key': '/lighting_rig/key', 'fill': ..., 'rim': ...}
```

The mood presets are plain data, so you can inspect or extend them without
Houdini running at all:

```python
import lighting_moods

print(lighting_moods.mood_names())
print(lighting_moods.get_mood("High-Key Commercial"))
print(lighting_moods.kelvin_to_rgb(3200))  # warm tungsten as linear RGB
```

Add a new entry to `lighting_moods.MOODS` and it shows up in the HDA's *Lighting
Mood* menu the next time the asset is rebuilt - no other code changes required.
