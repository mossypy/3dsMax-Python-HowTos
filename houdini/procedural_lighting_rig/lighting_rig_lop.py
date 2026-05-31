"""Python LOP body for the Procedural Studio Lighting Rig.

This module is meant to run inside a Houdini "Python LOP" node in Solaris
(LOPs). Inside such a node Houdini exposes three objects automatically:

    * ``hou``  - the Houdini Object Model.
    * ``node`` - the Python LOP node currently cooking.
    * the editable USD stage, obtained with ``node.editableStage()``.

The script inspects whatever asset has been piped into the LOP network,
measures its world-space bounding box, and then programmatically authors a
classic three-point studio rig (Key, Fill and Rim ``UsdLux`` lights) sized to
the asset. Because the rig is derived from the bounds every cook, dropping in a
larger or smaller asset automatically re-spaces and re-balances the lights.

The "look" of the rig is driven by a named mood preset (see
:mod:`lighting_moods`) and a handful of artist-facing parameters on the host
node:

    * ``target_path``   - prim to light (defaults to the stage default prim).
    * ``key_angle``     - azimuth of the Key light around the asset, degrees.
    * ``key_elevation`` - elevation of the Key light above the horizon, degrees.
    * ``intensity_mult``- a global multiplier on every light's intensity.
    * ``mood``          - one of the keys in :data:`lighting_moods.MOODS`.

Because this file is written to be readable both inside Houdini and by a
linter outside of it, the Houdini and USD imports are guarded with
``# pylint: disable=import-error``.
"""

import math

# pylint: disable=import-error
import hou
from pxr import Usd, UsdGeom, UsdLux, Gf, Sdf
# pylint: enable=import-error

import lighting_moods


# Scope under which all of the generated lights are authored. Keeping the rig
# under one prim makes it trivial for downstream tools (or the artist) to mute,
# move or delete the whole setup at once.
RIG_SCOPE = "/lighting_rig"

# A reference radius and intensity. The rig keeps exposure roughly constant as
# the asset (and therefore the light distance) changes by scaling intensity
# with the square of the distance, normalised against these reference values.
REFERENCE_RADIUS = 1.0
REFERENCE_INTENSITY = 1000.0

# Multipliers, relative to the asset radius, controlling how far each light
# sits from the asset centre. The Key is closest; the Rim sits behind and a
# little further out so it grazes the silhouette.
KEY_DISTANCE_FACTOR = 4.0
FILL_DISTANCE_FACTOR = 5.0
RIM_DISTANCE_FACTOR = 4.5


def compute_bounds(stage, prim_path):
    """Return ``(center, size, radius)`` for the prim at ``prim_path``.

    The world-space bounding box is computed with a :class:`UsdGeom.BBoxCache`
    so instancing and xform hierarchies are taken into account. ``center`` is a
    :class:`Gf.Vec3d`, ``size`` is the :class:`Gf.Vec3d` extent along each axis
    and ``radius`` is a single representative scale (half the bounding-box
    diagonal) used to space the rig.

    A sensible unit-sized box centred on the origin is returned when the prim
    is missing or its bound is empty, so the rig still builds on an empty stage.

    Args:
        stage: The composed :class:`Usd.Stage` to query.
        prim_path: The path of the prim to measure.

    Returns:
        A tuple ``(center, size, radius)``.
    """
    fallback = (Gf.Vec3d(0.0, 0.0, 0.0), Gf.Vec3d(1.0, 1.0, 1.0), 1.0)

    prim = stage.GetPrimAtPath(Sdf.Path(prim_path)) if prim_path else None
    if not prim or not prim.IsValid():
        return fallback

    # Purpose tokens tell the cache which imageable subtrees to include. We use
    # the default + render purposes, which is what a beauty render would see.
    cache = UsdGeom.BBoxCache(
        Usd.TimeCode.Default(),
        [UsdGeom.Tokens.default_, UsdGeom.Tokens.render],
        useExtentsHint=True,
    )
    bound = cache.ComputeWorldBound(prim)
    box = bound.ComputeAlignedRange()
    if box.IsEmpty():
        return fallback

    upper_bound = box.GetMax()
    lower_bound = box.GetMin()
    center = Gf.Vec3d(box.GetMidpoint())
    size = Gf.Vec3d(upper_bound) - Gf.Vec3d(lower_bound)

    # Half the diagonal is a stable radius that does not collapse for thin or
    # flat assets the way a single-axis half-size would.
    radius = 0.5 * float(size.GetLength())
    if radius <= 0.0:
        radius = 1.0
    return center, size, radius


def spherical_to_cartesian(radius, azimuth_deg, elevation_deg):
    """Convert spherical coordinates to a Y-up cartesian offset.

    The convention matches Houdini/USD's default Y-up orientation: an azimuth
    of ``0`` places the point on the +Z axis (in front of an asset facing
    camera), positive azimuth sweeps towards +X, and elevation lifts the point
    towards +Y.

    Args:
        radius: Distance from the origin.
        azimuth_deg: Horizontal angle around the Y axis, in degrees.
        elevation_deg: Vertical angle above the XZ plane, in degrees.

    Returns:
        A :class:`Gf.Vec3d` offset from the origin.
    """
    azimuth = math.radians(azimuth_deg)
    elevation = math.radians(elevation_deg)
    horizontal = radius * math.cos(elevation)
    x = horizontal * math.sin(azimuth)
    y = radius * math.sin(elevation)
    z = horizontal * math.cos(azimuth)
    return Gf.Vec3d(x, y, z)


def aim_rotation(from_pos, target):
    """Return XYZ Euler angles (degrees) that aim a light from ``from_pos``.

    A UsdLux light emits down its local ``-Z`` axis, so we build a rotation
    that maps ``-Z`` onto the direction from the light towards ``target`` while
    keeping the light roughly upright (world ``+Y`` as the up reference). The
    result is returned as a :class:`Gf.Vec3f` of XYZ Euler angles suitable for
    an ``xformOp:rotateXYZ`` op.

    Args:
        from_pos: The light position as a :class:`Gf.Vec3d`.
        target: The point to aim at as a :class:`Gf.Vec3d`.

    Returns:
        A :class:`Gf.Vec3f` of ``(rx, ry, rz)`` Euler angles in degrees.
    """
    forward = Gf.Vec3d(target) - Gf.Vec3d(from_pos)
    if forward.GetLength() <= 1e-9:
        return Gf.Vec3f(0.0, 0.0, 0.0)
    forward = forward.GetNormalized()

    # Choose an up vector that is not parallel to the view direction so the
    # cross products below stay well defined when looking straight up/down.
    world_up = Gf.Vec3d(0.0, 1.0, 0.0)
    if abs(Gf.Dot(forward, world_up)) > 0.999:
        world_up = Gf.Vec3d(0.0, 0.0, 1.0)

    # Build an orthonormal basis where the camera/light looks along -Z.
    right = Gf.Cross(world_up, -forward).GetNormalized()
    up = Gf.Cross(-forward, right)

    # SetLookAt builds a view matrix; its inverse rotation is the light's
    # world rotation. Gf.Rotation extracts clean Euler angles for us.
    look_at = Gf.Matrix4d().SetLookAt(
        Gf.Vec3d(from_pos), Gf.Vec3d(target), up)
    rotation = look_at.GetInverse().ExtractRotation()
    euler = rotation.Decompose(
        Gf.Vec3d(1, 0, 0), Gf.Vec3d(0, 1, 0), Gf.Vec3d(0, 0, 1))
    return Gf.Vec3f(float(euler[0]), float(euler[1]), float(euler[2]))


def _distance_compensated_intensity(base_intensity, radius, distance_factor):
    """Scale ``base_intensity`` so exposure stays roughly constant with size.

    As the asset grows, the lights move further away (the distance is
    ``radius * distance_factor``). Irradiance from a small source falls off
    with the square of distance, so to keep the lit asset at a constant
    brightness we scale intensity by ``(distance / reference_distance) ** 2``.

    Args:
        base_intensity: The mood/role intensity before distance compensation.
        radius: The asset's representative radius.
        distance_factor: How many radii away this particular light sits.

    Returns:
        The distance-compensated intensity as a float.
    """
    distance = radius * distance_factor
    reference_distance = REFERENCE_RADIUS * distance_factor
    if reference_distance <= 0.0:
        return base_intensity
    falloff = (distance / reference_distance) ** 2
    return base_intensity * falloff


def _define_light(stage, name, light_schema):
    """Define (or fetch) a typed UsdLux light under :data:`RIG_SCOPE`.

    Args:
        stage: The editable stage to author on.
        name: The leaf name of the light prim.
        light_schema: A ``UsdLux`` schema class, e.g. ``UsdLux.RectLight``.

    Returns:
        The instantiated light schema object.
    """
    light_path = Sdf.Path(RIG_SCOPE).AppendChild(name)
    return light_schema.Define(stage, light_path)


def _place_light(light, position, target, size_for_op):
    """Author translate + rotate xform ops so ``light`` sits and aims correctly.

    Any pre-existing xform ops are cleared first so repeated cooks do not stack
    duplicate ops (which USD would otherwise reject).

    Args:
        light: A ``UsdLux`` light schema object (it is also ``Xformable``).
        position: World-space position as a :class:`Gf.Vec3d`.
        target: The point the light should aim at, a :class:`Gf.Vec3d`.
        size_for_op: Unused placeholder kept for signature symmetry.
    """
    del size_for_op  # Reserved for future per-light scaling.
    xformable = UsdGeom.Xformable(light.GetPrim())
    xformable.ClearXformOpOrder()

    translate_op = xformable.AddTranslateOp(UsdGeom.XformOp.PrecisionDouble)
    translate_op.Set(Gf.Vec3d(position))

    rotate_op = xformable.AddRotateXYZOp(UsdGeom.XformOp.PrecisionFloat)
    rotate_op.Set(aim_rotation(position, target))


def build_three_point(stage, center, radius, params):
    """Author the Key, Fill and Rim lights around the asset.

    The geometry of the rig is derived entirely from ``center`` and ``radius``;
    the colour and intensity balance come from the resolved mood preset inside
    ``params``. The three lights are:

        * **Key** - a :class:`UsdLux.RectLight` at the artist's chosen azimuth
          and elevation, the dominant, shaping light.
        * **Fill** - a softer, larger :class:`UsdLux.RectLight` on the opposite
          side, raising the shadows to the mood's key/fill ratio.
        * **Rim** - a :class:`UsdLux.DistantLight` behind the asset that grazes
          the silhouette to separate it from the background.

    Args:
        stage: The editable stage to author on.
        center: Asset bounding-box centre, a :class:`Gf.Vec3d`.
        radius: Asset representative radius.
        params: A dictionary with ``key_angle``, ``key_elevation``,
            ``intensity_mult`` and ``mood`` (a resolved preset dict).

    Returns:
        A dict mapping role names to the created light prim paths.
    """
    mood = params["mood"]
    intensity_mult = float(params.get("intensity_mult", 1.0))

    # Resolve colours once from the mood's colour temperatures.
    key_color = lighting_moods.kelvin_to_rgb(mood["key_kelvin"])
    fill_color = lighting_moods.kelvin_to_rgb(mood["fill_kelvin"])
    rim_color = lighting_moods.kelvin_to_rgb(mood["rim_kelvin"])

    # Derive role intensities from the key/fill ratio and rim ratio.
    key_base = REFERENCE_INTENSITY
    fill_base = key_base / float(mood["key_fill_ratio"])
    rim_base = key_base * float(mood["rim_ratio"])

    # A mood exposure offset behaves like camera stops: each stop doubles.
    exposure_gain = 2.0 ** float(mood.get("exposure", 0.0))

    key_azimuth = float(params["key_angle"])
    key_elevation = float(params["key_elevation"])

    # The Fill sits on the opposite side of the asset and lower down; the Rim
    # sits behind the asset (azimuth + 180) and slightly above.
    fill_azimuth = key_azimuth - 110.0
    fill_elevation = key_elevation * 0.4
    rim_azimuth = key_azimuth + 165.0
    rim_elevation = key_elevation + 25.0

    created = {}

    # --- Key light ---------------------------------------------------------
    key = _define_light(stage, "key", UsdLux.RectLight)
    key_offset = spherical_to_cartesian(
        radius * KEY_DISTANCE_FACTOR, key_azimuth, key_elevation)
    key_pos = Gf.Vec3d(center) + key_offset
    _place_light(key, key_pos, center, radius)
    _set_light_attrs(
        key,
        intensity=_distance_compensated_intensity(
            key_base, radius, KEY_DISTANCE_FACTOR) * intensity_mult * exposure_gain,
        color=key_color,
        # Area light size scales with the asset; spread softens the edge.
        width=radius * 1.5,
        height=radius * 1.5,
        spread=mood["key_spread"],
    )
    created["key"] = key.GetPath().pathString

    # --- Fill light --------------------------------------------------------
    fill = _define_light(stage, "fill", UsdLux.RectLight)
    fill_offset = spherical_to_cartesian(
        radius * FILL_DISTANCE_FACTOR, fill_azimuth, fill_elevation)
    fill_pos = Gf.Vec3d(center) + fill_offset
    _place_light(fill, fill_pos, center, radius)
    _set_light_attrs(
        fill,
        intensity=_distance_compensated_intensity(
            fill_base, radius, FILL_DISTANCE_FACTOR) * intensity_mult * exposure_gain,
        color=fill_color,
        width=radius * 3.0,   # a large, soft fill source
        height=radius * 3.0,
        spread=mood["fill_spread"],
    )
    created["fill"] = fill.GetPath().pathString

    # --- Rim light ---------------------------------------------------------
    # A DistantLight reads as a hard, parallel kicker regardless of asset size,
    # so it only needs orienting, not placing at a physical distance. We still
    # compute a position purely to derive its aim direction.
    rim = _define_light(stage, "rim", UsdLux.DistantLight)
    rim_offset = spherical_to_cartesian(
        radius * RIM_DISTANCE_FACTOR, rim_azimuth, rim_elevation)
    rim_pos = Gf.Vec3d(center) + rim_offset
    _place_light(rim, rim_pos, center, radius)
    _set_light_attrs(
        rim,
        # Distant lights are not distance attenuated, so no falloff term.
        intensity=(rim_base / REFERENCE_INTENSITY) * intensity_mult * exposure_gain,
        color=rim_color,
        angle=1.0,  # a small angular size keeps the rim crisp
    )
    created["rim"] = rim.GetPath().pathString

    return created


def _set_light_attrs(light, intensity, color, width=None, height=None,
                     spread=None, angle=None):
    """Author the common UsdLux inputs on ``light``.

    Only the attributes relevant to the light's schema are written; ``width``,
    ``height`` and ``spread`` apply to ``RectLight`` while ``angle`` applies to
    ``DistantLight``. Using ``CreateIntensityAttr`` / ``CreateColorAttr`` keeps
    the code valid across the UsdLux versions shipped with recent Houdini.

    Args:
        light: The ``UsdLux`` light schema object to author on.
        intensity: Scalar intensity for the light.
        color: An ``(r, g, b)`` tuple in linear space.
        width: Optional RectLight width.
        height: Optional RectLight height.
        spread: Optional RectLight spread in degrees.
        angle: Optional DistantLight angular diameter in degrees.
    """
    light.CreateIntensityAttr(float(intensity))
    light.CreateColorAttr(Gf.Vec3f(*[float(c) for c in color]))

    prim = light.GetPrim()
    if width is not None:
        light.CreateWidthAttr(float(width))
    if height is not None:
        light.CreateHeightAttr(float(height))
    if spread is not None:
        # ``inputs:shaping:cone:softness`` exists on shaping API; spread on a
        # RectLight is authored as the dedicated attribute when available.
        spread_attr = prim.CreateAttribute(
            "inputs:shaping:cone:angle", Sdf.ValueTypeNames.Float)
        spread_attr.Set(float(spread))
    if angle is not None:
        light.CreateAngleAttr(float(angle))


def _read_parm(node, parm_name, default):
    """Return the evaluated value of ``parm_name`` on ``node`` if it exists.

    The host Python LOP exposes spare parameters created by
    ``build_lighting_hda.py``. We read them defensively so the module also
    works when those parameters are absent (for example during testing).

    Args:
        node: The host Python LOP node.
        parm_name: Name of the parameter to read.
        default: Value returned when the parameter is missing.

    Returns:
        The evaluated parameter value, or ``default``.
    """
    parm = node.parm(parm_name)
    if parm is None:
        return default
    return parm.eval()


def _resolve_target_path(stage, requested):
    """Return a usable prim path to light.

    Falls back to the stage's default prim, then to the first child of the
    pseudo-root, so the rig has something to measure even when the artist has
    not typed a path.

    Args:
        stage: The composed stage.
        requested: The artist-supplied path (may be empty).

    Returns:
        A prim path string.
    """
    if requested:
        return requested
    default_prim = stage.GetDefaultPrim()
    if default_prim and default_prim.IsValid():
        return default_prim.GetPath().pathString
    for child in stage.GetPseudoRoot().GetChildren():
        return child.GetPath().pathString
    return ""


def main():
    """Entry point executed when the Python LOP cooks.

    Reads the rig parameters from the host node, measures the target asset and
    authors the three-point rig onto the editable stage.
    """
    # These names are injected by Houdini inside a Python LOP. Outside Houdini
    # they will not exist, which is why the module guards its imports above.
    stage = node.editableStage()  # noqa: F821  pylint: disable=undefined-variable
    host = node  # noqa: F821  pylint: disable=undefined-variable

    target_path = _resolve_target_path(
        stage, _read_parm(host, "target_path", ""))

    center, _size, radius = compute_bounds(stage, target_path)

    params = {
        "key_angle": _read_parm(host, "key_angle", 35.0),
        "key_elevation": _read_parm(host, "key_elevation", 45.0),
        "intensity_mult": _read_parm(host, "intensity_mult", 1.0),
        "mood": lighting_moods.get_mood(_read_parm(host, "mood", "")),
    }

    # If the mood preset suggests an elevation and the artist has not overridden
    # it, fall back to the mood's recommended key elevation.
    if host.parm("key_elevation") is None:
        params["key_elevation"] = params["mood"].get("key_elevation", 45.0)

    UsdGeom.Scope.Define(stage, Sdf.Path(RIG_SCOPE))
    build_three_point(stage, center, radius, params)


# Inside a Python LOP, Houdini executes the module top-to-bottom, so we call
# main() when the injected ``node`` global is present. The guard also lets the
# file be imported by tooling and unit tests without side effects.
if "node" in globals():
    main()
