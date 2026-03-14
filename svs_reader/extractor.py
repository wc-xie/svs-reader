#!/usr/bin/env python3
"""
svs_reader.extractor
====================
Universal SVS Pathology Slide Channel & Metadata Extractor.

Supports:
  - Aperio SVS (brightfield RGB and multi-channel fluorescence IF)
  - Embedded OME-XML, Aperio key=value tags, and raw TIFF tags
  - Pyramid level selection (full-res to thumbnail)
  - Individual channel export as TIFF / PNG / JPEG
  - Stacked OME-TIFF export with channel names and pixel-size metadata
  - Batch processing of entire directories

Requirements:
  pip install tifffile numpy Pillow

Optional (enhances thumbnail extraction):
  pip install openslide-python
"""

import os
import sys
import json
import argparse
import traceback
import numpy as np
from pathlib import Path
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------------------
# Optional dependency guards
# ---------------------------------------------------------------------------

try:
    import tifffile
    HAS_TIFFFILE = True
except ImportError:
    HAS_TIFFFILE = False
    print("WARNING: tifffile not found.  pip install tifffile")

try:
    import openslide
    HAS_OPENSLIDE = True
except ImportError:
    HAS_OPENSLIDE = False

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False
    print("WARNING: Pillow not found.  pip install Pillow")

# ---------------------------------------------------------------------------
# Metadata helpers
# ---------------------------------------------------------------------------

def _safe_tag_value(tag):
    """Return a JSON-serialisable representation of a tifffile Tag value."""
    try:
        val = tag.value
    except Exception:
        return "<unreadable>"

    if isinstance(val, bytes):
        return f"<bytes len={len(val)}>" if len(val) > 256 else val.hex()
    if isinstance(val, (list, tuple)) and len(val) > 64:
        return list(val[:64]) + [f"… ({len(val)} total)"]
    return val


def parse_aperio_description(description: str) -> dict:
    """
    Parse the Aperio ImageDescription tag.

    Format:  "Aperio Image Library ...\\r\\n...|Key=Value|Key=Value|..."
    The first pipe-delimited segment is free-text; the rest are key=value pairs.
    METADATA_JSON values are auto-decoded from JSON if present.
    """
    if not description:
        return {}
    meta = {}
    parts = description.split("|")
    for i, part in enumerate(parts):
        part = part.strip()
        if "=" in part:
            key, _, val = part.partition("=")
            key = key.strip()
            val = val.strip()
            if val.startswith("{") or val.startswith("["):
                try:
                    val = json.loads(val)
                except (json.JSONDecodeError, ValueError):
                    pass
            meta[key] = val
        elif part:
            meta[f"_segment_{i}"] = part.replace("\r\n", " ").replace("\n", " ")
    return meta


def get_channels_from_metadata_json(aperio_meta: dict) -> list:
    """
    Extract per-channel descriptors from the METADATA_JSON block that
    LG-FS80 / Aperio-compatible fluorescence scanners embed in the
    Aperio ImageDescription.

    Returns a list of dicts, one per fluorescence filter channel.
    Each dict keys: index, name, pseudo_color_hex, exposure_ms,
                    excitation_intensity, bit_depth.
    """
    channels = []
    mj = aperio_meta.get("METADATA_JSON", {})
    if not isinstance(mj, dict):
        return channels
    fp = mj.get("Fluorescence_parameters", {})
    if not fp:
        return channels
    filters = fp.get("Filter_params", [])
    if not isinstance(filters, list):
        return channels
    for f in filters:
        idx = int(f.get("Filter_index", len(channels)))
        channels.append({
            "index":             idx,
            "name":              f.get("Filter_name", f"ch{idx:02d}"),
            "pseudo_color_hex":  f.get("Pseudo_color", ""),
            "exposure_ms":       f.get("Exposure_time", ""),
            "digital_gain":      f.get("Digital_gain", ""),
            "excitation_pct":    f.get("Excitation_intensity", ""),
            "bit_depth":         f.get("Bit_depth_per_channel", ""),
        })
    return channels


def parse_ome_xml(xml_string: str) -> dict:
    """Convert OME-XML string to a nested Python dict (namespace-stripped)."""
    xml_string = xml_string.strip().lstrip("\xef\xbb\xbf")
    root = ET.fromstring(xml_string)

    def strip_ns(tag: str) -> str:
        return tag.split("}")[-1] if "}" in tag else tag

    def elem_to_dict(elem) -> dict:
        result = dict(elem.attrib)
        children = list(elem)
        if children:
            child_map: dict = {}
            for child in children:
                key = strip_ns(child.tag)
                data = elem_to_dict(child)
                if key in child_map:
                    if not isinstance(child_map[key], list):
                        child_map[key] = [child_map[key]]
                    child_map[key].append(data)
                else:
                    child_map[key] = data
            result.update(child_map)
        if elem.text and elem.text.strip():
            result["_text"] = elem.text.strip()
        return result

    return {strip_ns(root.tag): elem_to_dict(root)}


def get_channel_info_from_ome(ome_dict: dict) -> list:
    """
    Extract per-channel descriptors from a parsed OME-XML dict.
    Returns a list of dicts, one per channel.
    """
    channels = []
    try:
        root_val = next(iter(ome_dict.values()))
        image = root_val.get("Image", {})
        if isinstance(image, list):
            image = image[0]
        pixels = image.get("Pixels", {})
        ch_list = pixels.get("Channel", [])
        if not isinstance(ch_list, list):
            ch_list = [ch_list]
        for i, ch in enumerate(ch_list):
            channels.append({
                "index":                    i,
                "name":                     ch.get("Name", ch.get("Fluor", f"Channel_{i:02d}")),
                "fluor":                    ch.get("Fluor", ""),
                "emission_wavelength_nm":   ch.get("EmissionWavelength", ""),
                "excitation_wavelength_nm": ch.get("ExcitationWavelength", ""),
                "color_hex":                ch.get("Color", ""),
                "samples_per_pixel":        ch.get("SamplesPerPixel", "1"),
            })
    except (StopIteration, KeyError, TypeError, AttributeError):
        pass
    return channels


# ---------------------------------------------------------------------------
# Full metadata extraction
# ---------------------------------------------------------------------------

def extract_metadata(svs_path: str) -> dict:
    """
    Return a comprehensive metadata dict from an SVS file.

    Combines:
      - tifffile: TIFF tags, series info, Aperio ImageDescription, OME-XML
      - openslide (if available): all openslide properties
    """
    meta: dict = {"source_file":      str(svs_path),
                  "file_size_bytes":   os.path.getsize(svs_path)}

    if HAS_TIFFFILE:
        with tifffile.TiffFile(svs_path) as tif:
            meta["is_svs"]  = tif.is_svs
            meta["is_ome"]  = tif.is_ome
            meta["is_ndpi"] = getattr(tif, "is_ndpi", False)
            meta["is_scn"]  = getattr(tif, "is_scn",  False)

            series_info = []
            for si, s in enumerate(tif.series):
                levels = []
                if hasattr(s, "levels"):
                    for li, lv in enumerate(s.levels):
                        levels.append({"level": li,
                                       "shape": list(lv.shape),
                                       "dtype": str(lv.dtype)})
                series_info.append({
                    "series_index": si,
                    "name":         getattr(s, "name", f"series_{si}"),
                    "axes":         s.axes,
                    "shape":        list(s.shape),
                    "dtype":        str(s.dtype),
                    "levels":       levels,
                })
            meta["series"] = series_info

            if tif.pages:
                page = tif.pages[0]
                meta["image_width"]       = page.imagewidth
                meta["image_height"]      = page.imagelength
                meta["bits_per_sample"]   = page.bitspersample
                meta["samples_per_pixel"] = page.samplesperpixel
                meta["compression"]       = str(page.compression)
                meta["photometric"]       = str(page.photometric)
                meta["planar_config"]     = str(page.planarconfig)

                xres_tag  = page.tags.get("XResolution")
                yres_tag  = page.tags.get("YResolution")
                runit_tag = page.tags.get("ResolutionUnit")
                if xres_tag:
                    xv = xres_tag.value
                    meta["x_resolution"] = (float(xv[0]) / float(xv[1])
                                            if isinstance(xv, tuple) else float(xv))
                if yres_tag:
                    yv = yres_tag.value
                    meta["y_resolution"] = (float(yv[0]) / float(yv[1])
                                            if isinstance(yv, tuple) else float(yv))
                if runit_tag:
                    meta["resolution_unit"] = str(runit_tag.value)

                desc_tag = page.tags.get("ImageDescription")
                if desc_tag:
                    desc = desc_tag.value
                    meta["image_description_raw"] = desc
                    aperio = parse_aperio_description(desc)
                    meta["aperio_metadata"] = aperio

                    fl_chs = get_channels_from_metadata_json(aperio)
                    if fl_chs:
                        meta["channels_from_metadata_json"] = fl_chs

                    for candidate in (desc,):
                        if "<OME" in candidate or "<?xml" in candidate:
                            try:
                                ome = parse_ome_xml(candidate)
                                meta["ome_xml"] = ome
                                meta["channels_from_ome"] = get_channel_info_from_ome(ome)
                            except ET.ParseError as e:
                                meta["ome_xml_parse_error"] = str(e)
                            break

                meta["tiff_tags"] = {
                    t.name: _safe_tag_value(t) for t in page.tags.values()
                }

    if HAS_OPENSLIDE:
        try:
            slide = openslide.OpenSlide(svs_path)
            props = dict(slide.properties)
            meta["openslide"] = {
                "properties":        props,
                "level_count":       slide.level_count,
                "level_dimensions":  [list(d) for d in slide.level_dimensions],
                "level_downsamples": list(slide.level_downsamples),
            }
            slide.close()
        except Exception as e:
            meta["openslide_error"] = str(e)

    return meta


# ---------------------------------------------------------------------------
# Page-level pyramid helper
# ---------------------------------------------------------------------------

_SPECIAL_PAGE_KEYWORDS = ("thumbnail", "label", "macro")


def _is_special_page(page) -> bool:
    """Return True for label / macro / thumbnail pages (not main image data)."""
    tag = page.tags.get("ImageDescription")
    if tag is None:
        return False
    desc = (tag.value or "").lower()
    return any(kw in desc for kw in _SPECIAL_PAGE_KEYWORDS)


def _group_pages_into_pyramid(tif) -> list:
    """
    Collect all main-image pages (not label/macro/thumbnail) and group them
    by (width, height) in descending area order.

    Returns a list-of-lists:  pyramid[level_idx] = [page, ...]
    """
    from collections import defaultdict
    dim_to_pages = defaultdict(list)
    for p in tif.pages:
        if not _is_special_page(p):
            dim_to_pages[(p.imagewidth, p.imagelength)].append(p)

    sorted_dims = sorted(dim_to_pages.keys(),
                         key=lambda wh: wh[0] * wh[1], reverse=True)
    return [dim_to_pages[wh] for wh in sorted_dims]


# ---------------------------------------------------------------------------
# Channel extraction helpers
# ---------------------------------------------------------------------------

RGB_SLOT_NAMES = ["Red", "Green", "Blue"]


def _page_to_hwc(page) -> np.ndarray:
    """Read a single TIFF page and always return (H, W, C) uint array."""
    arr = page.asarray()
    if arr.ndim == 2:
        return arr[:, :, np.newaxis]
    if arr.ndim == 3:
        if arr.shape[0] <= 8 and arr.shape[-1] > 8:
            arr = np.moveaxis(arr, 0, -1)
        return arr
    arr = arr.reshape(-1, arr.shape[-2], arr.shape[-1])
    return np.moveaxis(arr, 0, -1)


def _save_image(arr: np.ndarray, fpath: str, fmt: str):
    """Write arr (2-D grayscale or 3-D H×W×C) to fpath in the given format."""
    os.makedirs(os.path.dirname(os.path.abspath(fpath)), exist_ok=True)
    fmt = fmt.lower()

    if fmt in ("tiff", "tif"):
        photometric = "rgb" if (arr.ndim == 3 and arr.shape[2] in (3, 4)) else "minisblack"
        tifffile.imwrite(fpath, arr, photometric=photometric, compression="lzw")
        return

    if HAS_PIL:
        if arr.dtype != np.uint8:
            mn, mx = float(arr.min()), float(arr.max())
            scale = (mx - mn) if mx > mn else 1.0
            arr = ((arr.astype(np.float32) - mn) / scale * 255).astype(np.uint8)
        Image.fromarray(arr).save(fpath)
        return

    tifffile.imwrite(fpath, arr)


def extract_channels(svs_path: str,
                     output_dir: str,
                     pyramid_level: int = 0,
                     save_format: str = "tiff",
                     named_channels: list = None) -> list:
    """
    Extract every channel from the chosen pyramid level of an SVS file.

    Handles both:
      - Brightfield RGB SVS  (1 page/level, 3 spp)
      - Multi-channel fluorescence SVS  (N pages/level, channels packed 3/RGB page)

    Returns a list of dicts describing each saved channel.
    """
    if not HAS_TIFFFILE:
        raise RuntimeError("tifffile is required for channel extraction.")

    os.makedirs(output_dir, exist_ok=True)
    slide_stem = Path(svs_path).stem
    name_map   = {ch["index"]: ch for ch in (named_channels or [])}
    extracted  = []

    with tifffile.TiffFile(svs_path) as tif:
        pyramid = _group_pages_into_pyramid(tif)

        if not pyramid:
            raise RuntimeError("No main-image pages found in SVS file.")

        n_levels    = len(pyramid)
        lv_idx      = min(pyramid_level, n_levels - 1)
        if lv_idx != pyramid_level:
            print(f"  WARNING: Requested level {pyramid_level} clamped to "
                  f"{lv_idx} (slide has {n_levels} level(s)).")

        level_pages = pyramid[lv_idx]
        ref         = level_pages[0]
        print(f"  Pyramid has {n_levels} level(s).")
        print(f"  Level {lv_idx}: {ref.imagewidth}x{ref.imagelength} px, "
              f"{len(level_pages)} page(s), "
              f"{ref.samplesperpixel} spp, {ref.bitspersample} bpp")

        total_ch    = sum(p.samplesperpixel for p in level_pages)
        n_named     = len(name_map)
        effective_ch = n_named if n_named and n_named <= total_ch else total_ch

        is_fluorescence = (len(level_pages) > 1) or (n_named > 0 and
                           all("DAPI" in ch.get("name", "") or
                               ch.get("name", "").startswith("IF") or
                               ch.get("name", "").startswith("ch")
                               for ch in (named_channels or [])))
        ch_type = "fluorescence" if is_fluorescence else "brightfield_rgb"
        print(f"  Effective channels: {effective_ch}  [{ch_type}]")

        global_ch_idx  = 0
        rgb_accumulator = []

        for page_idx, page in enumerate(level_pages):
            arr_hwc = _page_to_hwc(page)
            spp     = arr_hwc.shape[2]

            for slot in range(spp):
                if global_ch_idx >= effective_ch:
                    break

                ch_data = arr_hwc[:, :, slot]

                if global_ch_idx in name_map:
                    info     = name_map[global_ch_idx]
                    ch_name  = info.get("name",  f"ch{global_ch_idx:02d}")
                    color    = info.get("pseudo_color_hex", "")
                    exposure = info.get("exposure_ms", "")
                elif ch_type == "brightfield_rgb" and spp == 3:
                    ch_name  = RGB_SLOT_NAMES[slot] if slot < 3 else f"ch{global_ch_idx:02d}"
                    color    = ""
                    exposure = ""
                else:
                    ch_name  = f"ch{global_ch_idx:02d}"
                    color    = ""
                    exposure = ""

                safe_name = (ch_name.replace("/", "_").replace("\\", "_")
                                    .replace(" ", "_").replace(":", ""))
                fname = (f"{slide_stem}_ch{global_ch_idx:02d}_"
                         f"{safe_name}.{save_format}")
                fpath = os.path.join(output_dir, fname)
                _save_image(ch_data, fpath, save_format)

                rec = {
                    "channel_index":  global_ch_idx,
                    "channel_name":   ch_name,
                    "pseudo_color":   color,
                    "exposure_ms":    exposure,
                    "source_page":    page_idx,
                    "source_slot":    slot,
                    "type":           ch_type,
                    "height":         ch_data.shape[0],
                    "width":          ch_data.shape[1],
                    "dtype":          str(ch_data.dtype),
                    "pyramid_level":  lv_idx,
                    "output_file":    fpath,
                }
                extracted.append(rec)
                rgb_accumulator.append((ch_name, ch_data))
                global_ch_idx += 1

        h0, w0 = level_pages[0].imagelength, level_pages[0].imagewidth

        if ch_type == "brightfield_rgb" and global_ch_idx >= 3:
            rgb = np.stack([rgb_accumulator[i][1] for i in range(3)], axis=2)
            _save_image(rgb,
                        os.path.join(output_dir,
                                     f"{slide_stem}_composite_RGB.{save_format}"),
                        save_format)
            extracted.append({
                "channel_index": "composite",
                "channel_name":  "RGB_composite",
                "type":          "brightfield_rgb_composite",
                "height": h0, "width": w0,
                "dtype":  str(rgb.dtype),
                "pyramid_level": lv_idx,
                "output_file": os.path.join(
                    output_dir, f"{slide_stem}_composite_RGB.{save_format}"),
            })

        elif ch_type == "fluorescence" and global_ch_idx >= 2:
            comp = np.zeros((h0, w0, 3), dtype=np.float32)
            for info_ch, (ch_name, ch_data) in zip(
                    name_map.values() if name_map else [{}] * global_ch_idx,
                    rgb_accumulator):
                hex_col = (info_ch.get("pseudo_color_hex", "")
                           if isinstance(info_ch, dict) else "")
                r, g, b = _hex_to_rgb_float(hex_col)
                plane = ch_data.astype(np.float32)
                comp[:, :, 0] += plane * r
                comp[:, :, 1] += plane * g
                comp[:, :, 2] += plane * b
            comp = np.clip(comp, 0, 255).astype(np.uint8)
            comp_path = os.path.join(
                output_dir, f"{slide_stem}_composite_fluorescence.{save_format}")
            _save_image(comp, comp_path, save_format)
            extracted.append({
                "channel_index": "composite",
                "channel_name":  "fluorescence_composite",
                "type":          "fluorescence_composite",
                "height": h0, "width": w0,
                "dtype":  str(comp.dtype),
                "pyramid_level": lv_idx,
                "output_file": comp_path,
            })

    return extracted


def _hex_to_rgb_float(hex_col: str):
    """Convert a hex colour string to (r, g, b) floats in [0, 1]."""
    hex_col = hex_col.lstrip("#").strip()
    if len(hex_col) == 8:
        hex_col = hex_col[2:]
    if len(hex_col) != 6:
        return 1.0, 1.0, 1.0
    try:
        r = int(hex_col[0:2], 16) / 255.0
        g = int(hex_col[2:4], 16) / 255.0
        b = int(hex_col[4:6], 16) / 255.0
        return r, g, b
    except ValueError:
        return 1.0, 1.0, 1.0


def _hex_to_argb_int(hex_col: str) -> int:
    """Convert a hex colour string to a signed OME int32 (ARGB packing)."""
    hex_col = hex_col.lstrip("#").strip()
    if len(hex_col) == 6:
        hex_col = "FF" + hex_col
    if len(hex_col) != 8:
        return -1
    try:
        val = int(hex_col, 16)
        if val >= 0x80000000:
            val -= 0x100000000
        return val
    except ValueError:
        return -1


def _read_svs_channel_info(svs_path: str) -> tuple:
    """
    Lightweight read of the first TIFF page's ImageDescription.
    Returns (fl_channels, aperio_meta) without loading image data.
    """
    if not HAS_TIFFFILE:
        return [], {}
    with tifffile.TiffFile(svs_path) as tif:
        if not tif.pages:
            return [], {}
        desc_tag = tif.pages[0].tags.get("ImageDescription")
        if not desc_tag:
            return [], {}
        aperio = parse_aperio_description(desc_tag.value or "")
        fl_chs = get_channels_from_metadata_json(aperio)
    return fl_chs, aperio


# ---------------------------------------------------------------------------
# OME-TIFF stacked export
# ---------------------------------------------------------------------------

def export_ome_tiff(svs_path: str,
                    output_dir: str,
                    pyramid_level: int = 0,
                    named_channels: list = None,
                    aperio_meta: dict = None) -> str:
    """
    Export all fluorescence channels as a single stacked OME-TIFF (C, H, W).

    BigTIFF is enabled automatically when the uncompressed data exceeds 2 GB.
    Channel names, pseudo-colours, and physical pixel size are embedded in
    OME-XML.  Self-reads METADATA_JSON from the SVS when not supplied.

    Returns the absolute path of the written .ome.tiff file.
    """
    if not HAS_TIFFFILE:
        raise RuntimeError("tifffile is required for OME-TIFF export.")

    os.makedirs(output_dir, exist_ok=True)
    slide_stem = Path(svs_path).stem

    if not named_channels or not aperio_meta:
        _fl, _ap = _read_svs_channel_info(svs_path)
        if not named_channels:
            named_channels = _fl
        if not aperio_meta:
            aperio_meta = _ap

    with tifffile.TiffFile(svs_path) as tif:
        pyramid = _group_pages_into_pyramid(tif)
        if not pyramid:
            raise RuntimeError("No main-image pages found.")

        n_levels    = len(pyramid)
        lv_idx      = min(pyramid_level, n_levels - 1)
        level_pages = pyramid[lv_idx]

        n_named      = len(named_channels)
        total_ch     = sum(p.samplesperpixel for p in level_pages)
        effective_ch = n_named if (0 < n_named <= total_ch) else total_ch

        ref = level_pages[0]
        print(f"  Building OME-TIFF stack: {effective_ch} ch  "
              f"{ref.imagewidth}x{ref.imagelength} px  "
              f"level {lv_idx}/{n_levels - 1}")

        stack     = []
        ch_names  = []
        ch_colors = []
        global_ch = 0

        for page in level_pages:
            arr_hwc = _page_to_hwc(page)
            for slot in range(arr_hwc.shape[2]):
                if global_ch >= effective_ch:
                    break
                info = (named_channels[global_ch]
                        if named_channels and global_ch < len(named_channels)
                        else {})
                ch_names.append(info.get("name",  f"ch{global_ch:02d}"))
                ch_colors.append(_hex_to_argb_int(
                    info.get("pseudo_color_hex", "")))
                stack.append(arr_hwc[:, :, slot])
                global_ch += 1

    stacked = np.stack(stack, axis=0)
    gb = stacked.nbytes / 1e9
    print(f"  Stack: shape={stacked.shape}  dtype={stacked.dtype}  "
          f"size={gb:.2f} GB")

    mpp = 1.0
    if aperio_meta:
        try:
            mpp = float(aperio_meta.get("MPP", 1.0))
        except (ValueError, TypeError):
            mpp = 1.0

    out_path = os.path.join(output_dir, f"{slide_stem}_level{lv_idx}.ome.tiff")
    bigtiff  = stacked.nbytes > 2 ** 31

    print(f"  Writing OME-TIFF (bigtiff={bigtiff}) -> {out_path}")
    tifffile.imwrite(
        out_path,
        stacked,
        bigtiff=bigtiff,
        photometric="minisblack",
        compression="lzw",
        metadata={
            "axes": "CYX",
            "Channel": {
                "Name":            ch_names,
                "Color":           ch_colors,
                "SamplesPerPixel": 1,
            },
            "PhysicalSizeX":     mpp,
            "PhysicalSizeXUnit": "um",
            "PhysicalSizeY":     mpp,
            "PhysicalSizeYUnit": "um",
        },
    )
    return out_path


# ---------------------------------------------------------------------------
# Thumbnail extraction
# ---------------------------------------------------------------------------

def extract_thumbnail(svs_path: str, output_dir: str, max_px: int = 2048) -> str | None:
    """Save a small overview image.  Returns the output file path."""
    os.makedirs(output_dir, exist_ok=True)
    slide_stem = Path(svs_path).stem

    if HAS_OPENSLIDE:
        try:
            slide = openslide.OpenSlide(svs_path)
            ds    = max(slide.dimensions) / max_px
            level = slide.get_best_level_for_downsample(ds)
            dims  = slide.level_dimensions[level]
            region = slide.read_region((0, 0), level, dims).convert("RGB")
            out_path = os.path.join(output_dir, f"{slide_stem}_thumbnail.png")
            region.save(out_path)
            slide.close()
            return out_path
        except Exception as e:
            print(f"  openslide thumbnail failed ({e}), trying tifffile ...")

    if HAS_TIFFFILE:
        with tifffile.TiffFile(svs_path) as tif:
            for s in reversed(tif.series):
                h = s.shape[-2] if s.ndim >= 2 else 0
                w = s.shape[-1] if s.ndim >= 1 else 0
                if 32 < h < max_px and 32 < w < max_px:
                    img = s.asarray()
                    out_path = os.path.join(output_dir, f"{slide_stem}_thumbnail.tiff")
                    tifffile.imwrite(out_path, img, compression="lzw")
                    return out_path
            img = tif.pages[-1].asarray()
            out_path = os.path.join(output_dir, f"{slide_stem}_thumbnail.tiff")
            tifffile.imwrite(out_path, img, compression="lzw")
            return out_path

    return None


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def process_svs(svs_path: str,
                output_dir:    str  = None,
                do_channels:   bool = True,
                do_metadata:   bool = True,
                do_thumbnail:  bool = True,
                do_ome_tiff:   bool = False,
                pyramid_level: int  = 0,
                save_format:   str  = "tiff",
                verbose:       bool = True) -> dict:
    """
    Run the full extraction pipeline for a single SVS file.

    Returns a dict with keys: 'metadata', 'channels', 'thumbnail', 'ome_tiff'.
    """
    svs_path = str(Path(svs_path).resolve())
    if not os.path.isfile(svs_path):
        raise FileNotFoundError(f"File not found: {svs_path}")

    slide_stem = Path(svs_path).stem
    if output_dir is None:
        output_dir = os.path.join(os.path.dirname(svs_path),
                                  f"{slide_stem}_extracted")
    os.makedirs(output_dir, exist_ok=True)

    result = {
        "slide":      svs_path,
        "output_dir": output_dir,
        "metadata":   {},
        "channels":   [],
        "thumbnail":  None,
        "ome_tiff":   None,
    }

    sep = "=" * 60
    if verbose:
        print(f"\n{sep}")
        print(f"  Slide : {slide_stem}")
        print(f"  Output: {output_dir}")
        print(sep)

    # -- 1. Metadata ----------------------------------------------------------
    if do_metadata:
        if verbose:
            print("[1/3] Extracting metadata ...")
        meta = extract_metadata(svs_path)
        result["metadata"] = meta

        if verbose:
            w   = meta.get("image_width",  "?")
            h   = meta.get("image_height", "?")
            spp = meta.get("samples_per_pixel", "?")
            bps = meta.get("bits_per_sample",   "?")
            print(f"  Dimensions : {w} x {h} px")
            print(f"  Depth      : {spp} spp x {bps} bps (per page)")
            fl_chs  = meta.get("channels_from_metadata_json", [])
            ome_chs = meta.get("channels_from_ome", [])
            if fl_chs:
                print(f"  Fluorescence channels ({len(fl_chs)} filters):")
                for ch in fl_chs:
                    print(f"    [{ch['index']:2d}] {ch['name']:10s}  "
                          f"color={ch['pseudo_color_hex']:12s}  "
                          f"exp={ch['exposure_ms']} ms")
            elif ome_chs:
                print(f"  OME channels ({len(ome_chs)}):")
                for ch in ome_chs:
                    print(f"    [{ch['index']:2d}] {ch['name']:20s}  "
                          f"fluor={ch['fluor']:10s}  "
                          f"em={ch['emission_wavelength_nm']} nm")

        meta_path = os.path.join(output_dir, f"{slide_stem}_metadata.json")
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, default=str, ensure_ascii=False)
        if verbose:
            print(f"  Saved -> {meta_path}")

    # -- 2. Thumbnail ---------------------------------------------------------
    if do_thumbnail:
        if verbose:
            print("[2/3] Extracting thumbnail ...")
        thumb = extract_thumbnail(svs_path, output_dir)
        result["thumbnail"] = thumb
        if verbose and thumb:
            print(f"  Saved -> {thumb}")

    # -- 3. Channels ----------------------------------------------------------
    if do_channels:
        if verbose:
            print(f"[3/3] Extracting channels (level={pyramid_level}, fmt={save_format}) ...")
        named = (result["metadata"].get("channels_from_metadata_json") or
                 result["metadata"].get("channels_from_ome") or [])
        channels = extract_channels(svs_path, output_dir,
                                    pyramid_level=pyramid_level,
                                    save_format=save_format,
                                    named_channels=named)
        result["channels"] = channels

        if verbose:
            for ch in channels:
                tag = ch.get("channel_name", "")
                sz  = f"{ch.get('height')}x{ch.get('width')}"
                print(f"  [{str(ch['channel_index']):10s}] "
                      f"{tag:25s}  {sz:14s}  {ch.get('dtype'):7s}"
                      f"  -> {ch['output_file']}")

    # -- 4. OME-TIFF ----------------------------------------------------------
    if do_ome_tiff:
        if verbose:
            print(f"[OME] Exporting stacked OME-TIFF (level={pyramid_level}) ...")
        named  = (result["metadata"].get("channels_from_metadata_json") or
                  result["metadata"].get("channels_from_ome") or [])
        aperio = result["metadata"].get("aperio_metadata") or {}
        ome_path = export_ome_tiff(svs_path, output_dir,
                                   pyramid_level=pyramid_level,
                                   named_channels=named,
                                   aperio_meta=aperio)
        result["ome_tiff"] = ome_path
        if verbose:
            print(f"  Saved -> {ome_path}")

    if verbose:
        print(f"\nDone.  Output: {output_dir}\n")

    return result


def process_directory(directory: str,
                      recursive: bool = False,
                      **kwargs) -> list:
    """Process every .svs file found in *directory*."""
    pattern = "**/*.svs" if recursive else "*.svs"
    files   = sorted(Path(directory).glob(pattern))

    if not files:
        print(f"No .svs files found in: {directory}")
        return []

    print(f"Found {len(files)} SVS file(s).")
    results = []
    for f in files:
        try:
            results.append(process_svs(str(f), **kwargs))
        except Exception as exc:
            print(f"ERROR: {f.name}: {exc}")
            traceback.print_exc()

    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="svs-reader",
        description="Universal SVS Pathology Slide Channel & Metadata Extractor",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("input",
                   help="Path to a .svs file  OR  a directory (use --batch).")
    p.add_argument("-o", "--output", default=None, metavar="DIR",
                   help="Output directory.  Default: <slide>_extracted/ next to the SVS.")
    p.add_argument("--batch",     action="store_true",
                   help="Process all .svs files inside the input directory.")
    p.add_argument("--recursive", action="store_true",
                   help="Search subdirectories for .svs files (requires --batch).")
    p.add_argument("--no-channels",  dest="do_channels",  action="store_false",
                   help="Skip channel image export.")
    p.add_argument("--no-metadata",  dest="do_metadata",  action="store_false",
                   help="Skip metadata JSON export.")
    p.add_argument("--no-thumbnail", dest="do_thumbnail", action="store_false",
                   help="Skip thumbnail export.")
    p.add_argument("--level", type=int, default=0, metavar="N",
                   help="Pyramid level to extract (0 = full resolution).  Default: 0.")
    p.add_argument("--format", choices=["tiff", "png", "jpeg"], default="tiff",
                   dest="save_format",
                   help="Output image format.  Default: tiff.")
    p.add_argument("--ome-tiff", dest="do_ome_tiff", action="store_true",
                   help="Export all channels as a stacked OME-TIFF.")
    p.add_argument("--quiet", action="store_true",
                   help="Suppress progress messages.")
    return p


def main():
    args = build_parser().parse_args()
    kwargs = dict(
        output_dir    = args.output,
        do_channels   = args.do_channels,
        do_metadata   = args.do_metadata,
        do_thumbnail  = args.do_thumbnail,
        do_ome_tiff   = args.do_ome_tiff,
        pyramid_level = args.level,
        save_format   = args.save_format,
        verbose       = not args.quiet,
    )
    if args.batch:
        process_directory(args.input, recursive=args.recursive, **kwargs)
    else:
        process_svs(args.input, **kwargs)


if __name__ == "__main__":
    main()
