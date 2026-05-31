"""Build MaterialX shader networks as USD using the ``pxr.UsdShade`` API.

This module authors renderer-agnostic MaterialX surface shaders directly into a
USD stage. Every shader is expressed as a ``UsdShade.Shader`` carrying a
MaterialX node definition id (for example ``ND_standard_surface_surfaceshader``)
and is connected to a ``UsdShade.Material`` through the ``mtlx`` render context.
Because the networks are pure MaterialX node graphs they evaluate identically in
Karma, in any other USD-compliant Hydra delegate, or in a standalone MaterialX
viewer.

The networks built here follow the standard Autodesk ``standard_surface`` model.
The interesting part is :func:`build_weathering_network`, which reads a
geometry-derived signal (curvature or ambient occlusion) and uses it to blend a
"worn" appearance over a clean base appearance, giving procedural edge abrasion
that needs no painted texture.

The module is import-safe outside of Houdini: it only depends on the ``pxr``
USD Python bindings, which ship with Houdini, usdview and the standalone USD
toolset.
"""

from pxr import Usd, UsdShade, Sdf, Gf  # pylint: disable=import-error

# The render context token used by MaterialX shaders inside USD. Material
# outputs authored under this context (``outputs:mtlx:surface``) are what a
# MaterialX-aware Hydra delegate such as Karma resolves.
MTLX_CONTEXT = "mtlx"

# A small library of physically plausible presets. Each value maps onto an
# input of the MaterialX ``standard_surface`` node. ``base_color`` is an RGB
# triple, the remaining entries are scalars in their natural ranges.
MATERIAL_PRESETS = {
    "plastic": {
        "base": 1.0,
        "base_color": (0.18, 0.20, 0.62),
        "metalness": 0.0,
        "specular": 1.0,
        "specular_roughness": 0.35,
        "specular_IOR": 1.5,
        "coat": 0.0,
    },
    "brushed_metal": {
        "base": 1.0,
        "base_color": (0.56, 0.57, 0.58),
        "metalness": 1.0,
        "specular": 1.0,
        # Anisotropic-looking brushed surface: moderately rough.
        "specular_roughness": 0.32,
        "specular_IOR": 1.5,
        "coat": 0.0,
    },
    "chrome": {
        "base": 1.0,
        "base_color": (0.95, 0.96, 0.97),
        "metalness": 1.0,
        "specular": 1.0,
        # Near mirror finish.
        "specular_roughness": 0.04,
        "specular_IOR": 1.5,
        "coat": 0.0,
    },
}


def _set_float(shader, name, value):
    """Create (or fetch) a float input on ``shader`` and assign ``value``.

    :param shader: the :class:`UsdShade.Shader` to author the input on.
    :param name: the MaterialX input name (for example ``specular_roughness``).
    :param value: the float value to author.
    :returns: the created :class:`UsdShade.Input`.
    """
    shade_input = shader.CreateInput(name, Sdf.ValueTypeNames.Float)
    shade_input.Set(float(value))
    return shade_input


def _set_color3(shader, name, value):
    """Create (or fetch) a color3 input on ``shader`` and assign ``value``.

    :param shader: the :class:`UsdShade.Shader` to author the input on.
    :param name: the MaterialX input name (for example ``base_color``).
    :param value: an iterable of three floats interpreted as linear RGB.
    :returns: the created :class:`UsdShade.Input`.
    """
    shade_input = shader.CreateInput(name, Sdf.ValueTypeNames.Color3f)
    shade_input.Set(Gf.Vec3f(*[float(component) for component in value]))
    return shade_input


def create_material(stage, parent_path, name):
    """Create an empty :class:`UsdShade.Material` prim.

    :param stage: the :class:`Usd.Stage` to author into.
    :param parent_path: the path of the scope that will hold the material.
    :param name: the material prim name.
    :returns: the created :class:`UsdShade.Material`.
    """
    material_path = Sdf.Path(parent_path).AppendChild(name)
    return UsdShade.Material.Define(stage, material_path)


def create_standard_surface(stage, material, shader_name="standard_surface"):
    """Create a MaterialX ``standard_surface`` shader under a material.

    The shader carries the ``ND_standard_surface_surfaceshader`` node id and its
    ``out`` output is wired to the material's ``mtlx:surface`` terminal so a
    MaterialX-aware renderer can find it.

    :param stage: the :class:`Usd.Stage` to author into.
    :param material: the parent :class:`UsdShade.Material`.
    :param shader_name: the child prim name for the shader.
    :returns: the created :class:`UsdShade.Shader`.
    """
    shader_path = material.GetPath().AppendChild(shader_name)
    shader = UsdShade.Shader.Define(stage, shader_path)
    # MaterialX node definitions are referenced through their info:id. This is
    # the same identifier MaterialX uses internally for the standard_surface
    # surface shader node.
    shader.SetShaderId("ND_standard_surface_surfaceshader")

    # Connect the surface output into the material's mtlx surface terminal.
    surface_output = shader.CreateOutput("out", Sdf.ValueTypeNames.Token)
    material_surface = material.CreateSurfaceOutput(MTLX_CONTEXT)
    material_surface.ConnectToSource(surface_output)
    return shader


def build_base_material(stage, parent_path, name, preset):
    """Build a fully parameterised base material from a named preset.

    :param stage: the :class:`Usd.Stage` to author into.
    :param parent_path: the scope that will hold the material.
    :param name: the material prim name.
    :param preset: one of the keys in :data:`MATERIAL_PRESETS`
        (``plastic``, ``brushed_metal`` or ``chrome``).
    :returns: a tuple ``(material, shader)``.
    :raises KeyError: if ``preset`` is not a known preset.
    """
    if preset not in MATERIAL_PRESETS:
        known = ", ".join(sorted(MATERIAL_PRESETS))
        raise KeyError("Unknown preset %r, expected one of: %s" % (preset, known))

    values = MATERIAL_PRESETS[preset]
    material = create_material(stage, parent_path, name)
    shader = create_standard_surface(stage, material)

    # Author every scalar and color input described by the preset.
    for input_name, value in values.items():
        if input_name == "base_color":
            _set_color3(shader, input_name, value)
        else:
            _set_float(shader, input_name, value)

    return material, shader


def _create_node(stage, parent_path, name, node_id):
    """Create a MaterialX utility shader node.

    :param stage: the :class:`Usd.Stage` to author into.
    :param parent_path: the scope (typically the material) holding the node.
    :param name: the node prim name.
    :param node_id: the MaterialX node definition id (for example
        ``ND_range_float``).
    :returns: the created :class:`UsdShade.Shader`.
    """
    node_path = Sdf.Path(parent_path).AppendChild(name)
    node = UsdShade.Shader.Define(stage, node_path)
    node.SetShaderId(node_id)
    return node


def build_curvature_reader(stage, material, primvar_name="curvature"):
    """Build a node that reads a per-vertex ``float`` primvar.

    This uses the MaterialX ``ND_geompropvalue_float`` node, which surfaces an
    arbitrary geometric property (a USD primvar) into the shading graph. A
    ``curvature`` primvar baked at the geometry stage (high on convex edges) is
    the natural driver for edge abrasion.

    :param stage: the :class:`Usd.Stage` to author into.
    :param material: the parent :class:`UsdShade.Material`.
    :param primvar_name: the geometry property / primvar to read.
    :returns: the created :class:`UsdShade.Shader` with a float ``out`` output.
    """
    reader = _create_node(stage, material.GetPath(), "curvature_read",
                          "ND_geompropvalue_float")
    geomprop = reader.CreateInput("geomprop", Sdf.ValueTypeNames.String)
    geomprop.Set(primvar_name)
    reader.CreateOutput("out", Sdf.ValueTypeNames.Float)
    return reader


def build_occlusion_reader(stage, material, samples=16, max_distance=1.0):
    """Build a MaterialX ambient occlusion reader.

    Uses ``ND_ambientocclusion_float`` to compute a cavity signal at shading
    time. Low values sit in crevices, high values on exposed surfaces, which is
    the inverse driver to curvature and is handy for dirt accumulation.

    :param stage: the :class:`Usd.Stage` to author into.
    :param material: the parent :class:`UsdShade.Material`.
    :param samples: number of occlusion rays to trace.
    :param max_distance: occlusion search distance in scene units.
    :returns: the created :class:`UsdShade.Shader` with a float ``out`` output.
    """
    occ = _create_node(stage, material.GetPath(), "occlusion_read",
                       "ND_ambientocclusion_float")
    _set_float(occ, "coneangle", 90.0)
    occ.CreateInput("samples", Sdf.ValueTypeNames.Int).Set(int(samples))
    _set_float(occ, "maxdistance", max_distance)
    occ.CreateOutput("out", Sdf.ValueTypeNames.Float)
    return occ


def build_weathering_network(stage, material, base_shader, worn_color=(0.05, 0.04, 0.03),
                             worn_roughness=0.85, edge_wear_amount=0.5,
                             use_occlusion=False, curvature_primvar="curvature"):
    """Wire a procedural edge-wear network on top of a base material.

    The network reads a geometry signal (curvature, or ambient occlusion when
    ``use_occlusion`` is true), remaps it into a 0..1 wear mask with
    ``ND_range_float``, and uses that mask to blend the worn appearance over the
    base appearance with ``ND_mix_color3`` (for ``base_color``) and
    ``ND_mix_float`` (for ``specular_roughness``). The mixed outputs are then
    connected into the ``standard_surface`` shader, replacing the constant
    values authored by :func:`build_base_material`.

    The mix nodes follow the MaterialX convention ``out = lerp(fg, bg, mix)``
    where ``mix`` is 1 at fully worn and 0 at pristine. The mask drives ``mix``.

    :param stage: the :class:`Usd.Stage` to author into.
    :param material: the parent :class:`UsdShade.Material`.
    :param base_shader: the ``standard_surface`` :class:`UsdShade.Shader` to drive.
    :param worn_color: linear RGB color of the worn / abraded material.
    :param worn_roughness: roughness of the worn material (usually higher).
    :param edge_wear_amount: scales the upper bound of the remap so 0 disables
        wear entirely and 1 lets the raw signal through.
    :param use_occlusion: when true drive the mask from ambient occlusion,
        otherwise from the curvature primvar.
    :param curvature_primvar: name of the float primvar holding curvature.
    :returns: a dict of the created helper shaders keyed by role.
    """
    material_path = material.GetPath()

    # 1. The geometric driver: either occlusion or curvature.
    if use_occlusion:
        driver = build_occlusion_reader(stage, material)
    else:
        driver = build_curvature_reader(stage, material, curvature_primvar)
    driver_output = driver.GetOutput("out")

    # 2. Remap the raw signal into a clean 0..1 wear mask. edge_wear_amount
    #    scales the output high so the artist can dial the effect down to zero.
    #    ND_range_float exposes inlow/inhigh/outlow/outhigh/doclamp.
    remap = _create_node(stage, material_path, "wear_remap", "ND_range_float")
    remap.CreateInput("in", Sdf.ValueTypeNames.Float).ConnectToSource(driver_output)
    _set_float(remap, "inlow", 0.2)
    _set_float(remap, "inhigh", 0.8)
    _set_float(remap, "outlow", 0.0)
    # Clamp edge_wear_amount into a sane 0..1 range without using builtins that
    # the repo lint forbids.
    clamped_amount = edge_wear_amount
    if clamped_amount < 0.0:
        clamped_amount = 0.0
    elif clamped_amount > 1.0:
        clamped_amount = 1.0
    _set_float(remap, "outhigh", clamped_amount)
    remap.CreateInput("doclamp", Sdf.ValueTypeNames.Bool).Set(True)
    remap.CreateOutput("out", Sdf.ValueTypeNames.Float)
    mask_output = remap.GetOutput("out")

    # 3. Blend base_color: fg = worn color, bg = base color, mix = wear mask.
    color_mix = _create_node(stage, material_path, "wear_color_mix", "ND_mix_color3")
    _set_color3(color_mix, "fg", worn_color)
    # Preserve the base color authored on the surface shader as the bg input.
    base_color_input = base_shader.GetInput("base_color")
    base_color_value = base_color_input.Get() if base_color_input else Gf.Vec3f(0.5, 0.5, 0.5)
    color_mix.CreateInput("bg", Sdf.ValueTypeNames.Color3f).Set(base_color_value)
    color_mix.CreateInput("mix", Sdf.ValueTypeNames.Float).ConnectToSource(mask_output)
    color_mix.CreateOutput("out", Sdf.ValueTypeNames.Color3f)

    # 4. Blend specular_roughness: worn surfaces are rougher.
    rough_mix = _create_node(stage, material_path, "wear_rough_mix", "ND_mix_float")
    _set_float(rough_mix, "fg", worn_roughness)
    base_rough_input = base_shader.GetInput("specular_roughness")
    base_rough_value = base_rough_input.Get() if base_rough_input else 0.3
    rough_mix.CreateInput("bg", Sdf.ValueTypeNames.Float).Set(float(base_rough_value))
    rough_mix.CreateInput("mix", Sdf.ValueTypeNames.Float).ConnectToSource(mask_output)
    rough_mix.CreateOutput("out", Sdf.ValueTypeNames.Float)

    # 5. Replace the constant surface inputs with the blended outputs.
    surface_color = base_shader.CreateInput("base_color", Sdf.ValueTypeNames.Color3f)
    surface_color.ConnectToSource(color_mix.GetOutput("out"))
    surface_rough = base_shader.CreateInput("specular_roughness", Sdf.ValueTypeNames.Float)
    surface_rough.ConnectToSource(rough_mix.GetOutput("out"))

    return {
        "driver": driver,
        "remap": remap,
        "color_mix": color_mix,
        "rough_mix": rough_mix,
    }


def build_material_library(stage, library_path="/ASSET/mtl", presets=None,
                           weather=True, edge_wear_amount=0.5, worn_roughness=0.85,
                           use_occlusion=False):
    """Author a complete look-dev material library scope.

    Creates one weathered material per requested preset under ``library_path``.
    This is the entry point a Materials LOP would call to populate its stage.

    :param stage: the :class:`Usd.Stage` to author into.
    :param library_path: the scope that will contain the materials.
    :param presets: an iterable of preset names; defaults to every known preset.
    :param weather: when true, add the procedural weathering network.
    :param edge_wear_amount: forwarded to :func:`build_weathering_network`.
    :param worn_roughness: forwarded to :func:`build_weathering_network`.
    :param use_occlusion: forwarded to :func:`build_weathering_network`.
    :returns: a dict mapping preset name to its :class:`UsdShade.Material`.
    """
    if presets is None:
        presets = sorted(MATERIAL_PRESETS)

    # Ensure the library scope exists. A plain Scope is the idiomatic container
    # for a collection of UsdShade materials.
    stage.DefinePrim(Sdf.Path(library_path), "Scope")

    materials = {}
    for preset in presets:
        material, shader = build_base_material(stage, library_path, preset, preset)
        if weather:
            build_weathering_network(
                stage, material, shader,
                worn_roughness=worn_roughness,
                edge_wear_amount=edge_wear_amount,
                use_occlusion=use_occlusion)
        materials[preset] = material
    return materials


def main():
    """Author a demo library onto an in-memory stage and print it.

    Running this module standalone is a quick way to eyeball the generated USD
    without launching Houdini.
    """
    stage = Usd.Stage.CreateInMemory()
    build_material_library(stage)
    print(stage.GetRootLayer().ExportToString())


if __name__ == "__main__":
    main()
