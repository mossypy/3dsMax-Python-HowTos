"""Python LOP body for the USD Product Configurator.

This module is meant to run inside a Houdini "Python LOP" node in Solaris
(LOPs). Inside such a node Houdini exposes three objects automatically:

    * ``hou``  - the Houdini Object Model.
    * ``node`` - the Python LOP node currently cooking.
    * the editable USD stage, obtained with ``node.editableStage()``.

The script scans a base folder on disk for component sub-folders (for
example ``soles/``, ``straps/`` and ``uppers/``) and a ``textures/`` folder
holding material/texture sets. For every component category it authors a USD
``VariantSet`` on a single product prim, where each variant references the
geometry payload discovered on disk. A dedicated ``materials`` variant set
binds a different ``UsdShade`` material per texture set.

The end result is a single ``Product`` prim that can be reconfigured entirely
through USD variant selections, which is exactly what the PDG matrix in
``pdg_variant_matrix.py`` drives to write out every combination.

Because this file is written to be readable both inside Houdini and by a
linter outside of it, the Houdini and USD imports are guarded with
``# pylint: disable=import-error``.
"""

import os
# pylint: disable=import-error
import hou
from pxr import Usd, UsdGeom, UsdShade, Sdf, Kind
# pylint: enable=import-error


# Component categories we understand. Each maps to a sub-folder name on disk
# and to the USD VariantSet name we author for it. Texture/material sets are
# handled separately because they author shading rather than geometry.
GEOMETRY_CATEGORIES = ("soles", "straps", "uppers", "buttons")
TEXTURE_FOLDER = "textures"

# File extensions we accept as referenceable geometry payloads.
GEOMETRY_EXTENSIONS = (".usd", ".usdc", ".usda", ".abc")

# File extensions we treat as texture maps inside a texture set folder.
TEXTURE_EXTENSIONS = (".exr", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".tx")


def _variant_safe_name(raw_name):
    """Return a USD-legal variant name derived from ``raw_name``.

    USD variant names must be valid identifiers (letters, digits and
    underscores, not starting with a digit). We sanitise filenames such as
    ``carbon-fibre 01.usd`` into ``carbon_fibre_01``.
    """
    stem = os.path.splitext(os.path.basename(raw_name))[0]
    cleaned = "".join(char if char.isalnum() else "_" for char in stem)
    cleaned = cleaned.strip("_")
    if not cleaned:
        cleaned = "variant"
    if cleaned[0].isdigit():
        cleaned = "v_" + cleaned
    return cleaned


def _list_payloads(folder):
    """Return a sorted list of geometry payload paths inside ``folder``.

    Only files whose extension is in :data:`GEOMETRY_EXTENSIONS` are returned.
    The list is sorted so that variant authoring is deterministic across cooks.
    """
    if not os.path.isdir(folder):
        return []
    found = []
    for entry in os.listdir(folder):
        full = os.path.join(folder, entry)
        if not os.path.isfile(full):
            continue
        if os.path.splitext(entry)[1].lower() in GEOMETRY_EXTENSIONS:
            found.append(full)
    return sorted(found)


def _list_texture_sets(textures_dir):
    """Return a sorted list of ``(set_name, texture_map)`` for texture sets.

    A texture set is a sub-folder of ``textures_dir`` (for example
    ``textures/leather_brown/``). We pick the first map that looks like a
    base-colour/albedo texture, falling back to the first texture found, so the
    surface shader always has something to bind.
    """
    sets = []
    if not os.path.isdir(textures_dir):
        return sets
    for entry in sorted(os.listdir(textures_dir)):
        set_dir = os.path.join(textures_dir, entry)
        if not os.path.isdir(set_dir):
            continue
        maps = [
            os.path.join(set_dir, name)
            for name in sorted(os.listdir(set_dir))
            if os.path.splitext(name)[1].lower() in TEXTURE_EXTENSIONS
        ]
        if not maps:
            continue
        albedo = next(
            (m for m in maps
             if any(tag in os.path.basename(m).lower()
                    for tag in ("albedo", "basecolor", "base_color", "diffuse"))),
            maps[0],
        )
        sets.append((_variant_safe_name(entry), albedo))
    return sets


def scan_components(base_dir):
    """Scan ``base_dir`` and return the discovered configuration data.

    The returned dictionary has the shape::

        {
            "geometry": {
                "soles": [(variant_name, payload_path), ...],
                "straps": [...],
            },
            "textures": [(set_name, albedo_map_path), ...],
        }

    Categories with no payloads on disk are omitted so we never author an empty
    VariantSet.
    """
    base_dir = hou.text.expandString(base_dir) if hasattr(hou, "text") else base_dir
    components = {"geometry": {}, "textures": []}

    for category in GEOMETRY_CATEGORIES:
        category_dir = os.path.join(base_dir, category)
        payloads = _list_payloads(category_dir)
        if not payloads:
            continue
        components["geometry"][category] = [
            (_variant_safe_name(path), path) for path in payloads
        ]

    components["textures"] = _list_texture_sets(
        os.path.join(base_dir, TEXTURE_FOLDER))
    return components


def _ensure_product_prim(stage, prim_path):
    """Create (or fetch) the product ``Xform`` prim and tag it as a component.

    Setting the prim ``Kind`` to ``component`` follows USD model-hierarchy
    conventions so downstream tools treat the product as a single asset.
    """
    prim = stage.GetPrimAtPath(prim_path)
    if not prim or not prim.IsValid():
        UsdGeom.Xform.Define(stage, prim_path)
        prim = stage.GetPrimAtPath(prim_path)
    Usd.ModelAPI(prim).SetKind(Kind.Tokens.component)
    return prim


def _author_geometry_variant(stage, prim, category, variant_name, payload_path):
    """Author a single geometry variant for ``category`` on ``prim``.

    Within the variant's edit context we define a child scope named after the
    category and add the discovered file as a USD payload. Payloads (rather than
    references) keep the configurator lightweight: only the active variant's
    geometry is composed and loaded.
    """
    vset = prim.GetVariantSets().AddVariantSet(category)
    vset.AddVariant(variant_name)
    vset.SetVariantSelection(variant_name)
    with vset.GetVariantEditContext():
        child_path = prim.GetPath().AppendChild(category.capitalize())
        child = UsdGeom.Xform.Define(stage, child_path).GetPrim()
        # A payload is composed lazily, so non-selected variants cost nothing.
        child.GetPayloads().AddPayload(Sdf.Payload(payload_path))


def _author_material_variant(stage, prim, set_name, albedo_path, mat_scope_path):
    """Author one ``materials`` variant binding a UsdPreviewSurface network.

    Each variant builds a tiny shading network under ``mat_scope_path``: a
    ``UsdUVTexture`` reader feeding the diffuse colour of a
    ``UsdPreviewSurface`` and binds it to the product prim. UsdPreviewSurface is
    renderer-agnostic, so the same variant works in Karma, Storm and most
    third-party USD renderers.
    """
    vset = prim.GetVariantSets().AddVariantSet("materials")
    vset.AddVariant(set_name)
    vset.SetVariantSelection(set_name)
    with vset.GetVariantEditContext():
        material_path = mat_scope_path.AppendChild("mat_{0}".format(set_name))
        material = UsdShade.Material.Define(stage, material_path)

        surface = UsdShade.Shader.Define(
            stage, material_path.AppendChild("surface"))
        surface.CreateIdAttr("UsdPreviewSurface")
        surface.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0.4)
        surface.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(0.0)

        reader = UsdShade.Shader.Define(
            stage, material_path.AppendChild("albedo_tex"))
        reader.CreateIdAttr("UsdUVTexture")
        reader.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(albedo_path)
        reader_rgb = reader.CreateOutput("rgb", Sdf.ValueTypeNames.Float3)

        surface.CreateInput(
            "diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(reader_rgb)
        material.CreateSurfaceOutput().ConnectToSource(
            surface.CreateOutput("surface", Sdf.ValueTypeNames.Token))

        UsdShade.MaterialBindingAPI.Apply(prim).Bind(material)


def author_variant_sets(stage, prim_path, components):
    """Author every discovered VariantSet onto the product prim.

    ``components`` is the dictionary returned by :func:`scan_components`. We
    author one geometry VariantSet per category and a single ``materials``
    VariantSet for the texture sets. The function returns the product prim so
    callers can immediately set active selections.
    """
    prim = _ensure_product_prim(stage, prim_path)

    for category, variants in sorted(components.get("geometry", {}).items()):
        for variant_name, payload_path in variants:
            _author_geometry_variant(
                stage, prim, category, variant_name, payload_path)

    texture_sets = components.get("textures", [])
    if texture_sets:
        mat_scope_path = Sdf.Path(prim_path).AppendChild("Materials")
        UsdGeom.Scope.Define(stage, mat_scope_path)
        for set_name, albedo_path in texture_sets:
            _author_material_variant(
                stage, prim, set_name, albedo_path, mat_scope_path)

    return prim


def set_active_variants(stage, prim_path, selections):
    """Apply a dictionary of ``{variant_set_name: variant_name}`` selections.

    Unknown variant sets or variants are skipped silently so a partial
    selection (for example only choosing a sole) still composes a valid stage.
    Returns the dictionary of selections that were actually applied.
    """
    prim = stage.GetPrimAtPath(prim_path)
    applied = {}
    if not prim or not prim.IsValid():
        return applied

    variant_sets = prim.GetVariantSets()
    for vset_name, variant_name in selections.items():
        if not variant_name:
            continue
        if vset_name not in variant_sets.GetNames():
            continue
        vset = variant_sets.GetVariantSet(vset_name)
        if variant_name not in vset.GetVariantNames():
            continue
        vset.SetVariantSelection(variant_name)
        applied[vset_name] = variant_name
    return applied


def _read_parm(node, parm_name, default=""):
    """Return the evaluated value of ``parm_name`` on ``node`` if it exists.

    The Python LOP that hosts this script may expose spare parameters created
    by ``build_configurator_hda.py``. We read them defensively so the module
    also works when those parameters are absent (for example during testing).
    """
    parm = node.parm(parm_name)
    if parm is None:
        return default
    return parm.eval()


def main():
    """Entry point executed when the Python LOP cooks.

    Reads the configured base folder and per-category variant selections from
    the host node's spare parameters, scans the folder, authors the variant
    sets onto the product prim, and applies the chosen selections.
    """
    # These names are injected by Houdini inside a Python LOP. Outside Houdini
    # they will not exist, which is why the module guards its imports above.
    stage = node.editableStage()  # noqa: F821  pylint: disable=undefined-variable
    host = node  # noqa: F821  pylint: disable=undefined-variable

    base_dir = _read_parm(host, "base_folder", "")
    prim_path = _read_parm(host, "product_path", "/Product") or "/Product"

    components = scan_components(base_dir)
    author_variant_sets(stage, prim_path, components)

    # Collect the active selections from the menu parameters. Each geometry
    # category and the materials set has a matching menu parm named after it.
    selections = {}
    for category in GEOMETRY_CATEGORIES:
        selections[category] = _read_parm(host, "var_" + category, "")
    selections["materials"] = _read_parm(host, "var_materials", "")
    set_active_variants(stage, prim_path, selections)


# Inside a Python LOP, Houdini executes the module top-to-bottom, so we call
# main() when the injected ``node`` global is present. The guard also lets the
# file be imported by the PDG matrix and unit tests without side effects.
if "node" in globals():
    main()
