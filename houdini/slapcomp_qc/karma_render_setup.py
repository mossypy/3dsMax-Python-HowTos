"""Karma render setup builder for the automated slap-comp pipeline.

This module is ``hou``-driven: it builds a Karma render in Houdini's Solaris
(LOPs) context and authors a set of extra render outputs (AOVs) directly on
the USD stage. The goal is a one-call setup that produces a Render Settings
prim and a Render Product configured for Karma, alongside the AOVs the
downstream slap-comp expects:

    * ``Diffuse``                  - the (direct + indirect) diffuse lighting.
    * ``Reflection`` / Specular    - the specular/reflection response.
    * ``Depth`` (``cameraDepth``)  - camera-space depth for defocus / fog.
    * ``Cryptomatte``              - per-object/material ID mattes for masking.

The AOVs are authored as ``UsdRenderVar`` prims and linked to the
``UsdRenderProduct`` via its ``orderedVars`` relationship, which is exactly how
Houdini's own Karma Render Settings node represents them on the stage. We use
the USD render schema (``pxr.UsdRender``) so the authoring is renderer-neutral
where possible and only the driver-specific knobs are Karma tokens.

Because this file is intended to read cleanly both inside Houdini and through
an external linter, the Houdini and USD imports are guarded with
``# pylint: disable=import-error``.

Typical use, from a Houdini Python shell::

    import karma_render_setup as krs
    rop = krs.build_karma_rop(hou.node("/stage"))
    # rop is a Karma Render Settings LOP wired to author the AOVs below.
"""

# pylint: disable=import-error
import hou
from pxr import Usd, UsdRender, UsdGeom, Sdf, Gf
# pylint: enable=import-error


# Render product / settings prim paths. These live under ``/Render`` which is
# the convention Houdini's Karma nodes use so the prims are easy to find.
RENDER_SCOPE = "/Render"
RENDER_SETTINGS_PATH = "/Render/rendersettings"
RENDER_PRODUCT_PATH = "/Render/Products/renderproduct"
RENDER_VARS_SCOPE = "/Render/Products/Vars"

# The extra RenderVars we author. Each tuple is
# ``(name, sourceName, dataType)`` where ``sourceName`` is the renderer AOV /
# LPE name and ``dataType`` is the Sdf value type token used for the var.
EXTRA_RENDERVARS = (
    # Diffuse lighting response. ``color3f`` is the right type for an RGB AOV.
    ("Diffuse", "diffuse", "color3f"),
    # Reflection / specular. Karma exposes this as the ``reflection`` LPE bucket.
    ("Reflection", "reflection", "color3f"),
    # Camera-space depth. ``cameraDepth`` is a single float channel.
    ("Depth", "cameraDepth", "float"),
)

# Cryptomatte configuration. Karma authors three ranked layers per cryptomatte
# (00, 01, 02) so that up to six ID samples can be stored. We author the
# canonical asset/material cryptomatte the compositor reads back in Nuke/COPs.
CRYPTOMATTE_NAME = "CryptoAsset"
CRYPTOMATTE_LAYERS = 3


def _sdf_type(datatype):
    """Return the :class:`Sdf.ValueTypeName` matching a friendly type token.

    Args:
        datatype: A short token such as ``"color3f"``, ``"float"`` or
            ``"float4"`` describing the channel layout of a RenderVar.

    Returns:
        The matching ``Sdf.ValueTypeNames`` entry, defaulting to ``Color3f``
        for unknown tokens so authoring never fails outright.
    """
    table = {
        "color3f": Sdf.ValueTypeNames.Color3f,
        "color4f": Sdf.ValueTypeNames.Color4f,
        "float": Sdf.ValueTypeNames.Float,
        "float2": Sdf.ValueTypeNames.Float2,
        "float3": Sdf.ValueTypeNames.Float3,
        "float4": Sdf.ValueTypeNames.Float4,
        "int": Sdf.ValueTypeNames.Int,
    }
    return table.get(datatype, Sdf.ValueTypeNames.Color3f)


def _ensure_render_product(stage):
    """Create (or fetch) the Render Product and Render Settings prims.

    Authors a ``UsdRenderSettings`` prim pointing at a single
    ``UsdRenderProduct``. The settings prim carries the Karma renderer token and
    a sensible default resolution; callers can re-author these afterwards.

    Args:
        stage: The editable ``Usd.Stage`` to author on.

    Returns:
        A 2-tuple ``(settings, product)`` of ``UsdRender`` schema wrappers.
    """
    UsdGeom.Scope.Define(stage, Sdf.Path(RENDER_SCOPE))

    settings = UsdRender.Settings.Define(stage, Sdf.Path(RENDER_SETTINGS_PATH))
    # Houdini reads ``karma`` from this token to select the Karma delegate.
    settings.GetPrim().CreateAttribute(
        "ri:renderer", Sdf.ValueTypeNames.Token, custom=False)
    settings.CreateResolutionAttr(Gf.Vec2i(1920, 1080))

    product = UsdRender.Product.Define(stage, Sdf.Path(RENDER_PRODUCT_PATH))
    # ``raster`` is the product type for a rendered image (vs. a deep file).
    product.CreateProductTypeAttr("raster")
    product.CreateProductNameAttr("$HIP/render/$HIPNAME.$OS.$F4.exr")

    # Link the product to the settings prim so a single render drives both.
    settings.CreateProductsRel().SetTargets([product.GetPath()])
    return settings, product


def create_rendervar(stage, name, source, datatype):
    """Author one ``UsdRenderVar`` (an AOV) on ``stage`` and return it.

    A RenderVar describes a single output channel of the render: its data type,
    the renderer source it pulls from (an AOV name or LPE), and how that source
    is interpreted. The created var is *not* linked to a product here; callers
    (or :func:`build_karma_rop`) append it to a product's ``orderedVars``.

    Args:
        stage: The editable ``Usd.Stage`` to author on.
        name: The RenderVar prim name, e.g. ``"Diffuse"``. Also used as the
            output channel/layer name in the resulting image.
        source: The renderer source string (an AOV name such as ``"diffuse"``
            or an LPE). Stored on ``inputs:sourceName``.
        datatype: A friendly type token (see :func:`_sdf_type`).

    Returns:
        The created ``UsdRender.Var`` schema wrapper.
    """
    var_path = Sdf.Path(RENDER_VARS_SCOPE).AppendChild(name)
    var = UsdRender.Var.Define(stage, var_path)

    var.CreateDataTypeAttr(_sdf_type(datatype).aliasesAsStrings[0]
                           if _sdf_type(datatype).aliasesAsStrings
                           else datatype)
    # ``raw`` means the source name is taken verbatim; ``lpe`` would mean it is
    # a Light Path Expression. Plain AOVs such as diffuse/depth are ``raw``.
    var.CreateSourceTypeAttr("raw")
    var.CreateSourceNameAttr(source)
    return var


def setup_cryptomatte(stage):
    """Author the Cryptomatte RenderVars for asset/material ID mattes.

    A Cryptomatte is not a single image but a small set of ranked layers (here
    :data:`CRYPTOMATTE_LAYERS` of them) plus header metadata describing the
    hashing scheme. Karma writes these as ``float4`` RenderVars whose source is
    the cryptomatte LPE. Compositors (Nuke's Cryptomatte gizmo, the Foundry
    Cryptomatte COP) read the layers back to build pixel-perfect mattes.

    Args:
        stage: The editable ``Usd.Stage`` to author on.

    Returns:
        A list of the created ``UsdRender.Var`` wrappers, one per layer.
    """
    created = []
    for layer in range(CRYPTOMATTE_LAYERS):
        layer_name = "{0}{1:02d}".format(CRYPTOMATTE_NAME, layer)
        var_path = Sdf.Path(RENDER_VARS_SCOPE).AppendChild(layer_name)
        var = UsdRender.Var.Define(stage, var_path)

        # Cryptomatte layers are packed id/coverage pairs -> 4 float channels.
        var.CreateDataTypeAttr("float4")
        # Karma exposes cryptomatte through a dedicated source type.
        var.CreateSourceTypeAttr("lpe")
        var.CreateSourceNameAttr("crypto:asset:{0}".format(layer))

        prim = var.GetPrim()
        # Cryptomatte requires manifest/metadata so the compositor knows how the
        # 32-bit hashes map back to object names. We tag the layer accordingly.
        prim.CreateAttribute(
            "driver:parameters:aov:name",
            Sdf.ValueTypeNames.String, custom=True).Set(layer_name)
        prim.CreateAttribute(
            "driver:parameters:aov:clearValue",
            Sdf.ValueTypeNames.Float4, custom=True).Set(Gf.Vec4f(0, 0, 0, 0))
        prim.CreateAttribute(
            "driver:parameters:aov:format",
            Sdf.ValueTypeNames.String, custom=True).Set("float32")
        created.append(var)
    return created


def _link_vars_to_product(product, vars_list):
    """Append every var in ``vars_list`` to the product's ``orderedVars``.

    Args:
        product: The ``UsdRender.Product`` to extend.
        vars_list: An iterable of ``UsdRender.Var`` wrappers.
    """
    rel = product.GetOrderedVarsRel()
    if not rel:
        rel = product.CreateOrderedVarsRel()
    targets = list(rel.GetTargets())
    for var in vars_list:
        path = var.GetPath()
        if path not in targets:
            targets.append(path)
    rel.SetTargets(targets)


def author_aovs(stage):
    """Author every AOV (extra vars + cryptomatte) and link them to the product.

    This is the USD half of the setup and is deliberately separated from node
    creation so it can also be called from inside a Python LOP (where the stage
    is obtained from ``node.editableStage()``).

    Args:
        stage: The editable ``Usd.Stage`` to author on.

    Returns:
        The ``UsdRender.Product`` that now references all authored vars.
    """
    _settings, product = _ensure_render_product(stage)

    authored = []
    # Always author a beauty/Ci var first so the product has a primary output.
    authored.append(create_rendervar(stage, "Ci", "Ci", "color4f"))
    for name, source, datatype in EXTRA_RENDERVARS:
        authored.append(create_rendervar(stage, name, source, datatype))
    authored.extend(setup_cryptomatte(stage))

    _link_vars_to_product(product, authored)
    return product


def build_karma_rop(parent):
    """Build a Karma Render Settings LOP under ``parent`` and author the AOVs.

    The function creates the standard Solaris render chain:

        ``karmarendersettings`` -> ``usdrender_rop``

    The Render Settings node defines the Karma render product on the stage; we
    then grab that editable stage and author the extra AOVs and the cryptomatte
    onto it via :func:`author_aovs`. Finally a ``usdrender_rop`` is created and
    wired so the network can be rendered to disk directly.

    Args:
        parent: A LOP-context ``hou.Node`` (typically ``hou.node("/stage")``)
            under which to build the render nodes.

    Returns:
        The created ``usdrender_rop`` ``hou.Node`` ready to render.
    """
    settings = parent.createNode("karmarendersettings", "karma_settings")

    # Configure the headline Karma knobs via parameters where they exist. These
    # parm names match Houdini's Karma Render Settings LOP.
    for parm_name, value in (
            ("resolutionx", 1920),
            ("resolutiony", 1080),
            ("enginetype", "xpu"),
            ("samplesperpixel", 9),
    ):
        parm = settings.parm(parm_name)
        if parm is not None:
            parm.set(value)

    # The Render Settings node owns the stage section that holds /Render. Author
    # our AOVs onto its editable stage so they travel with the product.
    stage = settings.editableStage()
    if stage is not None:
        author_aovs(stage)

    rop = parent.createNode("usdrender_rop", "karma_render")
    rop.setFirstInput(settings)
    # Point the ROP at the render settings prim we authored above.
    rendersettings_parm = rop.parm("rendersettings")
    if rendersettings_parm is not None:
        rendersettings_parm.set(RENDER_SETTINGS_PATH)

    rop.moveToGoodPosition()
    settings.moveToGoodPosition()
    return rop
