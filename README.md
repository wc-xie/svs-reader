# svs-reader

Universal SVS pathology slide channel & metadata extractor.

## Installation

```bash
pip install -e .
```

With OpenSlide support (optional, improves thumbnail extraction):

```bash
pip install -e ".[openslide]"
```

## Requirements

- Python 3.10+
- tifffile
- numpy
- Pillow

## Usage

### GUI

```bash
svs-reader-gui
# or
python -m svs_reader
```

### CLI

```bash
# Single slide — extract channels, metadata, thumbnail
svs-reader slide.svs

# Choose output dir, export as PNG, pyramid level 2
svs-reader slide.svs -o ./output/ --format png --level 2

# Export stacked OME-TIFF only
svs-reader slide.svs --ome-tiff --no-channels --no-thumbnail

# Batch process a folder
svs-reader ./slides/ --batch --recursive
```

### Python API

```python
from svs_reader import process_svs, export_ome_tiff, extract_metadata

# Full pipeline
result = process_svs("slide.svs", do_ome_tiff=True)

# Individual steps
meta = extract_metadata("slide.svs")
path = export_ome_tiff("slide.svs", "./output/", pyramid_level=0)
```

## Package Layout

```
svs_reader/
    __init__.py      public API re-exports
    extractor.py     backend: metadata, channel, OME-TIFF extraction
    gui.py           tkinter GUI
    __main__.py      python -m svs_reader  entry point
pyproject.toml
```
