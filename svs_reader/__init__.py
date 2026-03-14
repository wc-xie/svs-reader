"""
svs_reader
==========
Universal SVS pathology slide channel & metadata extractor.

Quick start
-----------
    from svs_reader import process_svs, export_ome_tiff

    # Extract all channels + metadata for a single slide
    result = process_svs("slide.svs")

    # Export stacked OME-TIFF only
    export_ome_tiff("slide.svs", "./output/", pyramid_level=0)

Command-line (CLI)
------------------
    svs-reader slide.svs
    svs-reader slide.svs --ome-tiff --level 2
    svs-reader ./slides/ --batch --format png

GUI
---
    svs-reader-gui
    python -m svs_reader
"""

from svs_reader.extractor import (
    # Pipeline
    process_svs,
    process_directory,
    # Individual steps
    extract_metadata,
    extract_channels,
    extract_thumbnail,
    export_ome_tiff,
    # Metadata helpers
    parse_aperio_description,
    get_channels_from_metadata_json,
    parse_ome_xml,
    get_channel_info_from_ome,
)

__all__ = [
    "process_svs",
    "process_directory",
    "extract_metadata",
    "extract_channels",
    "extract_thumbnail",
    "export_ome_tiff",
    "parse_aperio_description",
    "get_channels_from_metadata_json",
    "parse_ome_xml",
    "get_channel_info_from_ome",
]

__version__ = "0.1.0"
