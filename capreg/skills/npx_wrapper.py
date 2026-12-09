#!/usr/bin/env python3
"""Transparent npx forwarding, with synchronous policy sync for skill installs."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from automatic import npx_main
if __name__ == '__main__':
    sys.exit(npx_main())
