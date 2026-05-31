# HowTo: USD Product Configurator (Solaris & PDG)

[Python LOP source](configurator_lop.py)
[HDA builder source](build_configurator_hda.py)
[PDG matrix source](pdg_variant_matrix.py)

*Goals:*
- learn how to author USD variant sets from Python inside a Solaris (LOPs) Python LOP
- learn how to scan a folder of components on disk and turn it into a variant-driven product prim
- learn how to build a Houdini Digital Asset (HDA) programmatically with the `hou` API
- learn how to use PDG (TOPs) to explode every variant combination into its own USD file or rendered frame

## Concept

A real-world product like a high-end shoe is not one model: it is a *matrix* of
choices. The sole can be rubber or leather, the strap classic or sport, the
upper mesh or knit, and the whole thing can come in a dozen colourways. Instead
of building and exporting every permutation by hand, we describe the product
once as a set of USD *variant sets* and let composition do the work.

This HowTo builds a small Solaris asset that scans a folder of geometry
components and texture sets, authors one USD variant set per component category
(plus a `materials` variant set), and exposes the selection as a clean
parameter interface. A PDG network then iterates the Cartesian product of every
variant and writes one USD file (or render) per combination, fully
automatically.

## How it works

### The USD variant-set architecture

The configurator authors everything onto a single *product* prim (by default
`/Product`), tagged with `Kind = component` so downstream tools treat it as one
asset. On that prim we author several variant sets:

- `soles`, `straps`, `uppers`, `buttons` - one geometry variant set per
  component category. Each variant defines a child scope and adds the discovered
  file (`.usd`, `.usdc`, `.usda` or `.abc`) as a USD *payload*. Because payloads
  compose lazily, only the geometry of the currently selected variant is loaded,
  so the asset stays light no matter how many options exist.
- `materials` - a single variant set whose variants each build a small
  `UsdPreviewSurface` shading network (a `UsdUVTexture` reader feeding the
  diffuse colour) and bind it to the product prim with the
  `UsdShade.MaterialBindingAPI`. `UsdPreviewSurface` is renderer-agnostic, so the
  same variant works in Karma, Storm and most third-party USD renderers.

Authoring is done with the standard variant API: a variant set is created with
`prim.GetVariantSets().AddVariantSet(name)`, variants are added with
`vset.AddVariant(name)`, and opinions are authored inside
`with vset.GetVariantEditContext():`. Switching the product is then just a
matter of calling `vset.SetVariantSelection(name)` - no re-import, no recook of
the source geometry.

### How the Python LOP scans the folder

[configurator_lop.py](configurator_lop.py) runs inside a *Python LOP*, where
Houdini injects `hou`, `node` and the editable stage via `node.editableStage()`.
Its responsibilities are split into small functions:

- `scan_components(base_dir)` walks the base folder, looking for the known
  category sub-folders (`soles/`, `straps/`, `uppers/`, `buttons/`) and a
  `textures/` folder of texture sets. It returns a dictionary of discovered
  geometry payloads and texture sets. Filenames are sanitised into legal USD
  variant identifiers, and results are sorted so authoring is deterministic
  across cooks.
- `author_variant_sets(stage, prim_path, components)` creates the product prim
  and authors a geometry variant set per category plus the `materials` variant
  set.
- `set_active_variants(stage, prim_path, selections)` applies a
  `{variant_set: variant_name}` dictionary, skipping anything that does not
  exist so a partial selection still composes a valid stage.

### Building the HDA

[build_configurator_hda.py](build_configurator_hda.py) runs from Houdini's
Python shell and builds the asset programmatically. It creates a LOP subnetwork,
drops a Python LOP that embeds the script above, builds a
`hou.ParmTemplateGroup` with a base-folder file parameter, a product-prim-path
field, a load toggle, one `hou.MenuParmTemplate` per variant set (populated
lazily from the authored variant names), and a *Configure Asset* button. Finally
it calls `subnet.createDigitalAsset(...)` and attaches a `PythonModule` holding
the button callback.

### How the PDG network expands the combination matrix

[pdg_variant_matrix.py](pdg_variant_matrix.py) builds a TOP network in `/tasks`
with two nodes:

1. A *Python Processor* whose *Generate Items* callback uses the `pdg` module to
   build the Cartesian product of the variant options and emit one work item per
   combination. Each work item carries the selections as string attributes via
   `item = item_holder.addWorkItem()` followed by
   `item.setStringAttrib("var_soles", ...)` and friends.
2. A *ROP Fetch* pointing at a USD ROP. Its per-item pre-render script reads the
   `var_<set>` attributes off `pdg.workItem()`, pushes them onto the
   configurator HDA's menu parameters, rewrites the output path to
   `product__<combo>.usd`, and lets the ROP cook. The result is one USD file (or
   rendered frame) per combination, produced in parallel by PDG.

The pure-Python helper `variant_combinations(options_by_set)` mirrors the
in-PDG logic so the matrix can be unit tested outside Houdini.

## Using it in Houdini

Build the asset from the Python shell (Windows > Python Shell):

```python
import sys
sys.path.append("/path/to/houdini/usd_product_configurator")

import build_configurator_hda
build_configurator_hda.main()
```

Drop the resulting *product_configurator* asset into a `/stage` (Solaris)
context, point its *Base Folder* at a folder laid out like this:

```text
my_shoe/
    soles/      rubber.usd  leather.usd
    straps/     classic.usd sport.usd
    uppers/     mesh.usd
    textures/
        red/    albedo.exr
        blue/   albedo.exr
        tan/    albedo.exr
```

Pick a variant in each menu and the product recomposes instantly.

To author the variant sets directly (for example from your own Python LOP body)
you can call into the module functions:

```python
import configurator_lop

components = configurator_lop.scan_components("/path/to/my_shoe")
configurator_lop.author_variant_sets(stage, "/Product", components)
configurator_lop.set_active_variants(
    stage, "/Product", {"soles": "leather", "materials": "tan"})
```

Finally, build the PDG matrix and cook it to write every combination:

```python
import pdg_variant_matrix

options = {
    "soles": ["rubber", "leather"],
    "straps": ["classic", "sport"],
    "uppers": ["mesh"],
    "materials": ["red", "blue", "tan"],
}
topnet = pdg_variant_matrix.build_variant_matrix_top_network(options)
print(len(pdg_variant_matrix.variant_combinations(options)), "combinations")
```

Cook the network's display node and PDG writes one USD file per combination into
`$HIP/usd_out/`. Swap the ROP Fetch's target for a Karma render ROP to produce a
rendered turntable of every product instead.
