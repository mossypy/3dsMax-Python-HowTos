# HowTo: Procedural MaterialX Look-Dev & Weathering Pipeline

[MaterialX in USD](https://openusd.org/release/api/usd_shade_page_front.html)
[Source Code](materialx_builder.py)

*Goals:*
- learn how to author MaterialX surface shaders as `UsdShade` prims in the `mtlx` render context
- learn how to build a procedural edge-wear network entirely inside MaterialX so it evaluates in Karma or any USD-compliant renderer
- learn how to assign base materials dynamically from naming conventions or USD primvars
- learn how to wrap the whole thing in a Houdini Digital Asset with artist-facing override parameters

## Concept

This sample is a renderer-agnostic *look-dev template*. Rather than painting
texture maps, it procedurally derives a clean base appearance (plastic, brushed
metal or chrome) and then layers smart wear and tear on top of it driven by the
geometry itself. Because every shader is a pure MaterialX node graph stored in
USD, the same material looks identical in Karma, in usdview, or in a standalone
MaterialX viewer. Nothing is tied to one renderer.

The pipeline has three pieces:

- [materialx_builder.py](materialx_builder.py) authors the material library:
  `standard_surface` base materials plus the procedural weathering network.
- [material_assigner_lop.py](material_assigner_lop.py) binds those materials to
  geometry based on prim naming or a `primvars:lookdev:material` primvar.
- [build_lookdev_hda.py](build_lookdev_hda.py) assembles the two into a LOP
  subnet and bakes a Digital Asset with override parameters.

## How it works

### MaterialX surface shaders as USD prims

Each material is a `UsdShade.Material` containing a `UsdShade.Shader`. The
shader is given a MaterialX node definition id through `SetShaderId`, which
writes the `info:id` attribute USD uses to resolve the node:

```python
shader = UsdShade.Shader.Define(stage, shader_path)
shader.SetShaderId("ND_standard_surface_surfaceshader")
surface_output = shader.CreateOutput("out", Sdf.ValueTypeNames.Token)
material.CreateSurfaceOutput("mtlx").ConnectToSource(surface_output)
```

The surface output is connected into the material's `mtlx` surface terminal
(`outputs:mtlx:surface`). A MaterialX-aware Hydra delegate such as Karma reads
this terminal to find the shader graph. Inputs follow the real `standard_surface`
interface: `base`, `base_color`, `metalness`, `specular`, `specular_roughness`,
`specular_IOR`, `coat`, and so on.

### Curvature / AO driven edge wear

`build_weathering_network` builds a small MaterialX graph that turns a
geometric signal into a 0..1 wear mask and uses it to blend a worn appearance
over the base:

1. A driver node reads geometry. By default it is `ND_geompropvalue_float`
   reading a `curvature` primvar (high on convex edges); toggling occlusion
   swaps in `ND_ambientocclusion` to read cavities instead.
2. `ND_range_float` remaps the raw signal into a clean 0..1 mask. The
   `edge_wear_amount` override scales the remap's `outhigh`, so dialing it to 0
   disables wear completely.
3. `ND_mix_color3` blends the worn `base_color` over the base color, and
   `ND_mix_float` blends a higher `specular_roughness` over the base roughness,
   both driven by the mask on their `mix` input (`out = lerp(fg, bg, mix)`).
4. The mixed outputs are connected back onto the `standard_surface` inputs,
   replacing the constant base values.

Because all of this is standard MaterialX node graph data, the abrasion is
computed by the renderer at shading time with no baked textures.

### Selecting base materials

[material_assigner_lop.py](material_assigner_lop.py) decides the base material
per prim. An explicit string primvar `primvars:lookdev:material` always wins;
otherwise the prim path is matched against a keyword table (`chrome`,
`brushed`/`metal`, `plastic`), and finally a configurable default is used.
Binding is done with the canonical USD mechanism:

```python
binding_api = UsdShade.MaterialBindingAPI.Apply(prim)
binding_api.Bind(material)
```

## Using it in Houdini

Build and save the Digital Asset from the Python Source Editor:

```python
import build_lookdev_hda

# Builds a /stage subnet, promotes the override parms and writes the .hda.
asset = build_lookdev_hda.build_lookdev_hda()
print(asset.path())
```

To author just the material library onto a stage (for example from your own
Python LOP body):

```python
import materialx_builder

stage = hou.pwd().editableStage()
materialx_builder.build_material_library(
    stage,
    library_path="/ASSET/mtl",
    weather=True,
    edge_wear_amount=0.5,
    worn_roughness=0.85,
    use_occlusion=False)
```

To bind the library to incoming geometry from a Python LOP:

```python
import material_assigner_lop

material_assigner_lop.run(hou.pwd())
```

The baked asset exposes `Default Base Material`, `Edge Wear Amount`,
`Worn Roughness` and `Drive Wear From Ambient Occlusion`, so a look-dev artist
can override the procedural result without opening the network.
