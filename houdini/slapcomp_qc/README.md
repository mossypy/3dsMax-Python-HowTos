# HowTo: Automated Slap-Comp & QC Pipeline (Karma & COPs/PDG)

[Karma Render Settings source](karma_render_setup.py)
[COPs slap-comp source](cops_slapcomp.py)
[Nuke template source](nuke_template.py)
[PDG QC source](pdg_qc.py)

*Goals:*
- learn how to set up a Karma render in Solaris (LOPs) and author extra AOVs as `UsdRenderVar` prims on the USD stage
- learn how to author a Cryptomatte on the render product so the compositor gets pixel-perfect mattes
- learn how to build a COPs slap-comp that overlays a corporate background, applies an OCIO grade, and burns in metadata
- learn how to generate the same slap-comp as a portable Nuke `.nk` template with no live Nuke dependency
- learn how to use PDG to flag missing frames and OpenImageIO to flag clipped or blown-out pixels

## Concept

This sample is an end-to-end *dailies* pipeline. It takes raw assets, renders
them through Karma with all the passes a compositor needs, drops the result into
a templated slap-comp for review, and then runs an automated quality-control
gate that refuses to publish a sequence with holes or exposure problems.

The pipeline has four pieces:

- [karma_render_setup.py](karma_render_setup.py) builds the Karma render in
  LOPs and authors the AOVs (Diffuse, Reflection, Depth) plus a Cryptomatte
  directly onto the USD render product.
- [cops_slapcomp.py](cops_slapcomp.py) assembles a COPs2 (`img`) network that
  reads the render, layers it over a background, grades it through OCIO, and
  burns in the asset/fps/lens metadata.
- [nuke_template.py](nuke_template.py) generates the identical slap-comp as a
  Nuke `.nk` script for studios that finish in Nuke instead of COPs.
- [pdg_qc.py](pdg_qc.py) is the QC gate: a PDG Python Processor that flags
  missing frames and a per-frame OpenImageIO test that flags clipping.

## How it works

### Karma render settings and AOVs on the USD product

In Solaris a render is described entirely on the USD stage. A
`UsdRenderSettings` prim points (through its `products` relationship) at a
`UsdRenderProduct`, and the product points (through `orderedVars`) at a list of
`UsdRenderVar` prims. Each RenderVar *is* one AOV: it carries a data type, a
source type, and a source name.

`create_rendervar` authors one such var. The source type is `raw` for a plain
AOV name and the data type matches the channel layout (an RGB pass is
`color3f`, camera depth is a single `float`):

```python
var = UsdRender.Var.Define(stage, var_path)
var.CreateDataTypeAttr("color3f")
var.CreateSourceTypeAttr("raw")
var.CreateSourceNameAttr("diffuse")
```

The pipeline authors Diffuse and Reflection as `color3f`, Depth as a single
`float` using Karma's `cameraDepth` source, and a beauty/`Ci` pass as the
primary output.

`setup_cryptomatte` authors the Cryptomatte. A Cryptomatte is not one image but
a small set of ranked `float4` layers (here three, giving up to six ID samples)
plus header metadata describing the hashing scheme. Each layer is a RenderVar
whose source is the cryptomatte LPE, tagged with the `driver:parameters:aov:*`
attributes Karma needs so the compositor can map the 32-bit hashes back to
object names:

```python
var.CreateDataTypeAttr("float4")
var.CreateSourceTypeAttr("lpe")
var.CreateSourceNameAttr("crypto:asset:0")
```

`build_karma_rop` ties it together: it creates a `karmarendersettings` LOP, sets
the headline Karma knobs (resolution, engine type, samples per pixel), authors
all the AOVs onto that node's editable stage, and wires a `usdrender_rop` so the
network can render straight to disk.

### The COPs slap-comp graph

`build_slapcomp_network` builds this graph inside an `img` (COPs2) network:

```
file (render) ---\
                  over ---> ocio (grade) ---> over (text) ---> rop (out)
file (backplate)-/                               ^
                                             font (metadata)
```

The render is composited *over* the corporate backplate, the result is graded
from scene-linear into a display space through an `ocio` node, and a `font` node
carrying the metadata text is composited over the top before a `rop_comp` writes
the slap-comp to disk. `format_metadata_text` builds the burn-in block from a
loosely-typed dictionary, so the caller can pass whatever asset name, frame
rate, lens, shot and artist values it has; the frame number is appended as the
Houdini `$F4` expression so it updates per frame.

Every parameter set is guarded so a knob that was renamed between Houdini
versions simply leaves the node at its default rather than raising.

### The portable Nuke template

Studios that finish in Nuke get the same composite from `nuke_template.py`.
`generate_nk_script` is pure Python: it emits a valid `.nk` text file
(`Read` -> `Merge2` over background -> `OCIOColorTransform` -> `Text2` ->
`Write`) with no Nuke import at all, so it runs on a farm blade or inside
Houdini. `build_in_nuke` builds the identical graph live, importing the `nuke`
module lazily only when called inside a Nuke session.

### The PDG QC gate

`pdg_qc.py` is the quality gate. `build_missing_frame_work_items` is the body of
a PDG *Python Processor*: given an expected frame range and the rendered-frames
directory, it creates one work item per expected frame and tags each with a
`missing` attribute by checking whether the file exists on disk. Downstream a
filter or wait node can branch on `missing` to halt the publish.

`check_clipping` is the per-frame image test. It reads pixel statistics with
OpenImageIO and flags a frame when too large a fraction of its colour pixels are
crushed to black or blown out to white, or when the brightest pixel never
reaches a sensible level (a black render). It returns a result dictionary:

```python
result = check_clipping("/renders/hero.0001.exr",
                        low_threshold=0.001, high_threshold=0.999)
# {"ok": False, "reason": "blown highlights ...", "high_fraction": 0.31, ...}
```

`report` collates the per-frame results and the missing-frame list into a single
pass/fail verdict with counts and a worst-case clip fraction. The upper bound is
computed with an explicit comparison helper rather than a builtin, so the QC
numbers are easy to follow.

## Using it in Houdini

Set up the Karma render and its AOVs in the `/stage` (LOPs) context:

```python
import karma_render_setup as krs

rop = krs.build_karma_rop(hou.node("/stage"))
rop.parm("execute").pressButton()  # render the sequence to disk
```

Build the COPs slap-comp from the rendered frames:

```python
import cops_slapcomp

img_net = hou.node("/obj").createNode("cop2net", "slapcomp")
metadata = {"asset": "hero_prop", "fps": 24, "lens": 35, "shot": "sh010"}
out = cops_slapcomp.build_slapcomp_network(
    img_net,
    render_path="$HIP/render/hero.$F4.exr",
    background_path="$HIP/art/corporate_bg.exr",
    metadata=metadata)
out.parm("execute").pressButton()
```

Or generate a portable Nuke template that does the same thing:

```python
import nuke_template

nuke_template.generate_nk_script(
    output_path="$HIP/comp/hero_slapcomp.nk",
    render_path="$HIP/render/hero.####.exr",
    background_path="$HIP/art/corporate_bg.exr",
    metadata={"asset": "hero_prop", "fps": 24, "lens": 35})
```

Run the QC gate (typically inside a PDG Python Processor, but it works standalone
too):

```python
import pdg_qc

missing = pdg_qc.find_missing_frames(
    "$HIP/render", "hero.", first_frame=1, last_frame=120)
results = [pdg_qc.check_clipping(p) for p in rendered_frame_paths]
summary = pdg_qc.report(results, missing_frames=missing)
if not summary["passed"]:
    raise RuntimeError("QC failed: {0}".format(summary["failures"]))
```
