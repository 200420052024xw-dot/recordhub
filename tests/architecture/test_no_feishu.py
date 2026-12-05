"""Guard: the Feishu removal must not regress.

飞书适配层已于 2026-12 全量删除（代码、配置、依赖）。任何回潮——重新 import
lark-oapi、出现 feishu 包、配置里写 FEISHU_* 或 feishu.cn 链接——都在这里失败。
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# 允许残留的位置：
# - organization_schema.sql 的 open_id 列与索引（历史数据，运行时不读写）
# - observability/logging.py 的 open_id/ou_ 脱敏规则（旧日志仍有此类值）
ALLOWED_PATTERNS = (
    "organization_schema.sql",
    "logging.py",
)

FORBIDDEN_SUBSTRINGS = (
    "lark-oapi",
    "lark_oapi",
    "feishu.cn",
    "FEISHU_",
    "open.feishu.cn",
)


class NoFeishuRegressionTests(unittest.TestCase):
    def test_source_tree_has_no_feishu_references(self) -> None:
        violations: list[str] = []
        for root_name in ("src", "config"):
            root = ROOT / root_name
            for path in sorted(root.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix not in {".py", ".sql", ".toml", ".example"}:
                    continue
                if any(part in str(path) for part in ALLOWED_PATTERNS):
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                for needle in FORBIDDEN_SUBSTRINGS:
                    if needle in text:
                        violations.append(f"{path.relative_to(ROOT)}: {needle}")
        self.assertEqual([], violations)

    def test_feishu_package_is_gone(self) -> None:
        self.assertFalse((ROOT / "src" / "recordhub" / "external" / "feishu").exists())
        self.assertFalse((ROOT / "config" / "tables.toml").exists())
        self.assertFalse((ROOT / "config" / "tables.example.toml").exists())

    def test_dependency_manifests_exclude_lark(self) -> None:
        for name in ("pyproject.toml", "requirements.txt"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("lark", text.lower(), name)
