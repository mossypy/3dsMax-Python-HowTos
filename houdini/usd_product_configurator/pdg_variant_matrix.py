"""PDG/TOPs driver that explodes the configurator into a combination matrix.

This module has two complementary halves.

1. A ``hou``-based builder, :func:`build_variant_matrix_top_network`, that
   constructs a TOP (PDG) network in ``/tasks``. The network is made of a
   *Python Processor* that generates one work item per product combination,
   feeding a *ROP Fetch* that drives a USD ROP (or a Karma render ROP). Every
   work item carries the variant selections as string attributes, so a single
   cook writes (or renders) the whole Cartesian product of variants.

2. A self-contained PDG script body, :data:`GENERATE_ITEMS_SCRIPT`, that runs
   inside the Python Processor's *Generate Items* callback. It uses the ``pdg``
   module to build the Cartesian product of the variant selections and to emit
   one work item per combination via ``item_holder.addWorkItem()`` and
   ``item.setStringAttrib(...)``.

The cook flow is intentionally simple:

    Generate Items  ->  one work item per combination (variant attribs set)
    ROP Fetch       ->  per item, override the configurator's variant menus
                        from the item attributes, then cook the USD ROP, which
                        writes ``<product>__<combo>.usd`` (or a rendered frame).

The per-item overrides are wired with channel references / pre-render scripts
on the ROP, described in :func:`build_variant_matrix_top_network`.

Outside Houdini the ``hou`` and ``pdg`` imports do not resolve, so they are
guarded with ``# pylint: disable=import-error``.
"""

import itertools
# pylint: disable=import-error
import hou
# pylint: enable=import-error


# The variant sets the matrix iterates over. These mirror the variant sets
# authored by ``configurator_lop.py`` and exposed as ``var_<name>`` menu
# parameters on the configurator HDA.
MATRIX_VARIANT_SETS = ("soles", "straps", "uppers", "materials")


# ---------------------------------------------------------------------------
# Generate Items script body (runs inside the Python Processor TOP).
# ---------------------------------------------------------------------------
# This string is set verbatim on the Python Processor's "Generate Items"
# parameter. Inside that callback PDG injects ``item_holder`` (a
# ``pdg.WorkItemHolder``), ``upstream_items`` and ``self`` (the
# ``pdg.PyNode``). We read the available variant names from spare string
# parameters on the TOP node, then author one work item per combination.
GENERATE_ITEMS_SCRIPT = r'''
"""Generate one PDG work item per product variant combination.

PDG injects these names into this callback:
    * ``item_holder``   - pdg.WorkItemHolder, the sink for new work items.
    * ``upstream_items`` - list of pdg.WorkItem feeding this node (unused here,
      this is a generator / partitioner with no meaningful input).
    * ``self``          - the pdg.PyNode wrapping this Python Processor.

The candidate variant names for each variant set are read from multi-line
string parameters on the node, named ``opts_<vset>`` (one variant name per
line). Empty sets contribute a single empty selection so the product still
cooks.
"""
import itertools

import pdg  # pylint: disable=import-error


# Keep in sync with MATRIX_VARIANT_SETS in pdg_variant_matrix.py.
VSETS = ("soles", "straps", "uppers", "materials")


def _options_for(node, vset):
    """Return the list of candidate variant names for ``vset``.

    Reads the ``opts_<vset>`` string parameter (one variant per line) and
    returns its non-empty lines. A set with no options yields ``[""]`` so it
    contributes a neutral factor to the Cartesian product instead of collapsing
    it to nothing.
    """
    raw = node.parameter("opts_%s" % vset)
    lines = []
    if raw is not None:
        for line in raw.evaluateString().splitlines():
            stripped = line.strip()
            if stripped:
                lines.append(stripped)
    return lines if lines else [""]


def _combo_label(selection):
    """Return a filesystem-safe label for one ``{vset: variant}`` selection."""
    parts = [selection[vset] for vset in VSETS if selection.get(vset)]
    return "_".join(parts) if parts else "default"


# Build the Cartesian product of every variant set's options.
node = self.topNode()  # noqa: F821  pylint: disable=undefined-variable
factors = [_options_for(node, vset) for vset in VSETS]

index = 0
for combo in itertools.product(*factors):
    selection = dict(zip(VSETS, combo))

    item = item_holder.addWorkItem()  # noqa: F821  pylint: disable=undefined-variable
    item.setStringAttrib("combo", _combo_label(selection))
    item.setIntAttrib("combo_index", index)

    # Stash each selection so the downstream ROP can override the configurator's
    # variant menu parameters per work item.
    for vset in VSETS:
        item.setStringAttrib("var_%s" % vset, selection.get(vset, ""))

    index += 1
'''


def variant_combinations(options_by_set):
    """Return the Cartesian product of variant selections as dictionaries.

    ``options_by_set`` maps a variant set name to a list of candidate variant
    names, for example::

        {"soles": ["rubber", "leather"], "materials": ["red", "blue"]}

    The result is a list of ``{variant_set: variant_name}`` dictionaries, one
    per combination. Sets with an empty option list contribute a single empty
    selection so they never collapse the product to zero rows. This mirrors the
    logic in :data:`GENERATE_ITEMS_SCRIPT` and is handy for unit testing the
    matrix outside Houdini.
    """
    names = [vset for vset in MATRIX_VARIANT_SETS if vset in options_by_set]
    factors = [options_by_set[name] or [""] for name in names]
    combos = []
    for combo in itertools.product(*factors):
        combos.append(dict(zip(names, combo)))
    return combos


def _pre_render_script():
    """Return the ROP pre-render script that applies a work item's variants.

    PDG cooks the ROP Fetch once per work item. Before each render this script
    runs in the ROP's *pre-render* callback, copies the ``var_<set>`` string
    attributes off the active work item onto the configurator HDA's matching
    menu parameters, and rewrites the output path so every combination lands in
    its own file. ``pdg.workItem()`` returns the work item currently being
    cooked.
    """
    return (
        "import pdg  # pylint: disable=import-error\n"
        "work_item = pdg.workItem()\n"
        "configurator = hou.node('/stage/product_configurator1')\n"
        "if configurator is not None:\n"
        "    for vset in ('soles', 'straps', 'uppers', 'materials'):\n"
        "        value = work_item.stringAttribValue('var_%s' % vset)\n"
        "        parm = configurator.parm('var_%s' % vset)\n"
        "        if parm is not None and value:\n"
        "            parm.set(value)\n"
        "combo = work_item.stringAttribValue('combo')\n"
        "rop = hou.pwd()\n"
        "out = rop.parm('lopoutput')\n"
        "if out is not None:\n"
        "    out.set('$HIP/usd_out/product__%s.usd' % combo)\n")


def build_variant_matrix_top_network(options_by_set, tasks_path="/tasks"):
    """Build the TOP network that writes one USD file per variant combination.

    ``options_by_set`` maps each variant set to the list of variant names the
    matrix should iterate over (the same shape accepted by
    :func:`variant_combinations`). ``tasks_path`` is the parent ``/tasks``
    context. The function returns the created TOP network node.

    The network contains:

        * a ``topnet`` to hold the graph,
        * a ``pythonprocessor`` carrying :data:`GENERATE_ITEMS_SCRIPT` plus one
          ``opts_<set>`` string parameter per variant set, and
        * a ``ropfetch`` pointing at a USD ROP whose pre-render script applies
          each work item's variants (see :func:`_pre_render_script`).
    """
    tasks = hou.node(tasks_path)
    if tasks is None:
        raise hou.OperationFailed("No %s context was found." % tasks_path)

    topnet = tasks.createNode("topnet", "variant_matrix")

    generator = topnet.createNode("pythonprocessor", "generate_combinations")
    generator.parm("generate").set(GENERATE_ITEMS_SCRIPT)

    # Add one multi-line string parameter per variant set holding the candidate
    # variant names (one per line). The Generate Items script reads these.
    group = generator.parmTemplateGroup()
    for vset in MATRIX_VARIANT_SETS:
        options = options_by_set.get(vset, [])
        template = hou.StringParmTemplate(
            "opts_%s" % vset, "Options %s" % vset.capitalize(), 1,
            default_value=("\n".join(options),),
            string_type=hou.stringParmType.Regular)
        template.setTags({"editor": "1", "editorlines": "4-10"})
        group.append(template)
    generator.setParmTemplateGroup(group)

    # The ROP Fetch drives a USD ROP per work item. Building/wiring that ROP is
    # left to the scene (it lives in /stage next to the configurator); here we
    # only point the fetch at it and attach the per-item pre-render override.
    rop_fetch = topnet.createNode("ropfetch", "write_usd")
    rop_fetch.setInput(0, generator)
    if rop_fetch.parm("roppath") is not None:
        rop_fetch.parm("roppath").set("/stage/usd_rop")
    if rop_fetch.parm("prerender") is not None:
        rop_fetch.parm("prerender").set(_pre_render_script())
        rop_fetch.parm("lprerender").set("python")

    topnet.layoutChildren()
    return topnet


def main():
    """Build the variant matrix TOP network with a small demo selection.

    Replace the option lists with the variant names authored by your
    configurator (read them off the HDA's ``var_<set>`` menus). Running this in
    Houdini's Python shell creates ``/tasks/variant_matrix``; cook its display
    node to write every combination.
    """
    demo_options = {
        "soles": ["rubber", "leather"],
        "straps": ["classic", "sport"],
        "uppers": ["mesh"],
        "materials": ["red", "blue", "tan"],
    }
    topnet = build_variant_matrix_top_network(demo_options)
    print("Created TOP network: %s" % topnet.path())
    print("Combinations: %d" % len(variant_combinations(demo_options)))
    return topnet


if __name__ == "__main__":
    main()
