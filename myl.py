#!/usr/bin/env python3
"""MYL 启动器入口：python myl.py <命令>"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mylauncher.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
