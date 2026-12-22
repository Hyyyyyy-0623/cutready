from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cutready.ai import parse_json_object, validate_analysis
from cutready.config import _read_env
from cutready.operations import apply_plan, undo
from cutready.planner import _render_name, _target_relative
from cutready.util import clean_field, natural_key, read_json, sha256_text, validate_new_filename, write_json


def make_plan(root: Path, files: list[tuple[str, str, str]], run_id: str = "test-run") -> Path:
    state_dir = root / ".cutready"
    state_dir.mkdir(parents=True, exist_ok=True)
    items = []
    for index, (source, target, content) in enumerate(files, start=1):
        source_path = root / source
        stat = source_path.stat()
        items.append(
            {
                "item_id": f"item-{index:04d}",
                "source": source,
                "target": target,
                "new_name": Path(target).name,
                "status": "ready",
                "reason": "",
                "sequence": index,
                "confidence": 0.9,
                "media": {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns},
                "media_key": sha256_text(content),
                "warnings": [],
            }
        )
    plan = {
        "schema_version": 1,
        "run_id": run_id,
        "root": str(root),
        "state_dir": str(state_dir),
        "options": {"project": "TEST"},
        "items": items,
    }
    plan_path = state_dir / f"plan-{run_id}.json"
    write_json(plan_path, plan)
    return plan_path


class FieldAndTemplateTests(unittest.TestCase):
    def test_clean_field_removes_filename_hazards(self) -> None:
        self.assertEqual(clean_field('  咖啡馆 / 室内  '), "咖啡馆-室内")
        self.assertEqual(clean_field("woman__opens door??"), "woman-opens-door")
        self.assertEqual(clean_field("...", fallback="未识别"), "未识别")
        self.assertEqual(len(clean_field("长" * 50, limit=16)), 16)

    def test_empty_tokens_do_not_leave_double_separators(self) -> None:
        values = {
            "project": "PROJECT",
            "date": "",
            "scene": "咖啡馆",
            "subject": "女子",
            "action": "推门",
            "shot": "中景",
            "angle": "平视",
            "movement": "固定",
            "seq": "0001",
        }
        rendered = _render_name("{project}_{date}_{scene}-{subject}-{action}_{shot}-{angle}-{movement}_{seq}", values)
        self.assertEqual(rendered, "PROJECT_咖啡馆-女子-推门_中景-平视-固定_0001")

    def test_filename_validation(self) -> None:
        self.assertTrue(validate_new_filename("PROJECT_咖啡馆_0001.mp4")[0])
        self.assertFalse(validate_new_filename("a/b")[0])
        self.assertFalse(validate_new_filename("CON")[0])
        self.assertFalse(validate_new_filename("bad.txt ")[0])
        self.assertFalse(validate_new_filename("bad?name")[0])

    def test_target_keeps_original_relative_directory(self) -> None:
        self.assertEqual(_target_relative("day1/A001/C0001.MOV", "NEW.MOV"), "day1/A001/NEW.MOV")
        self.assertEqual(_target_relative("C0001.mp4", "NEW.mp4"), "NEW.mp4")

    def test_natural_sort_handles_mixed_letters_and_numbers(self) -> None:
        names = ["clip10.mp4", "clip2.mp4", "alpha.mp4", "B01.mov", "b1.mov", "clip01.mp4"]
        self.assertEqual(
            sorted(names, key=natural_key),
            ["alpha.mp4", "B01.mov", "b1.mov", "clip01.mp4", "clip2.mp4", "clip10.mp4"],
        )


class AnalysisValidationTests(unittest.TestCase):
    def test_parse_fenced_json(self) -> None:
        parsed = parse_json_object('```json\n{"scene": "咖啡馆"}\n```')
        self.assertEqual(parsed["scene"], "咖啡馆")
        with self.assertRaises(ValueError):
            parse_json_object("not json")

    def test_validation_normalizes_and_warns(self) -> None:
        result = validate_analysis(
            {
                "scene": "咖啡馆",
                "subject": "女子",
                "action": "推门",
                "shot_size": "中景",
                "angle": "平视",
                "movement": "固定",
                "tone": "暖黄明亮",
                "confidence": "85%",
                "notes": "测试",
                "tags": ["暖光", "暖光", "", "室内"],
                "multi_shot": "false",
            },
            "zh",
        )
        self.assertEqual(result["confidence"], 0.85)
        self.assertEqual(result["tone"], "暖黄明亮")
        self.assertEqual(result["tags"], ["暖光", "室内"])
        self.assertFalse(result["multi_shot"])
        self.assertEqual(result["analysis_warnings"], [])

    def test_invalid_enum_falls_back_safely(self) -> None:
        result = validate_analysis(
            {
                "scene": "咖啡馆",
                "subject": "女子",
                "action": "推门",
                "shot_size": "超级广角",
                "angle": "平视",
                "movement": "固定",
                "confidence": 200,
                "tags": [],
            },
            "zh",
        )
        self.assertEqual(result["shot_size"], "无法判断")
        self.assertEqual(result["confidence"], 1.0)
        self.assertTrue(any("shot_size" in warning for warning in result["analysis_warnings"]))


class ConfigEnvironmentTests(unittest.TestCase):
    def test_windows_user_environment_fallback(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("cutready.config._windows_user_env", return_value="from-user-scope") as reader:
                self.assertEqual(_read_env("DEEPSEEK_API_KEY"), "from-user-scope")
                reader.assert_called_once_with("DEEPSEEK_API_KEY")

    def test_process_environment_takes_precedence(self) -> None:
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "process-value"}, clear=True):
            with mock.patch("cutready.config._windows_user_env", return_value="user-value") as reader:
                self.assertEqual(_read_env("DEEPSEEK_API_KEY"), "process-value")
                reader.assert_not_called()


class ApplyUndoTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_base = Path(
            os.environ.get("CUTREADY_TEST_TMP", str(Path(__file__).resolve().parent.parent / ".test-tmp"))
        ).expanduser()
        case_dir = temp_base / f"case-{uuid.uuid4().hex}"
        self.root = case_dir / "footage"
        self.root.mkdir(parents=True)
        (self.root / "raw").mkdir()
        (self.root / "raw" / "IMG_0001.MP4").write_bytes(b"clip-one")
        (self.root / "raw" / "IMG_0002.MOV").write_bytes(b"clip-two-longer")

    def tearDown(self) -> None:
        shutil.rmtree(self.root.parent, ignore_errors=True)

    def test_apply_then_undo_round_trip(self) -> None:
        plan_path = make_plan(
            self.root,
            [
                ("raw/IMG_0001.MP4", "raw/PROJECT_咖啡馆_0001.MP4", "clip-one"),
                ("raw/IMG_0002.MOV", "raw/PROJECT_咖啡馆_0002.MOV", "clip-two-longer"),
            ],
        )
        result = apply_plan(str(plan_path))
        self.assertEqual(len(result["applied"]), 2)
        self.assertFalse((self.root / "raw" / "IMG_0001.MP4").exists())
        self.assertEqual((self.root / "raw" / "PROJECT_咖啡馆_0001.MP4").read_bytes(), b"clip-one")
        history = read_json(self.root / ".cutready" / "history.json")
        self.assertEqual(len(history["entries"]), 2)

        undo_result = undo(self.root)
        self.assertEqual(len(undo_result["restored"]), 2)
        self.assertEqual((self.root / "raw" / "IMG_0001.MP4").read_bytes(), b"clip-one")
        self.assertFalse((self.root / "raw" / "PROJECT_咖啡馆_0001.MP4").exists())
        history = read_json(self.root / ".cutready" / "history.json")
        self.assertEqual(history["entries"], [])

    def test_existing_target_refuses_entire_batch(self) -> None:
        (self.root / "raw" / "PROJECT_咖啡馆_0002.MOV").write_bytes(b"occupied")
        plan_path = make_plan(
            self.root,
            [
                ("raw/IMG_0001.MP4", "raw/PROJECT_咖啡馆_0001.MP4", "clip-one"),
                ("raw/IMG_0002.MOV", "raw/PROJECT_咖啡馆_0002.MOV", "clip-two-longer"),
            ],
        )
        with self.assertRaises(Exception) as ctx:
            apply_plan(str(plan_path))
        self.assertIn("目标文件已存在", str(ctx.exception))
        self.assertTrue((self.root / "raw" / "IMG_0001.MP4").exists())
        self.assertTrue((self.root / "raw" / "IMG_0002.MOV").exists())
        self.assertEqual((self.root / "raw" / "PROJECT_咖啡馆_0002.MOV").read_bytes(), b"occupied")

    def test_changed_source_refuses_entire_batch(self) -> None:
        plan_path = make_plan(
            self.root,
            [
                ("raw/IMG_0001.MP4", "raw/PROJECT_咖啡馆_0001.MP4", "clip-one"),
                ("raw/IMG_0002.MOV", "raw/PROJECT_咖啡馆_0002.MOV", "clip-two-longer"),
            ],
        )
        (self.root / "raw" / "IMG_0001.MP4").write_bytes(b"edited after planning")
        with self.assertRaises(Exception) as ctx:
            apply_plan(str(plan_path))
        self.assertIn("预演后已发生变化", str(ctx.exception))
        self.assertTrue((self.root / "raw" / "IMG_0002.MOV").exists())
        self.assertFalse((self.root / "raw" / "PROJECT_咖啡馆_0001.MP4").exists())

    def test_failure_during_moves_rolls_back_all(self) -> None:
        plan_path = make_plan(
            self.root,
            [
                ("raw/IMG_0001.MP4", "raw/PROJECT_咖啡馆_0001.MP4", "clip-one"),
                ("raw/IMG_0002.MOV", "raw/PROJECT_咖啡馆_0002.MOV", "clip-two-longer"),
            ],
        )
        real_rename = os.rename
        calls = {"count": 0}

        def flaky_rename(src: object, dst: object) -> None:
            calls["count"] += 1
            if calls["count"] == 2:
                raise PermissionError("simulated file lock")
            real_rename(src, dst)

        with mock.patch("cutready.operations.os.rename", side_effect=flaky_rename):
            with self.assertRaises(Exception) as ctx:
                apply_plan(str(plan_path))
        self.assertIn("已回滚到原文件名", str(ctx.exception))
        self.assertEqual((self.root / "raw" / "IMG_0001.MP4").read_bytes(), b"clip-one")
        self.assertEqual((self.root / "raw" / "IMG_0002.MOV").read_bytes(), b"clip-two-longer")
        self.assertFalse((self.root / "raw" / "PROJECT_咖啡馆_0001.MP4").exists())
        self.assertFalse(any((self.root / "raw").glob(".fr-*")))

    def test_undo_recovers_partially_undone_journal(self) -> None:
        plan_path = make_plan(
            self.root,
            [
                ("raw/IMG_0001.MP4", "raw/PROJECT_咖啡馆_0001.MP4", "clip-one"),
                ("raw/IMG_0002.MOV", "raw/PROJECT_咖啡馆_0002.MOV", "clip-two-longer"),
            ],
        )
        apply_plan(str(plan_path))
        # Simulate a previous undo that managed to restore only the first file.
        os.rename(
            self.root / "raw" / "PROJECT_咖啡馆_0001.MP4",
            self.root / "raw" / "IMG_0001.MP4",
        )
        result = undo(self.root)
        self.assertEqual(len(result["restored"]), 1)
        self.assertTrue((self.root / "raw" / "IMG_0001.MP4").exists())
        self.assertTrue((self.root / "raw" / "IMG_0002.MOV").exists())
        self.assertFalse((self.root / "raw" / "PROJECT_咖啡馆_0002.MOV").exists())

    def test_undo_refuses_when_original_path_was_reoccupied(self) -> None:
        plan_path = make_plan(
            self.root,
            [("raw/IMG_0001.MP4", "raw/PROJECT_咖啡馆_0001.MP4", "clip-one")],
        )
        apply_plan(str(plan_path))
        (self.root / "raw" / "IMG_0001.MP4").write_bytes(b"new unrelated file")
        with self.assertRaises(Exception) as ctx:
            undo(self.root)
        self.assertIn("多个同时存在", str(ctx.exception))
        self.assertEqual((self.root / "raw" / "PROJECT_咖啡馆_0001.MP4").read_bytes(), b"clip-one")
        self.assertEqual((self.root / "raw" / "IMG_0001.MP4").read_bytes(), b"new unrelated file")


if __name__ == "__main__":
    unittest.main()
