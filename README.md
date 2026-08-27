# Runway Perspective Studio

An interactive editor for the runway/FOV projection, with a live preview and
matching SVG and PNG exports.

## Start the editor

```bash
python3 -m pip install -r requirements.txt
python3 fov.py
```

Dragging a slider updates the preview immediately. Use **Export SVG + PNG** to
choose an output filename; both files are written beside each other. PNG scale
only changes the raster export resolution. Key and edge widths are calculated
automatically from the footprint width, key count, key gap, and edge-width
multiplier. The multiplier slider covers 0×–2×; larger values can be entered by
clicking its displayed value.

The original command-line interface is still available by passing its positional
arguments. Run `python3 fov.py --help` for the full list.
