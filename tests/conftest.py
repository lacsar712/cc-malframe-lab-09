# -*- coding: utf-8 -*-
"""pytest 引导：把 backend/ 加入 sys.path，使测试可直接 import 后端模块。"""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
