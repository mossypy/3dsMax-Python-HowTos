"""Programmatically build the Procedural Studio Lighting Rig HDA.

Run this from Houdini's Python shell (Windows > Python Shell). It builds a LOP
subnetwork containing:

    * a subnet input, so an upstream asset can be piped straight in;
    * a Python LOP that loads ``lighting_rig_lop.py``, which measures the asset
      and authors the Key/Fill/Rim rig;

and exposes a clean parameter interface (a target prim path, a key azimuth and
elevation slider, an intensity multiplier and a ``mood`` menu populated from
:data:`lighting_moods.MOODS`). A callback on the mood menu forces the rig to
recook so the look updates immediately. Finally the subnetwork is promoted to a
Houdini Digital Asset on disk with ``subnet.createDigitalAsset(...)``.

The resulting HDA can be dropped into any ``/stage`` (Solaris) context and wired
after an asset import; it will keep its three-point rig sized and balanced for
whatever asset flows through it.
"""

import os

# pylint: disable=import-error
import hou
# pylint: enable=import-error

import lighting_moods


def _read_lop_script():
    """Return the source of ``lighting_rig_lop.py`` next to this file.

    The contents are embedded into the Python LOP's ``python`` parm so the
    finished HDA is self-contained and does not depend on the script staying on
    disk after the asset is built.

    Returns:
        The script source as a string.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    script_path = os.path.join(here, "lighting_rig_lop.py")
    with open(script_path, "r", encoding="utf-8") as handle:
        return handle.read()


def _mood_menu_items():
    """Return a flat ``(token, label, token, label, ...)`` tuple for the menu.

    :class:`hou.MenuParmTemplate` expects parallel token/label sequences. We
    build them from :data:`lighting_moods.MOODS` so adding a new mood preset
    automatically extends the HDA's menu.

    Returns:
        A tuple ``(tokens, labels)`` of equal-length tuples.
    """
    tokens = []
    labels = []
    for key in lighting_moods.mood_names():
        tokens.append(key)
        labels.append(lighting_moods.MOODS[key].get("label", key))
    return tuple(tokens), tuple(labels)


def _build_parm_template_group():
    """Return a :class:`hou.ParmTemplateGroup` describing the HDA interface.

    The interface contains the target prim path, key azimuth and elevation
    sliders, an intensity multiplier and a mood menu whose callback recooks the
    inner Python LOP.

    Returns:
        The populated :class:`hou.ParmTemplateGroup`.
    """
    group = hou.ParmTemplateGroup()

    group.append(hou.StringParmTemplate(
        "target_path", "Target Prim", 1,
        default_value=("",),
        help="Prim to light. Leave empty to use the stage default prim."))

    group.append(hou.FloatParmTemplate(
        "key_angle", "Key Angle", 1,
        default_value=(35.0,),
        min=-180.0, max=180.0,
        min_is_strict=True, max_is_strict=True,
        help="Azimuth of the key light around the asset, in degrees."))

    group.append(hou.FloatParmTemplate(
        "key_elevation", "Key Elevation", 1,
        default_value=(45.0,),
        min=0.0, max=90.0,
        min_is_strict=True, max_is_strict=True,
        help="Elevation of the key light above the horizon, in degrees."))

    group.append(hou.FloatParmTemplate(
        "intensity_mult", "Intensity Multiplier", 1,
        default_value=(1.0,),
        min=0.0, max=4.0,
        help="Global multiplier on every light's intensity."))

    tokens, labels = _mood_menu_items()
    group.append(hou.MenuParmTemplate(
        "mood", "Lighting Mood", tokens, labels,
        default_value=tokens.index(lighting_moods.DEFAULT_MOOD)
        if lighting_moods.DEFAULT_MOOD in tokens else 0,
        script_callback="hou.phm().recook(kwargs)",
        script_callback_language=hou.scriptLanguage.Python,
        help="Procedural lighting mood preset to drive the rig balance."))

    return group


def _build_subnet(parent):
    """Create the LOP subnetwork and its inner Python LOP node.

    ``parent`` is the ``/stage`` node (or any LOP network). The Python LOP is
    wired to the subnet's input so an upstream asset reaches the script, and
    its output is connected to the subnet output.

    Args:
        parent: The LOP network to create the subnet inside.

    Returns:
        The created subnetwork node, ready to be turned into a digital asset.
    """
    subnet = parent.createNode("subnet", "procedural_lighting_rig")

    python_lop = subnet.createNode("pythonscript", "build_rig")
    python_lop.parm("python").set(_read_lop_script())

    # Wire the subnet input through the Python LOP to the subnet output so the
    # rig is authored as an overlay on top of the incoming asset stage.
    indirect_inputs = subnet.indirectInputs()
    if indirect_inputs:
        python_lop.setInput(0, indirect_inputs[0])

    output = subnet.node("output0")
    if output is not None:
        output.setInput(0, python_lop)

    subnet.layoutChildren()
    return subnet


def _build_python_module():
    """Return the PythonModule source attached to the HDA.

    The module provides ``recook(kwargs)``, the callback fired when the mood
    menu changes. It dirties the inner Python LOP so Solaris re-runs
    ``lighting_rig_lop.py`` and rebuilds the rig with the new mood.

    Returns:
        The PythonModule source as a string.
    """
    return (
        "\"\"\"Callbacks for the Procedural Studio Lighting Rig HDA.\"\"\"\n"
        "\n"
        "\n"
        "def recook(kwargs):\n"
        "    \"\"\"Force the inner Python LOP to recook after a parameter change.\"\"\"\n"
        "    node = kwargs['node']\n"
        "    inner = node.node('build_rig')\n"
        "    if inner is not None:\n"
        "        inner.cook(force=True)\n")


def build_lighting_hda(hda_file_path=None, install=True):
    """Build the lighting-rig subnetwork and save it as a digital asset.

    Args:
        hda_file_path: Where the ``.hda`` is written; when omitted it is placed
            in the user's home Houdini preferences ``otls`` directory.
        install: When true the new definition is installed into the running
            session so the asset is immediately usable.

    Returns:
        The created (now asset) node.
    """
    parent = hou.node("/stage")
    if parent is None:
        raise hou.OperationFailed("No /stage (Solaris) context was found.")

    subnet = _build_subnet(parent)

    if hda_file_path is None:
        otls_dir = os.path.join(hou.homeHoudiniDirectory(), "otls")
        if not os.path.isdir(otls_dir):
            os.makedirs(otls_dir)
        hda_file_path = os.path.join(otls_dir, "procedural_lighting_rig.hda")

    asset_node = subnet.createDigitalAsset(
        name="dev::procedural_lighting_rig::1.0",
        hda_file_name=hda_file_path,
        description="Procedural Studio Lighting Rig",
        min_num_inputs=1,
        max_num_inputs=1,
        ignore_external_references=True)

    definition = asset_node.type().definition()
    definition.setParmTemplateGroup(_build_parm_template_group())

    # Attach the callback PythonModule and flag it as Python so the menu's
    # hou.phm() call can resolve recook().
    definition.addSection("PythonModule", _build_python_module())
    definition.setExtraFileOption("PythonModule/IsPython", True)

    if install:
        hou.hda.installFile(hda_file_path)

    return asset_node


def main():
    """Build the HDA with default options and report where it was saved.

    Returns:
        The created asset node.
    """
    asset_node = build_lighting_hda()
    definition = asset_node.type().definition()
    print("Created HDA: {0}".format(definition.libraryFilePath()))
    return asset_node


if __name__ == "__main__":
    main()
