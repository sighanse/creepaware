"""All that touches KiCad's Python module, pcbnew: no other module of the package may import it (test_kicad_layer.py).

- shapes.py: areas, such as the copper of a net, and what is measured and worked out with them.
- convert.py: those as the areas the rest of the package works with (areas.py), and back.
- board.py: what is on a board: parts, pads, tracks, vias, zones, drawings, the outline.
- writer.py: what is added to one, and new boards.

The rest of the package gets a board as a handle it only passes on, and never calls anything of it.
"""
