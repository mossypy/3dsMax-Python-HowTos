"""Generate a Nuke slap-comp template that mirrors the COPs network.

This module is intentionally *import-safe outside of Nuke*: importing it never
requires the ``nuke`` module. The primary entry point,
:func:`generate_nk_script`, is pure Python and emits a valid ``.nk`` script as
text, so it can run inside Houdini, on a render farm, or in any stock CPython
interpreter. A second entry point, :func:`build_in_nuke`, builds the same graph
live using Nuke's node API, but it only imports ``nuke`` when actually called.

The slap-comp graph produced is::

    Read (render) ----\\
                       Merge (over) ---> OCIOColorTransform ---> Grade
    Read (background)-/                                            |
                                                                   v
                                          Write <--- Text2 (metadata burn-in)

A ``.nk`` file is just a flat, line-oriented text format: each node is opened
with ``NodeClass {`` , followed by ``knob value`` lines, and closed with ``}``.
Connectivity is implicit through node ordering and ``set``/``push`` stack
operations; for a simple linear graph with one branch we use explicit
``set``/``push`` markers to wire the background into the merge.
"""


def format_metadata_text(metadata):
    """Return the metadata burn-in string used by the Nuke ``Text2`` node.

    Mirrors the COPs slap-comp burn-in so the Nuke and Houdini templates show
    identical information. Nuke expands ``[metadata]`` and TCL expressions at
    render time, but here we build a plain multi-line block; the frame number
    is injected with Nuke's ``[frame]`` expression.

    Recognised keys (all optional): ``asset`` / ``asset_name``, ``fps`` /
    ``frame_rate``, ``lens`` / ``focal_length``, ``shot`` and ``artist``.

    Args:
        metadata: A dictionary of shot/asset information.

    Returns:
        A newline-separated string for the ``message`` knob of a ``Text2``
        node, or ``"slapcomp"`` when nothing useful is supplied.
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
        if isinstance(lens, (int, float)):
            lens = "{0}mm".format(lens)
        lines.append("LENS: {0}".format(lens))

    artist = first("artist")
    if artist is not None:
        lines.append("ARTIST: {0}".format(artist))

    # ``[frame]`` is a Nuke TCL expression evaluated per output frame.
    lines.append("FRAME: [frame]")

    if not lines:
        return "slapcomp"
    return "\n".join(lines)


def _nk_escape(text):
    """Escape a string for safe embedding inside a ``.nk`` knob value.

    Nuke knob values are TCL words: curly braces and backslashes are
    significant, and multi-line values are wrapped in braces. We escape the
    characters that would otherwise terminate or corrupt the value.

    Args:
        text: The raw string to escape.

    Returns:
        The escaped string, with newlines preserved (they are legal inside a
        brace-wrapped knob value).
    """
    return (text.replace("\\", "\\\\")
                .replace("{", "\\{")
                .replace("}", "\\}"))


def generate_nk_script(output_path, render_path, background_path, metadata,
                       input_colorspace="scene_linear",
                       output_colorspace="sRGB"):
    """Build the ``.nk`` slap-comp script as text and write it to disk.

    The generated script implements the full slap-comp: it reads the Karma
    render and a corporate background, merges the render *over* the background,
    applies an :class:`OCIOColorTransform` grade, burns metadata text into the
    frame, and writes the result. The script is written verbatim so it opens
    cleanly in Nuke without any Python dependency.

    Args:
        output_path: Where to write the generated ``.nk`` file.
        render_path: Path to the Karma render sequence (Nuke ``%04d`` or
            ``####`` padding is honoured by Nuke's ``Read`` node).
        background_path: Path to the corporate background image.
        metadata: Dictionary of shot/asset info for the burn-in.
        input_colorspace: OCIO source colour space of the render.
        output_colorspace: OCIO destination/display colour space.

    Returns:
        The full ``.nk`` script as a string (also written to ``output_path``).
    """
    burn_text = _nk_escape(format_metadata_text(metadata))
    read_render = _nk_escape(render_path)
    read_bg = _nk_escape(background_path)
    write_path = _nk_escape(output_path.replace(".nk", ".####.exr")
                            if output_path.endswith(".nk")
                            else output_path)

    # A .nk file is line-oriented. We use ``set Nxx [stack 0]`` to remember the
    # background node on the stack, then ``push $Nxx`` to feed it as the second
    # input of the Merge2 node ("over" places input A over input B/bg).
    lines = [
        "# Auto-generated slap-comp template. Do not hand-edit.",
        "version 13.2 v4",
        "",
        # --- Background plate (pushed first so it is the B/background input) --
        "Read {",
        " inputs 0",
        ' file "{0}"'.format(read_bg),
        " name BackgroundRead",
        " xpos 0",
        " ypos 0",
        "}",
        "set Nbg [stack 0]",
        "",
        # --- Foreground: the Karma render -----------------------------------
        "Read {",
        " inputs 0",
        ' file "{0}"'.format(read_render),
        " name RenderRead",
        " xpos 200",
        " ypos 0",
        "}",
        "",
        # --- Merge the render (A) over the background (B) --------------------
        "Merge2 {",
        " inputs 2",
        " operation over",
        " name SlapComp_Over",
        " xpos 200",
        " ypos 100",
        "}",
        "push $Nbg",  # provide the background as the B input of the Merge
        "",
        # --- Colour grade via OCIO ------------------------------------------
        "OCIOColorTransform {",
        ' in_colorspace "{0}"'.format(_nk_escape(input_colorspace)),
        ' out_colorspace "{0}"'.format(_nk_escape(output_colorspace)),
        " name SlapComp_Grade",
        " xpos 200",
        " ypos 200",
        "}",
        "",
        # --- Metadata burn-in -----------------------------------------------
        "Text2 {",
        " inputs 1",
        " message {" + burn_text + "}",
        " global_font_scale 0.5",
        " box {40 40 900 400}",
        " xjustify left",
        " yjustify bottom",
        " name SlapComp_Burnin",
        " xpos 200",
        " ypos 300",
        "}",
        "",
        # --- Output ----------------------------------------------------------
        "Write {",
        ' file "{0}"'.format(write_path),
        " file_type exr",
        ' channels rgba',
        " name SlapComp_Write",
        " xpos 200",
        " ypos 400",
        "}",
        "",
    ]
    script = "\n".join(lines)

    with open(output_path, "w", encoding="utf-8") as handle:
        handle.write(script)
    return script


def build_in_nuke(render_path, background_path, metadata,
                  output_path="slapcomp.####.exr",
                  input_colorspace="scene_linear",
                  output_colorspace="sRGB"):
    """Build the slap-comp graph live inside Nuke using the ``nuke`` API.

    This is the interactive counterpart to :func:`generate_nk_script`. It is
    only usable inside a Nuke session; the ``nuke`` module is imported lazily so
    importing this file elsewhere never fails.

    Args:
        render_path: Path to the Karma render sequence.
        background_path: Path to the corporate background image.
        metadata: Dictionary of shot/asset info for the burn-in.
        output_path: Path the ``Write`` node renders to.
        input_colorspace: OCIO source colour space of the render.
        output_colorspace: OCIO destination/display colour space.

    Returns:
        The created ``Write`` node.

    Raises:
        ImportError: If called outside of a Nuke session.
    """
    import nuke  # pylint: disable=import-error,import-outside-toplevel

    background = nuke.nodes.Read(file=background_path, name="BackgroundRead")
    render = nuke.nodes.Read(file=render_path, name="RenderRead")

    merge = nuke.nodes.Merge2(operation="over", name="SlapComp_Over")
    merge.setInput(0, render)       # A input: foreground render
    merge.setInput(1, background)   # B input: background plate

    grade = nuke.nodes.OCIOColorTransform(
        in_colorspace=input_colorspace,
        out_colorspace=output_colorspace,
        name="SlapComp_Grade")
    grade.setInput(0, merge)

    burnin = nuke.nodes.Text2(
        message=format_metadata_text(metadata),
        name="SlapComp_Burnin")
    burnin.setInput(0, grade)

    write = nuke.nodes.Write(
        file=output_path, file_type="exr", name="SlapComp_Write")
    write.setInput(0, burnin)
    return write
