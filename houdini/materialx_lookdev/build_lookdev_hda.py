"""Build the *Procedural MaterialX Look-Dev* HDA from a Houdini Python shell.

Run this module inside Houdini (the Python Source Editor or ``hython``) to
construct, parameterise and save a self-contained Digital Asset. The asset is a
LOP subnetwork that:

#. authors a MaterialX material library scope by calling
   :mod:`materialx_builder` from a *Python LOP*, and
#. assigns those materials to incoming geometry by calling
   :mod:`material_assigner_lop` from a second *Python LOP*.

The subnet promotes a small set of spare parameters so a look-dev artist can
override the procedural result without diving into the network:

* ``edge_wear_amount`` -- global strength of the curvature/AO edge abrasion.
* ``worn_roughness`` -- roughness of the abraded "worn" appearance.
* ``base_material`` -- a menu choosing the fallback base material.
* ``use_occlusion`` -- toggle the wear driver between curvature and ambient
  occlusion.

The two Python LOPs reference the override parameters by promoting them up to
the subnet, so the whole asset is driven from one tidy parameter interface.

This script only uses the public ``hou`` API and is safe to read outside of
Houdini; nothing executes until :func:`main` is called.
"""

import hou  # pylint: disable=import-error


# Path of the material library scope authored by the builder Python LOP. Kept in
# one place so the builder and assigner LOPs agree on where materials live.
MATERIAL_LIB_PATH = "/ASSET/mtl"


def _builder_python_code():
    """Return the Python code body for the material-library *Python LOP*.

    The body imports :mod:`materialx_builder`, reads the promoted override
    parameters from the parent subnet, and authors the weathered material
    library onto the node's editable stage.

    :returns: a Python source string suitable for a Python LOP ``python`` parm.
    """
    return (
        "import materialx_builder\n"
        "\n"
        "node = hou.pwd()\n"
        "stage = node.editableStage()\n"
        "parent = node.parent()\n"
        "\n"
        "# Read the promoted look-dev controls from the enclosing subnet.\n"
        "edge_wear = parent.evalParm('edge_wear_amount')\n"
        "worn_rough = parent.evalParm('worn_roughness')\n"
        "use_occ = bool(parent.evalParm('use_occlusion'))\n"
        "\n"
        "materialx_builder.build_material_library(\n"
        "    stage,\n"
        "    library_path=%r,\n"
        "    weather=True,\n"
        "    edge_wear_amount=edge_wear,\n"
        "    worn_roughness=worn_rough,\n"
        "    use_occlusion=use_occ)\n"
        % MATERIAL_LIB_PATH
    )


def _assigner_python_code():
    """Return the Python code body for the material-binding *Python LOP*.

    :returns: a Python source string suitable for a Python LOP ``python`` parm.
    """
    return (
        "import material_assigner_lop\n"
        "\n"
        "node = hou.pwd()\n"
        "parent = node.parent()\n"
        "stage = node.editableStage()\n"
        "\n"
        "material_assigner_lop.bind_materials(\n"
        "    stage,\n"
        "    material_lib_path=%r,\n"
        "    default_material=parent.evalParm('base_material'))\n"
        % MATERIAL_LIB_PATH
    )


def _build_parm_template_group():
    """Build the spare-parameter interface for the look-dev subnet.

    :returns: a populated :class:`hou.ParmTemplateGroup`.
    """
    group = hou.ParmTemplateGroup()

    # A menu of the base materials authored by the library builder. The first
    # value is the token stored on the parm, the second the friendly label.
    base_material = hou.MenuParmTemplate(
        "base_material",
        "Default Base Material",
        menu_items=("plastic", "brushed_metal", "chrome"),
        menu_labels=("Plastic", "Brushed Metal", "Chrome"),
        default_value=0,
        help="Fallback material when a prim matches no naming rule or primvar.")
    group.append(base_material)

    # Global edge-wear strength, clamped to a sensible 0..1 range.
    edge_wear = hou.FloatParmTemplate(
        "edge_wear_amount",
        "Edge Wear Amount",
        1,
        default_value=(0.5,),
        min=0.0,
        max=1.0,
        min_is_strict=True,
        max_is_strict=True,
        help="Strength of the curvature/AO driven edge abrasion mask.")
    group.append(edge_wear)

    # Roughness of the worn appearance blended over the base.
    worn_roughness = hou.FloatParmTemplate(
        "worn_roughness",
        "Worn Roughness",
        1,
        default_value=(0.85,),
        min=0.0,
        max=1.0,
        min_is_strict=True,
        max_is_strict=True,
        help="specular_roughness of the abraded worn material.")
    group.append(worn_roughness)

    # Toggle the wear driver between curvature (off) and ambient occlusion (on).
    use_occlusion = hou.ToggleParmTemplate(
        "use_occlusion",
        "Drive Wear From Ambient Occlusion",
        default_value=False,
        help="When on, drive the wear mask from ND_ambientocclusion instead of "
             "the curvature primvar.")
    group.append(use_occlusion)

    return group


def _create_python_lop(subnet, name, label, code):
    """Create and configure a Python LOP child node.

    :param subnet: the parent :class:`hou.Node` (the look-dev subnet).
    :param name: the internal node name.
    :param label: a human-readable comment placed on the node.
    :param code: the Python source assigned to the node's ``python`` parm.
    :returns: the created :class:`hou.Node`.
    """
    lop = subnet.createNode("pythonscript", name)
    lop.parm("python").set(code)
    lop.setComment(label)
    lop.setGenericFlag(hou.nodeFlag.DisplayComment, True)
    return lop


def build_lookdev_subnet(parent=None):
    """Build the look-dev LOP subnet and wire its Python LOPs together.

    :param parent: the parent network; defaults to the ``/stage`` LOP context.
    :returns: the created subnet :class:`hou.Node`.
    """
    if parent is None:
        parent = hou.node("/stage")

    subnet = parent.createNode("subnet", "materialx_lookdev")

    # Builder LOP authors the material library; the assigner LOP binds it to the
    # geometry flowing in from the subnet input.
    builder = _create_python_lop(
        subnet, "build_material_library", "Author MaterialX library",
        _builder_python_code())
    assigner = _create_python_lop(
        subnet, "assign_materials", "Bind materials to geometry",
        _assigner_python_code())

    # Wire: subnet input -> assigner -> builder is order-independent because both
    # only edit the shared stage, but we chain them so the library exists before
    # the assignment cooks. The builder feeds the assigner.
    subnet_inputs = subnet.indirectInputs()
    if subnet_inputs:
        builder.setInput(0, subnet_inputs[0])
    assigner.setInput(0, builder)
    assigner.setGenericFlag(hou.nodeFlag.Display, True)
    assigner.setGenericFlag(hou.nodeFlag.Render, True)

    subnet.layoutChildren()

    # Promote the override interface onto the subnet.
    subnet.setParmTemplateGroup(_build_parm_template_group())
    return subnet


def build_lookdev_hda(subnet=None, hda_name="materialx_lookdev",
                      label="Procedural MaterialX Look-Dev",
                      hda_file="materialx_lookdev.hda"):
    """Turn a look-dev subnet into a saved Houdini Digital Asset.

    :param subnet: an existing subnet from :func:`build_lookdev_subnet`; one is
        created when ``None``.
    :param hda_name: the operator type name for the new asset.
    :param label: the friendly label shown in the tab menu.
    :param hda_file: destination ``.hda`` file path.
    :returns: the resulting asset :class:`hou.Node` (the subnet converted in
        place to an instance of the new asset type).
    """
    if subnet is None:
        subnet = build_lookdev_subnet()

    # createDigitalAsset converts the subnet in place into an instance of a newly
    # registered asset definition and writes the definition to disk.
    asset_node = subnet.createDigitalAsset(
        name=hda_name,
        hda_file_name=hda_file,
        description=label,
        min_num_inputs=1,
        max_num_inputs=1)

    # Persist the promoted parameter interface into the saved definition so it
    # travels with the asset.
    definition = asset_node.type().definition()
    definition.setParmTemplateGroup(_build_parm_template_group())
    return asset_node


def main():
    """Build the subnet and save the HDA, printing where it landed."""
    asset = build_lookdev_hda()
    print("Created look-dev HDA: %s (type %s)"
          % (asset.path(), asset.type().name()))


if __name__ == "__main__":
    main()
