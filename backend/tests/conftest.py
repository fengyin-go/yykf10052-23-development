"""pytest 全局配置：在 app.store 首次实例化前指定独立的临时 sqlite，
避免验收/自测数据污染 backend/runtime 下的运行期默认库。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TEST_DB = Path(tempfile.gettempdir()) / f"workbench-s11-pytest-{os.getpid()}.sqlite3"
os.environ.setdefault("WORKBENCH_DB", str(_TEST_DB))
