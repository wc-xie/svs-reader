#!/usr/bin/env python3
# -----------------------------------------------------------------------
# Backward-compatibility shim. Real code: svs_reader/extractor.py
# -----------------------------------------------------------------------
from svs_reader.extractor import *          # noqa: F401, F403
from svs_reader.extractor import main       # noqa: F401

if __name__ == '__main__':
    main()
