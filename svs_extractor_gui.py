#!/usr/bin/env python3
# -----------------------------------------------------------------------
# Backward-compatibility shim. Real code: svs_reader/gui.py
# -----------------------------------------------------------------------
from svs_reader.gui import SVSExtractorGUI, main  # noqa: F401

if __name__ == '__main__':
    main()
