"""Procedural lighting mood presets for the studio lighting rig.

This is a pure-Python module: it has no dependency on Houdini's ``hou`` module
or on USD, so it can be imported anywhere (including a unit-test harness) and
re-used by :mod:`lighting_rig_lop`.

Each entry in :data:`MOODS` is a self-contained recipe that reshapes the
classic three-point rig (Key, Fill, Rim). The values are expressed as
*ratios* and *physical-ish* quantities so that the rig builder can keep them
independent from the absolute scale of the asset:

``key_fill_ratio``
    How much brighter the Key light is than the Fill light. A high ratio gives
    a contrasty, shadowed look; a ratio near 1.0 gives flat, even lighting.
``rim_ratio``
    Rim (back/separation) light intensity relative to the Key.
``key_elevation``
    Suggested vertical angle of the Key light above the horizon, in degrees.
``key_kelvin`` / ``fill_kelvin`` / ``rim_kelvin``
    Colour temperatures in Kelvin, converted to linear RGB at build time.
``key_spread`` / ``fill_spread``
    Soft-edge spread (in degrees) for the area lights; smaller is more focused.
``exposure``
    A global stop-style exposure offset applied on top of the rig defaults.
"""

# The presets below are intentionally hand-tuned rather than computed so that
# artists get recognisable, named looks straight out of the box.
MOODS = {
    "moody": {
        "label": "Moody",
        "key_fill_ratio": 8.0,      # strong falloff into shadow
        "rim_ratio": 1.5,           # a bright rim to separate from a dark bg
        "key_elevation": 35.0,
        "key_kelvin": 4200,         # slightly warm key
        "fill_kelvin": 7500,        # cool fill for colour contrast
        "rim_kelvin": 6500,
        "key_spread": 25.0,
        "fill_spread": 60.0,
        "exposure": -0.5,
    },
    "high_key_commercial": {
        "label": "High-Key Commercial",
        "key_fill_ratio": 1.8,      # near-shadowless product look
        "rim_ratio": 0.6,
        "key_elevation": 50.0,
        "key_kelvin": 6500,         # neutral daylight
        "fill_kelvin": 6500,
        "rim_kelvin": 6500,
        "key_spread": 70.0,         # large soft sources
        "fill_spread": 80.0,
        "exposure": 0.75,
    },
    "dramatic": {
        "label": "Dramatic",
        "key_fill_ratio": 16.0,     # near single-source, hard contrast
        "rim_ratio": 2.5,
        "key_elevation": 20.0,      # low, raking key
        "key_kelvin": 3200,         # warm tungsten key
        "fill_kelvin": 9000,        # very cool, faint fill
        "rim_kelvin": 6500,
        "key_spread": 12.0,         # tight, focused key
        "fill_spread": 45.0,
        "exposure": -1.0,
    },
}

# The preset returned when an unknown mood name is requested.
DEFAULT_MOOD = "high_key_commercial"


def get_mood(name):
    """Return a copy of the preset dict for ``name``.

    Lookup is case-insensitive and tolerant of spaces or hyphens (so
    ``"High-Key Commercial"`` resolves to ``"high_key_commercial"``). If the
    name cannot be matched, the :data:`DEFAULT_MOOD` preset is returned instead
    of raising, which keeps the rig robust inside a cooking LOP.

    Args:
        name: The mood key or human label to look up.

    Returns:
        A shallow copy of the matching entry in :data:`MOODS`.
    """
    if not name:
        return dict(MOODS[DEFAULT_MOOD])
    key = str(name).strip().lower().replace(" ", "_").replace("-", "_")
    preset = MOODS.get(key)
    if preset is None:
        preset = MOODS[DEFAULT_MOOD]
    # Return a copy so callers can mutate freely without poisoning the table.
    return dict(preset)


def mood_names():
    """Return the list of canonical mood keys in display order.

    Returns:
        A list of strings suitable for populating a menu.
    """
    return list(MOODS.keys())


def kelvin_to_rgb(kelvin):
    """Approximate a black-body colour temperature as linear RGB.

    This uses Tanner Helland's well-known piecewise polynomial fit to the
    Planckian locus, which is accurate enough for look-development lighting.
    The result is normalised so the brightest channel is ``1.0`` and is
    returned in (roughly) linear space, which is what USD/Hydra expect for the
    ``inputs:color`` attribute of a UsdLux light.

    Args:
        kelvin: Colour temperature in Kelvin. Sensible range is 1000-40000.

    Returns:
        A 3-tuple ``(r, g, b)`` of floats in the ``[0.0, 1.0]`` range.
    """
    # Clamp to the range the approximation was fitted for.
    temp = sorted((1000.0, float(kelvin), 40000.0))[1] / 100.0

    # --- Red ---------------------------------------------------------------
    if temp <= 66.0:
        red = 255.0
    else:
        red = 329.698727446 * ((temp - 60.0) ** -0.1332047592)

    # --- Green -------------------------------------------------------------
    if temp <= 66.0:
        green = 99.4708025861 * _safe_log(temp) - 161.1195681661
    else:
        green = 288.1221695283 * ((temp - 60.0) ** -0.0755148492)

    # --- Blue --------------------------------------------------------------
    if temp >= 66.0:
        blue = 255.0
    elif temp <= 19.0:
        blue = 0.0
    else:
        blue = 138.5177312231 * _safe_log(temp - 10.0) - 305.0447927307

    return (
        _normalise_channel(red),
        _normalise_channel(green),
        _normalise_channel(blue),
    )


def _safe_log(value):
    """Return the natural log of ``value`` guarding against non-positive input.

    Args:
        value: The number to take the logarithm of.

    Returns:
        ``math.log(value)`` or ``0.0`` when ``value`` is not positive.
    """
    import math
    if value <= 0.0:
        return 0.0
    return math.log(value)


def _normalise_channel(value):
    """Clamp a 0-255 channel value into the normalised ``[0.0, 1.0]`` range.

    Args:
        value: A raw channel intensity in the 0-255 domain.

    Returns:
        The clamped, normalised float.
    """
    clamped = sorted((0.0, value, 255.0))[1]
    return clamped / 255.0
