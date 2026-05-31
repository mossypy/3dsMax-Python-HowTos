# Houdini Procedural Pipeline How Tos

### Practical Python, USD, Solaris, MaterialX and PDG examples for Houdini

This directory contains a set of self-contained, portfolio-grade examples that
demonstrate modern procedural-pipeline techniques in [SideFX Houdini](https://www.sidefx.com/).
Each example is built around USD / Solaris (LOPs), Python, MaterialX, Karma and
PDG (TOPs) and is packaged the same way as the rest of this repository: a
documented `README.md`, a `LICENSE`, and well-commented Python source.

Unlike the 3ds Max samples in this repo, the Houdini Python modules import the
`hou`, `pxr` (USD), `pdg` and `OpenImageIO` APIs, which are only available
inside a Houdini Python environment. The modules are therefore written to be
dropped into a Python LOP / Python Processor node, or run from the Houdini
Python shell to programmatically author the Houdini Digital Asset (HDA). Because
those APIs are not importable outside Houdini, the modules guard their imports
with `# pylint: disable=import-error`, mirroring how the 3ds Max samples treat
`pymxs`.

## The examples

### 1. Automated USD Product Configurator (Solaris & PDG)

An HDA in Solaris that reads a folder of geometry components and texture sets and
builds a fully customizable product (a high-end shoe, a watch, a tech product)
out of USD variant sets. A PDG network then expands the full Cartesian matrix of
combinations and writes out one USD file or rendered frame per variation.

Proves: USD variant architecture, asset variation at scale, and a procedural
assembly pipeline driven entirely from Python.

[Open the how-to](usd_product_configurator/README.md)

### 2. Python-Driven Procedural Studio Lighting Rig (Solaris & Python)

A procedural studio lighting tool that adapts itself to whatever asset is dropped
into the scene. A Python LOP computes the asset's bounding box and builds a
classic 3-point rig (Key, Fill, Rim) whose distance, intensity and aim scale with
the asset, with an exposed UI to spin the key light and cycle lighting moods
("Moody", "High-Key Commercial", "Dramatic").

Proves: bridging creative lighting aesthetics with Python automation that saves
other artists hours of manual setup.

[Open the how-to](procedural_lighting_rig/README.md)

### 3. Procedural MaterialX Look-Dev & Weathering Pipeline

A renderer-agnostic Look-Dev template that procedurally maps textures and adds
smart wear and tear from geometry attributes. Base materials are assigned by
naming convention or USD primvars, and a curvature / ambient-occlusion network
built entirely in MaterialX drives edge abrasion so it evaluates in Karma or any
USD-compliant renderer, with exposed parameters for manual overrides.

Proves: mastery of modern Look-Dev standards (MaterialX / USD) and
production-scale, procedural shading logic.

[Open the how-to](materialx_lookdev/README.md)

### 4. Automated Slap-Comp & Quality Control Pipeline (Karma & COPs/PDG)

An end-to-end pipeline that renders assets through Karma with the essential AOVs
(Cryptomatte, Diffuse, Reflection, Depth) and feeds them into a compositing
template (a COPs network or a Python-generated Nuke script) that overlays a
background, applies a color-grade LUT and burns in metadata. A PDG QC step flags
renders with missing frames or clipped pixels.

Proves: full pipeline vision, from USD scene assembly to a final, composited
deliverable ready for client review.

[Open the how-to](slapcomp_qc/README.md)
