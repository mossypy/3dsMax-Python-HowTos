"""COPs slap-comp network builder for the QC pipeline.

This module is ``hou``-driven: it constructs a Houdini Compositing (COPs2,
``img`` context) network that assembles a quick "slap-comp" from a Karma
render. A slap-comp is a fast, templated composite used for dailies / review:
it layers the render over a corporate background, applies a colour grade via an
OpenColorIO (OCIO) transform, burns metadata text into the frame (asset name,
frame rate, lens), and writes the result to disk.

The resulting node graph is::

    file (render) ---\\
                      over ---> ocio (grade) ---> over (text) ---> rop (out)
    file (backplate)-/                                ^
                                                  font (metadata)

The builder is deliberately tolerant of parameter-name differences between
Houdini versions: every ``parm`` lookup is guarded so a missing knob simply
leaves the node at its default rather than raising.

The Houdini import is guarded with ``# pylint: disable=import-error`` so the
module also reads cleanly through an external linter.
"""

# pylint: disable=import-error
import hou
# pylint: enable=import-error


# Default COLOR spaces for the grade. These match the OCIO config shipped with
# most studios (ACES): linear scene-referred in, sRGB/Rec.709 display out.
DEFAULT_INPUT_COLORSPACE = "scene_linear"
DEFAULT_OUTPUT_COLORSPACE = "color_picking"


def format_metadata_text(metadata):
    """Return a multi-line burn-in string from a ``metadata`` dictionary.

    The slap-comp burns a small information block into the corner of the frame.
    This helper builds that text from a loosely-typed dictionary so callers can
    pass whatever they have without worrying about missing keys.

    Recognised keys (all optional): ``asset`` / ``asset_name``, ``fps`` /
    ``frame_rate``, ``lens`` / ``focal_length``, ``shot`` and ``artist``.

    Args:
        metadata: A dictionary of shot/asset information.

    Returns:
        A newline-separated string suitable for a COPs ``font`` node, or a
        single ``"slapcomp"`` placeholder when nothing useful was supplied.
    """
    metadata = metadata or {}

    def first(*keys):
        """Return the first present, non-empty value among ``keys``."""
        for key in keys:
            value = metadata.get(key)
            if value not in (None, ""):
                return value
        return None

    lines = []
    asset = first("asset", "asset_name")
    if asset is not None:
        lines.append("ASSET: {0}".format(asset))

    shot = first("shot", "shot_name")
    if shot is not None:
        lines.append("SHOT: {0}".format(shot))

    fps = first("fps", "frame_rate")
    if fps is not None:
        lines.append("FPS: {0}".format(fps))

    lens = first("lens", "focal_length")
    if lens is not None:
        # Append a mm unit when a bare number was supplied.
        if isinstance(lens, (int, float)):
            lens = "{0}mm".format(lens)
        lines.append("LENS: {0}".format(lens))

    artist = first("artist")
    if artist is not None:
        lines.append("ARTIST: {0}".format(artist))

    # ``$F4`` is expanded by Houdini at cook time to the zero-padded frame.
    lines.append("FRAME: $F4")

    if not lines:
        return "slapcomp"
    return "\n".join(lines)


def _set_parm(node, parm_name, value):
    """Set ``parm_name`` on ``node`` to ``value`` if that parameter exists.

    Args:
        node: The ``hou.Node`` whose parameter to set.
        parm_name: The parameter name to look up.
        value: The value to assign.

    Returns:
        ``True`` if the parameter existed and was set, ``False`` otherwise.
    """
    parm = node.parm(parm_name)
    if parm is None:
        return False
    parm.set(value)
    return True


def build_slapcomp_network(parent, render_path, background_path, metadata):
    """Build a COPs2 slap-comp network under ``parent`` and return the output.

    Args:
        parent: A ``hou.Node`` in which to build the COPs network. This may be
            an ``img`` (COPs2 network) node, or any node under which one can be
            created; pass for example ``hou.node("/img")`` or a freshly created
            ``hou.node("/").createNode("img").createNode("img")``.
        render_path: Disk path (with optional ``$F4``) to the Karma render to
            read in as the foreground.
        background_path: Disk path to the corporate background / backplate.
        metadata: Dictionary of shot/asset info for the burn-in (see
            :func:`format_metadata_text`).

    Returns:
        The ``rop_comp`` output ``hou.Node`` that writes the final slap-comp.
    """
    # --- Foreground: the Karma render ------------------------------------
    render_in = parent.createNode("file", "render_in")
    _set_parm(render_in, "filename1", render_path)

    # --- Background: the corporate backplate ------------------------------
    backplate_in = parent.createNode("file", "backplate_in")
    _set_parm(backplate_in, "filename1", background_path)

    # --- Composite the render over the backplate --------------------------
    over_bg = parent.createNode("over", "over_background")
    # Input 0 is the foreground, input 1 is the background for an ``over``.
    over_bg.setInput(0, render_in)
    over_bg.setInput(1, backplate_in)

    # --- Colour grade via OCIO -------------------------------------------
    grade = parent.createNode("ocio", "color_grade")
    grade.setFirstInput(over_bg)
    # Convert from scene-linear into a display/grading space. Parameter names
    # vary across builds, so we try the common ones defensively.
    if not _set_parm(grade, "ocio_src", DEFAULT_INPUT_COLORSPACE):
        _set_parm(grade, "fromspace", DEFAULT_INPUT_COLORSPACE)
    if not _set_parm(grade, "ocio_dst", DEFAULT_OUTPUT_COLORSPACE):
        _set_parm(grade, "tospace", DEFAULT_OUTPUT_COLORSPACE)

    # --- Metadata burn-in -------------------------------------------------
    font = parent.createNode("font", "metadata_burnin")
    _set_parm(font, "text", format_metadata_text(metadata))
    # Anchor the text to the lower-left corner with a small inset.
    _set_parm(font, "fontsize", 0.025)
    _set_parm(font, "originx", 0.02)
    _set_parm(font, "originy", 0.03)

    # Composite the text over the graded image.
    over_text = parent.createNode("over", "over_metadata")
    over_text.setInput(0, font)
    over_text.setInput(1, grade)

    # --- Output -----------------------------------------------------------
    rop = parent.createNode("rop_comp", "slapcomp_out")
    rop.setFirstInput(over_text)
    _set_parm(rop, "copoutput", "$HIP/slapcomp/$HIPNAME.slapcomp.$F4.exr")
    # ``trange`` of 1 renders the configured frame range, not just the frame.
    _set_parm(rop, "trange", 1)

    parent.layoutChildren()
    return rop
