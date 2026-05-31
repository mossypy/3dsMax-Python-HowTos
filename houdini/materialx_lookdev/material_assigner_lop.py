"""Bind procedural look-dev materials to geometry inside a Python LOP.

This module is designed to run inside a Houdini *Python LOP*, where the globals
``hou`` and ``node`` are available and ``node.editableStage()`` returns the
:class:`Usd.Stage` the node is editing. It walks every renderable geometry prim
(``UsdGeom.Gprim``) on the stage and binds one of the base look-dev materials
authored by :mod:`materialx_builder`.

The base material is chosen per prim using two complementary strategies:

* A string primvar ``primvars:lookdev:material`` whose value names a material in
  the library (for example ``chrome``). This is the explicit, data-driven path
  and always wins when present.
* A naming convention on the prim path. If the path contains ``chrome``,
  ``metal`` or ``plastic`` (case-insensitive) the corresponding material is
  used. This lets an unprepared asset light up with sensible materials with no
  extra authoring.

Binding is done with :class:`UsdShade.MaterialBindingAPI`, the canonical USD
mechanism, so the result is portable to Karma or any USD-compliant renderer.

The Python LOP node may expose spare parameters that override behaviour at cook
time; :func:`bind_materials` reads them through :func:`_read_node_parms` when a
``node`` is supplied.
"""

from pxr import Usd, UsdGeom, UsdShade, Sdf  # pylint: disable=import-error
import hou  # pylint: disable=import-error

# Primvar consulted for an explicit per-prim material assignment.
MATERIAL_PRIMVAR = "primvars:lookdev:material"

# Ordered keyword table mapping a substring found in a prim path to a material
# name in the library. Order matters: ``chrome`` is checked before ``metal`` so
# a prim named ``chrome_trim`` does not fall through to the generic metal.
NAMING_RULES = (
    ("chrome", "chrome"),
    ("brushed", "brushed_metal"),
    ("metal", "brushed_metal"),
    ("plastic", "plastic"),
)

# Material used when neither a primvar nor the naming convention matches.
DEFAULT_MATERIAL = "plastic"


def _read_string_primvar(prim, primvar_name):
    """Return the value of a string primvar on ``prim`` or ``None``.

    :param prim: the :class:`Usd.Prim` to inspect.
    :param primvar_name: the fully namespaced primvar name to read.
    :returns: the string value, or ``None`` when the primvar is absent or unset.
    """
    api = UsdGeom.PrimvarsAPI(prim)
    primvar = api.GetPrimvar(primvar_name)
    if not primvar or not primvar.HasValue():
        return None
    value = primvar.Get()
    return str(value) if value is not None else None


def classify_prim(prim, default_material=DEFAULT_MATERIAL):
    """Decide which base material a geometry prim should receive.

    The explicit primvar assignment is preferred; if it is missing the prim path
    is matched against :data:`NAMING_RULES`; failing both the
    ``default_material`` is returned.

    :param prim: the :class:`Usd.Prim` to classify.
    :param default_material: material name used when nothing matches.
    :returns: a material name (a key understood by the material library).
    """
    # 1. Explicit data-driven assignment via a primvar.
    explicit = _read_string_primvar(prim, MATERIAL_PRIMVAR)
    if explicit:
        return explicit.strip()

    # 2. Naming convention on the prim path.
    path_text = prim.GetPath().pathString.lower()
    for keyword, material_name in NAMING_RULES:
        if keyword in path_text:
            return material_name

    # 3. Fallback.
    return default_material


def _iter_gprims(stage):
    """Yield every imageable geometry prim on ``stage``.

    Only concrete, defined :class:`UsdGeom.Gprim` prims are considered; scopes,
    xforms and abstract prims are skipped because they carry no surface to shade.

    :param stage: the :class:`Usd.Stage` to traverse.
    :yields: each :class:`Usd.Prim` that is a ``UsdGeom.Gprim``.
    """
    for prim in stage.Traverse():
        if prim.IsA(UsdGeom.Gprim):
            yield prim


def _collect_library_materials(stage, material_lib_path):
    """Build a name to :class:`UsdShade.Material` lookup for a library scope.

    :param stage: the :class:`Usd.Stage` holding the materials.
    :param material_lib_path: the scope path that contains the materials.
    :returns: a dict mapping material prim name to :class:`UsdShade.Material`.
    """
    materials = {}
    library_prim = stage.GetPrimAtPath(Sdf.Path(material_lib_path))
    if not library_prim or not library_prim.IsValid():
        return materials
    for child in library_prim.GetChildren():
        if child.IsA(UsdShade.Material):
            materials[child.GetName()] = UsdShade.Material(child)
    return materials


def _read_node_parms(node):
    """Read override parameters from the host Python LOP node.

    Missing parameters fall back to module defaults so the function also works on
    a bare node with no spare parms authored yet.

    :param node: the host :class:`hou.Node`, or ``None`` when running headless.
    :returns: a dict with ``material_lib_path`` and ``default_material`` keys.
    """
    parms = {
        "material_lib_path": "/ASSET/mtl",
        "default_material": DEFAULT_MATERIAL,
    }
    if node is None:
        return parms
    if node.parm("material_lib_path") is not None:
        parms["material_lib_path"] = node.evalParm("material_lib_path")
    if node.parm("default_material") is not None:
        parms["default_material"] = node.evalParm("default_material")
    return parms


def bind_materials(stage, material_lib_path="/ASSET/mtl",
                   default_material=DEFAULT_MATERIAL):
    """Bind a library material to every geometry prim on ``stage``.

    For each :class:`UsdGeom.Gprim` the desired material name is resolved with
    :func:`classify_prim`, looked up in the library scope, and bound with
    :class:`UsdShade.MaterialBindingAPI`. Prims whose resolved material is not
    present in the library are skipped and reported in the return value so the
    caller can surface a warning.

    :param stage: the :class:`Usd.Stage` to author bindings on.
    :param material_lib_path: scope path containing the library materials.
    :param default_material: material name used when a prim matches nothing.
    :returns: a dict mapping each bound prim path to its material name; unbound
        prims are recorded under the ``"_unresolved"`` key as a list.
    """
    library = _collect_library_materials(stage, material_lib_path)
    bindings = {}
    unresolved = []

    for prim in _iter_gprims(stage):
        material_name = classify_prim(prim, default_material)
        material = library.get(material_name)
        if material is None:
            unresolved.append((prim.GetPath().pathString, material_name))
            continue
        # Apply the binding API and bind. Applying the API schema first keeps the
        # prim composition explicit and round-trips cleanly through layers.
        binding_api = UsdShade.MaterialBindingAPI.Apply(prim)
        binding_api.Bind(material)
        bindings[prim.GetPath().pathString] = material_name

    if unresolved:
        bindings["_unresolved"] = unresolved
    return bindings


def run(node):
    """Entry point invoked from the Python LOP code parameter.

    A Python LOP body typically reads::

        import material_assigner_lop
        material_assigner_lop.run(hou.pwd())

    :param node: the host :class:`hou.Node` (``hou.pwd()`` inside a Python LOP).
    :returns: the binding report from :func:`bind_materials`.
    """
    stage = node.editableStage()
    parms = _read_node_parms(node)
    report = bind_materials(
        stage,
        material_lib_path=parms["material_lib_path"],
        default_material=parms["default_material"])

    unresolved = report.get("_unresolved")
    if unresolved:
        names = ", ".join("%s->%s" % entry for entry in unresolved)
        node.addWarning("Unresolved material bindings: %s" % names)
    return report


# When this script is pasted directly into a Python LOP without wrapping it in a
# module import, ``hou.pwd()`` provides the current node. The guard keeps module
# import side-effect free for unit testing.
if __name__ == "__main__":
    run(hou.pwd())
