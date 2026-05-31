"""Programmatically build the USD Product Configurator HDA.

Run this from Houdini's Python shell (Windows > Python Shell). It builds a LOP
subnetwork containing a Python LOP that loads ``configurator_lop.py``, exposes a
clean parameter interface (a base folder path, one menu per variant set, a
"load payloads" toggle and a "Configure Asset" button), and finally promotes the
subnetwork to a Houdini Digital Asset on disk with
``subnet.createDigitalAsset(...)``.

The resulting HDA can be dropped into any ``/stage`` (Solaris) context. Point
its *Base Folder* parameter at a folder of components and the asset authors a
fully variant-driven product prim, ready to be exploded into every combination
by the PDG matrix in ``pdg_variant_matrix.py``.
"""

import os
# pylint: disable=import-error
import hou
# pylint: enable=import-error


# Variant sets the configurator understands. These mirror the categories in
# configurator_lop.py and become menu parameters on the HDA.
VARIANT_SETS = ("soles", "straps", "uppers", "buttons", "materials")


def _read_lop_script():
    """Return the source of ``configurator_lop.py`` next to this file.

    The contents are embedded into the Python LOP's ``python`` parm so the
    finished HDA is self-contained and does not depend on the script staying on
    disk after the asset is built.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    script_path = os.path.join(here, "configurator_lop.py")
    with open(script_path, "r", encoding="utf-8") as handle:
        return handle.read()


def _build_parm_template_group():
    """Return a :class:`hou.ParmTemplateGroup` describing the HDA interface.

    The interface contains the base folder, a product prim path, a load toggle,
    one menu parameter per variant set, and a callback button that forces the
    Python LOP to recook.
    """
    group = hou.ParmTemplateGroup()

    group.append(hou.StringParmTemplate(
        "base_folder", "Base Folder", 1,
        string_type=hou.stringParmType.FileReference,
        file_type=hou.fileType.Directory,
        help="Folder containing soles/, straps/, uppers/, textures/ ..."))

    group.append(hou.StringParmTemplate(
        "product_path", "Product Prim Path", 1,
        default_value=("/Product",),
        help="Path of the product prim the variant sets are authored on."))

    group.append(hou.ToggleParmTemplate(
        "load_payloads", "Load Active Payloads", default_value=True,
        help="Compose the payload geometry of the currently selected variants."))

    # One string-menu parameter per variant set. The menu is populated lazily
    # from the authored variant names so artists pick from valid options only.
    for vset in VARIANT_SETS:
        label = vset.capitalize()
        menu_script = (
            "node = kwargs['node']\n"
            "stage = node.node('configure').editableStage() "
            "if node.node('configure') else None\n"
            "names = []\n"
            "if stage is not None:\n"
            "    prim = stage.GetPrimAtPath(node.evalParm('product_path') or '/Product')\n"
            "    if prim and prim.IsValid():\n"
            "        vsets = prim.GetVariantSets()\n"
            "        if '{0}' in vsets.GetNames():\n"
            "            names = list(vsets.GetVariantSet('{0}').GetVariantNames())\n"
            "result = []\n"
            "for entry in sorted(names):\n"
            "    result.extend([entry, entry])\n"
            "return result\n").format(vset)
        group.append(hou.MenuParmTemplate(
            "var_" + vset, label, tuple(), tuple(),
            item_generator_script=menu_script,
            item_generator_script_language=hou.scriptLanguage.Python,
            help="Active variant for the '{0}' variant set.".format(vset)))

    # A button that nudges the Python LOP into recooking after the artist
    # changes the base folder or selections.
    group.append(hou.ButtonParmTemplate(
        "configure", "Configure Asset",
        script_callback="hou.phm().configure(kwargs)",
        script_callback_language=hou.scriptLanguage.Python,
        help="Rescan the base folder and re-author the variant sets."))

    return group


def _build_subnet(parent):
    """Create the LOP subnetwork and its inner Python LOP node.

    ``parent`` is the ``/stage`` node (or any LOP network). Returns the created
    subnetwork node ready to be turned into a digital asset.
    """
    subnet = parent.createNode("subnet", "product_configurator")

    python_lop = subnet.createNode("pythonscript", "configure")
    python_lop.parm("python").set(_read_lop_script())

    # Expose the inner output so the subnet has a usable LOP output.
    output = subnet.node("output0")
    if output is not None:
        output.setInput(0, python_lop)

    subnet.layoutChildren()
    return subnet


def _build_python_module():
    """Return the PythonModule source attached to the HDA.

    The module provides ``configure(kwargs)``, the callback fired by the
    "Configure Asset" button. It simply dirties the inner Python LOP so Solaris
    recooks it and re-runs ``configurator_lop.py``.
    """
    return (
        "\"\"\"Callbacks for the USD Product Configurator HDA.\"\"\"\n"
        "\n"
        "\n"
        "def configure(kwargs):\n"
        "    \"\"\"Force the inner Python LOP to recook.\"\"\"\n"
        "    node = kwargs['node']\n"
        "    inner = node.node('configure')\n"
        "    if inner is not None:\n"
        "        inner.cook(force=True)\n")


def build_configurator_hda(hda_file_path=None, install=True):
    """Build the configurator subnetwork and save it as a digital asset.

    ``hda_file_path`` is where the ``.hda`` is written; when omitted it is
    placed in the user's home Houdini preferences ``otls`` directory. When
    ``install`` is true the new definition is installed into the running
    session. Returns the created (now asset) node.
    """
    parent = hou.node("/stage")
    if parent is None:
        raise hou.OperationFailed("No /stage (Solaris) context was found.")

    subnet = _build_subnet(parent)

    if hda_file_path is None:
        otls_dir = os.path.join(hou.homeHoudiniDirectory(), "otls")
        if not os.path.isdir(otls_dir):
            os.makedirs(otls_dir)
        hda_file_path = os.path.join(otls_dir, "product_configurator.hda")

    asset_node = subnet.createDigitalAsset(
        name="dev::product_configurator::1.0",
        hda_file_name=hda_file_path,
        description="USD Product Configurator",
        min_num_inputs=0,
        ignore_external_references=True)

    definition = asset_node.type().definition()
    definition.setParmTemplateGroup(_build_parm_template_group())

    # Attach the callback PythonModule and flag it as Python so the button's
    # hou.phm() call can resolve configure().
    definition.addSection("PythonModule", _build_python_module())
    definition.setExtraFileOption("PythonModule/IsPython", True)

    if install:
        hou.hda.installFile(hda_file_path)

    return asset_node


def main():
    """Build the HDA with default options and report where it was saved."""
    asset_node = build_configurator_hda()
    definition = asset_node.type().definition()
    print("Created HDA: {0}".format(definition.libraryFilePath()))
    return asset_node


if __name__ == "__main__":
    main()
