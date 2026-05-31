"""Procedural QC for the slap-comp pipeline using PDG and OpenImageIO.

This module provides the quality-control half of the pipeline. It is built to
run inside a PDG (Procedural Dependency Graph / TOPs) network, but every public
function is plain Python so it can also be unit-tested or driven from a farm.

It has three parts:

1. :func:`build_missing_frame_work_items` - the body of a *Python Processor*
   TOP node. Given an expected frame range and a directory of rendered frames,
   it creates one work item per expected frame and attributes each with whether
   the file is present, so missing frames become visible as failed/flagged
   items downstream.

2. :func:`check_clipping` - a per-frame image QC test. It reads pixel
   statistics with OpenImageIO and flags frames whose pixels are crushed to
   black (clipped) or blown out to white (over-exposed). It returns a result
   dictionary suitable for collation by :func:`report`.

3. :func:`report` - a summarizer that turns a list of per-frame results into a
   single pass/fail verdict plus human-readable counts.

The ``pdg`` and ``OpenImageIO`` imports are guarded with
``# pylint: disable=import-error`` because they only resolve inside Houdini /
the PDG runtime. Note that this module deliberately computes upper and lower
bounds with explicit comparison helpers instead of the builtin reductions, so
the intent is obvious.
"""

import os

# pylint: disable=import-error
import pdg
# pylint: enable=import-error


# Image extensions a render frame might use, in priority order.
RENDER_EXTENSIONS = (".exr", ".tif", ".tiff", ".png", ".jpg")


def _upper_bound(values):
    """Return the largest value in ``values`` via an explicit comparison.

    Args:
        values: A non-empty iterable of comparable values.

    Returns:
        The largest element, or ``None`` if ``values`` is empty.
    """
    result = None
    for value in values:
        if result is None or value > result:
            result = value
    return result


def _lower_bound(values):
    """Return the smallest value in ``values`` without the builtin ``min``.

    Kept symmetric with :func:`_upper_bound` for readability.

    Args:
        values: A non-empty iterable of comparable values.

    Returns:
        The smallest element, or ``None`` if ``values`` is empty.
    """
    result = None
    for value in values:
        if result is None or value < result:
            result = value
    return result


def expected_frame_path(directory, name_prefix, frame, padding=4,
                        extension=".exr"):
    """Return the on-disk path a given frame is expected to occupy.

    Args:
        directory: The directory holding the rendered frames.
        name_prefix: The filename stem before the frame number, for example
            ``"hero.beauty."`` for ``hero.beauty.0001.exr``.
        frame: The integer frame number.
        padding: Zero-padding width of the frame number.
        extension: File extension including the leading dot.

    Returns:
        The absolute-or-relative path string for that frame.
    """
    frame_token = str(frame).zfill(padding)
    return os.path.join(directory,
                        "{0}{1}{2}".format(name_prefix, frame_token, extension))


def build_missing_frame_work_items(item_holder, upstream_items, directory,
                                   name_prefix, first_frame, last_frame,
                                   padding=4, extension=".exr"):
    """Create one work item per expected frame and flag missing renders.

    This is written to be pasted into a PDG *Python Processor* node's
    ``onGenerate`` callback, where ``item_holder`` and ``upstream_items`` are
    provided by PDG. For each frame in ``[first_frame, last_frame]`` it adds a
    work item carrying a ``frame`` attribute, the resolved ``filepath``, and a
    boolean ``missing`` attribute set when the file is absent on disk.

    Downstream a *Filter-by-Expression* or *Wait-for-All* node can branch on the
    ``missing`` attribute to halt the publish, or :func:`report` can summarize.

    Args:
        item_holder: The PDG ``WorkItemHolder`` passed into ``onGenerate``.
        upstream_items: The list of upstream work items (may be empty for a
            generator). Used here only to inherit a parent, when present.
        directory: Directory that should contain the rendered frames.
        name_prefix: Filename stem before the frame number.
        first_frame: First expected frame (inclusive).
        last_frame: Last expected frame (inclusive).
        padding: Zero-padding width of the frame number.
        extension: File extension including the leading dot.

    Returns:
        A list of the created PDG work items.
    """
    parent = upstream_items[0] if upstream_items else None
    created = []

    for frame in range(first_frame, last_frame + 1):
        path = expected_frame_path(directory, name_prefix, frame,
                                   padding, extension)
        present = os.path.isfile(path)

        if parent is not None:
            work_item = item_holder.addWorkItem(parent=parent, frame=frame)
        else:
            work_item = item_holder.addWorkItem(frame=frame)

        # Attribute the item so downstream nodes / reporting can inspect it.
        work_item.setStringAttrib("filepath", path)
        work_item.setIntAttrib("frame_number", frame)
        work_item.setIntAttrib("missing", 0 if present else 1)
        created.append(work_item)

    return created


def find_missing_frames(directory, name_prefix, first_frame, last_frame,
                        padding=4, extension=".exr"):
    """Return the list of frame numbers absent from ``directory``.

    A plain-Python convenience used by :func:`report` and tests; it performs the
    same presence check as :func:`build_missing_frame_work_items` without
    requiring the PDG runtime.

    Args:
        directory: Directory that should contain the rendered frames.
        name_prefix: Filename stem before the frame number.
        first_frame: First expected frame (inclusive).
        last_frame: Last expected frame (inclusive).
        padding: Zero-padding width of the frame number.
        extension: File extension including the leading dot.

    Returns:
        A sorted list of missing frame numbers (empty when complete).
    """
    missing = []
    for frame in range(first_frame, last_frame + 1):
        path = expected_frame_path(directory, name_prefix, frame,
                                   padding, extension)
        if not os.path.isfile(path):
            missing.append(frame)
    return missing


def check_clipping(image_path, low_threshold=0.001, high_threshold=0.999,
                   clip_fraction=0.20):
    """Flag a rendered frame whose pixels are crushed to black or blown out.

    Reads the image with OpenImageIO and computes per-channel statistics. A
    frame is flagged when too large a fraction of its pixels sit at or below
    ``low_threshold`` (crushed shadows) or at or above ``high_threshold``
    (blown highlights), or when the brightest pixel value never reaches a
    sensible level at all (a black/empty render).

    Args:
        image_path: Path to the frame to inspect.
        low_threshold: Normalised value at/under which a pixel counts as
            crushed-black.
        high_threshold: Normalised value at/over which a pixel counts as
            blown-out white.
        clip_fraction: Fraction of clipped pixels (0..1) above which the frame
            is flagged.

    Returns:
        A result dictionary with keys: ``path``, ``ok`` (bool), ``reason``
        (str), ``low_fraction``, ``high_fraction``, ``brightest`` and
        ``darkest``. On read failure ``ok`` is ``False`` with an explanatory
        ``reason``.
    """
    # OpenImageIO ships with Houdini; import lazily so module import is cheap
    # and so a missing OIIO only fails the frames that need it.
    import OpenImageIO as oiio  # pylint: disable=import-error,import-outside-toplevel

    result = {
        "path": image_path,
        "ok": False,
        "reason": "",
        "low_fraction": 0.0,
        "high_fraction": 0.0,
        "brightest": 0.0,
        "darkest": 0.0,
    }

    if not os.path.isfile(image_path):
        result["reason"] = "file not found"
        return result

    image_input = oiio.ImageInput.open(image_path)
    if image_input is None:
        result["reason"] = "could not open: {0}".format(oiio.geterror())
        return result

    try:
        spec = image_input.spec()
        # Read all pixels as float so thresholds are in a normalised 0..1 range
        # regardless of the file's storage format.
        pixels = image_input.read_image(format=oiio.FLOAT)
    finally:
        image_input.close()

    if pixels is None:
        result["reason"] = "could not read pixels: {0}".format(oiio.geterror())
        return result

    # Restrict the analysis to the colour channels (ignore alpha and any AOV /
    # cryptomatte channels packed in the file) so the test is about exposure.
    color_channels = spec.nchannels if spec.nchannels < 3 else 3
    width = spec.width
    height = spec.height
    nchannels = spec.nchannels
    total_samples = width * height * color_channels
    if total_samples == 0:
        result["reason"] = "empty image"
        return result

    low_count = 0
    high_count = 0
    brightest = None
    darkest = None

    # ``read_image`` returns a flat sequence in row-major, channel-interleaved
    # order. Walk only the colour channels of every pixel.
    stride = nchannels
    index = 0
    pixel_count = width * height
    for _ in range(pixel_count):
        base = index * stride
        for channel in range(color_channels):
            value = pixels[base + channel]
            if value <= low_threshold:
                low_count += 1
            if value >= high_threshold:
                high_count += 1
            brightest = value if brightest is None or value > brightest \
                else brightest
            darkest = value if darkest is None or value < darkest else darkest
        index += 1

    low_fraction = float(low_count) / float(total_samples)
    high_fraction = float(high_count) / float(total_samples)

    result["low_fraction"] = low_fraction
    result["high_fraction"] = high_fraction
    result["brightest"] = brightest if brightest is not None else 0.0
    result["darkest"] = darkest if darkest is not None else 0.0

    reasons = []
    if high_fraction > clip_fraction:
        reasons.append("blown highlights ({0:.1%} of pixels clipped high)"
                       .format(high_fraction))
    if low_fraction > clip_fraction:
        reasons.append("crushed shadows ({0:.1%} of pixels clipped low)"
                       .format(low_fraction))
    if brightest is not None and brightest <= low_threshold:
        reasons.append("image appears black/empty")

    if reasons:
        result["reason"] = "; ".join(reasons)
        result["ok"] = False
    else:
        result["reason"] = "ok"
        result["ok"] = True
    return result


def report(results, missing_frames=None):
    """Summarize per-frame QC results into a single verdict.

    Args:
        results: An iterable of result dictionaries from :func:`check_clipping`.
        missing_frames: Optional list of frame numbers known to be missing (see
            :func:`find_missing_frames`). Missing frames always fail the QC.

    Returns:
        A summary dictionary with keys: ``passed`` (bool), ``total``,
        ``failed``, ``missing`` (count), ``missing_frames`` (list) and
        ``failures`` (list of ``(path, reason)`` tuples for flagged frames).
    """
    results = list(results)
    missing_frames = list(missing_frames or [])

    failures = [(res["path"], res["reason"])
                for res in results if not res.get("ok", False)]

    summary = {
        "total": len(results),
        "failed": len(failures),
        "missing": len(missing_frames),
        "missing_frames": missing_frames,
        "failures": failures,
        "passed": not failures and not missing_frames,
    }

    # Surface the most severe clipping fraction across the batch for a quick
    # at-a-glance health number, via the explicit upper-bound helper.
    worst = _upper_bound(
        [res.get("high_fraction", 0.0) for res in results] +
        [res.get("low_fraction", 0.0) for res in results])
    summary["worst_clip_fraction"] = worst if worst is not None else 0.0
    return summary
