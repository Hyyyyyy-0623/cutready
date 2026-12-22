from __future__ import annotations

import csv
import html
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cutready.media import find_media_tools


TOOL_ROOT = Path(__file__).resolve().parent.parent


def make_video(ffmpeg_path: str, path: Path, color: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    base = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=320x180:r=24:d=1.2",
    ]
    for encoder in (["-c:v", "libx264", "-preset", "ultrafast"], ["-c:v", "mpeg4", "-q:v", "3"]):
        result = subprocess.run(
            base + encoder + ["-pix_fmt", "yuv420p", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode == 0 and path.is_file() and path.stat().st_size > 0:
            return
    raise RuntimeError("无法生成测试视频：" + (result.stderr or "")[-500:])


RESPONSES = [
    {
        "scene": "咖啡馆",
        "subject": "女子",
        "action": "推门",
        "shot_size": "中景",
        "angle": "平视",
        "movement": "固定",
        "tone": "暖黄明亮",
        "confidence": 0.93,
        "notes": "一名女子站在咖啡馆门口。",
        "tags": ["室内", "暖光", "木门"],
        "multi_shot": False,
    },
    {
        "scene": "地铁站台",
        "subject": "列车",
        "action": "进站",
        "shot_size": "全景",
        "angle": "平视",
        "movement": "固定",
        "tone": "冷灰低饱和",
        "confidence": 0.91,
        "notes": "一列列车停靠在站台旁。",
        "tags": ["公共交通", "冷光"],
        "multi_shot": False,
    },
    {
        "scene": "雪山",
        "subject": "登山者",
        "action": "攀登",
        "shot_size": "远景",
        "angle": "仰拍",
        "movement": "跟拍",
        "tone": "自然明亮",
        "confidence": 0.88,
        "notes": "登山者在雪坡上向上行走。",
        "tags": ["雪山", "户外", "白天"],
        "multi_shot": False,
    },
]


class MockState:
    calls: list[dict] = []
    lock = threading.Lock()


class MockVisionHandler(BaseHTTPRequestHandler):
    server_version = "MockVision/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
            with MockState.lock:
                index = len(MockState.calls)
                MockState.calls.append(
                    {
                        "path": self.path,
                        "model": payload.get("model"),
                        "image_count": sum(
                            1
                            for part in payload["messages"][1]["content"]
                            if part.get("type") == "image_url"
                        ),
                    }
                )
            if self.path != "/v1/chat/completions":
                self.send_response(404)
                self.end_headers()
                return
            analysis = RESPONSES[min(index, len(RESPONSES) - 1)]
            content = json.dumps(analysis, ensure_ascii=False)
            response = {
                "id": "mock-response",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            }
            body = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:  # pragma: no cover - diagnostic aid for the mock
            body = json.dumps({"error": {"message": f"mock failure: {exc}"}}).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        ffmpeg_path, ffprobe_path, problems = find_media_tools()
        if problems or not ffmpeg_path or not ffprobe_path:
            raise unittest.SkipTest("FFmpeg/FFprobe 不可用，跳过端到端测试：" + "; ".join(problems))
        cls.ffmpeg = ffmpeg_path
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockVisionHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)

    def setUp(self) -> None:
        with MockState.lock:
            MockState.calls.clear()
        temp_base = Path(os.environ.get("CUTREADY_TEST_TMP", str(TOOL_ROOT / ".test-tmp"))).expanduser()
        self.case_dir = temp_base / f"e2e-{uuid.uuid4().hex}"
        self.root = self.case_dir / "素材"
        self.root.mkdir(parents=True)
        (self.root / "raw").mkdir()
        make_video(self.ffmpeg, self.root / "raw" / "IMG_0010.mp4", "red")
        make_video(self.ffmpeg, self.root / "raw" / "IMG_0002.mp4", "blue")
        (self.root / "notes.txt").write_text("not a video", encoding="utf-8")
        self.empty_config = self.case_dir / "empty-config.json"
        self.empty_config.write_text("{}\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.case_dir, ignore_errors=True)

    def latest_plan(self, state: Path) -> Path:
        return max((state / "plans").glob("*/plan.json"), key=lambda p: p.stat().st_mtime_ns)

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        for key in ("CUTREADY_AI_API_KEY", "OPENAI_API_KEY", "CUTREADY_AI_BASE_URL", "CUTREADY_AI_MODEL"):
            env.pop(key, None)
        env["CUTREADY_CONFIG"] = str(self.empty_config)
        env["PYTHONPATH"] = str(TOOL_ROOT)
        env["PYTHONUTF8"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "cutready", *args],
            cwd=str(TOOL_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )

    def test_full_plan_apply_incremental_and_undo_cycle(self) -> None:
        result = self.run_cli(
            "plan",
            str(self.root),
            "--base-url",
            self.base_url,
            "--model",
            "mock-vision",
            "--date-mode",
            "none",
            "--min-confidence",
            "0.5",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("可改名 2", result.stdout)
        state = self.root / ".cutready"
        plans = sorted((state / "plans").glob("*/plan.json"))
        self.assertEqual(len(plans), 1)
        plan_path = plans[0]
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan["summary"]["ready"], 2)
        items = [item for item in plan["items"] if item["status"] == "ready"]
        self.assertEqual([item["source"] for item in items], ["raw/IMG_0002.mp4", "raw/IMG_0010.mp4"])
        self.assertEqual(
            [item["new_name"] for item in items],
            [
                "素材_咖啡馆-女子-推门_中景-平视-固定_0001.mp4",
                "素材_地铁站台-列车-进站_全景-平视-固定_0002.mp4",
            ],
        )
        self.assertTrue(Path(items[0]["preview"]).parts[0] == "previews")
        self.assertEqual(len(MockState.calls), 2)
        self.assertTrue(all(call["image_count"] == 1 for call in MockState.calls))
        self.assertTrue(all(call["path"] == "/v1/chat/completions" for call in MockState.calls))
        self.assertTrue((plan_path.parent / "review.html").is_file())
        self.assertTrue((plan_path.parent / "review.csv").is_file())
        self.assertTrue((plan_path.parent / items[0]["preview"]).is_file())
        self.assertTrue((self.root / "raw" / "IMG_0002.mp4").is_file())
        self.assertFalse((self.root / "raw" / items[0]["new_name"]).exists())

        # A second preview reuses the cache and does not spend another model call.
        result = self.run_cli(
            "plan",
            str(self.root),
            "--base-url",
            self.base_url,
            "--model",
            "mock-vision",
            "--date-mode",
            "none",
            "--min-confidence",
            "0.5",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(len(MockState.calls), 2)
        plans = sorted((state / "plans").glob("*/plan.json"))
        self.assertEqual(len(plans), 2)
        new_plan = json.loads(self.latest_plan(state).read_text(encoding="utf-8"))
        self.assertTrue(all(item.get("cached") for item in new_plan["items"] if item["status"] == "ready"))

        result = self.run_cli("apply", str(plan_path))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue((self.root / "raw" / items[0]["new_name"]).is_file())
        self.assertTrue((self.root / "raw" / items[1]["new_name"]).is_file())
        self.assertFalse((self.root / "raw" / "IMG_0002.mp4").exists())
        self.assertFalse((self.root / "raw" / "IMG_0010.mp4").exists())
        self.assertGreater((self.root / "raw" / items[0]["new_name"]).stat().st_size, 0)
        materials_html = plan_path.parent / "materials.html"
        materials_csv = plan_path.parent / "materials.csv"
        self.assertTrue(materials_html.is_file())
        self.assertTrue(materials_csv.is_file())
        self.assertTrue((plan_path.parent / "review.csv").is_file())
        material_text = materials_html.read_text(encoding="utf-8")
        for expected_text in ("素材表", "景别", "影调", "暖黄明亮", "IMG_0002.mp4", items[0]["new_name"]):
            self.assertIn(expected_text, material_text)
        self.assertIn("tone", materials_csv.read_text(encoding="utf-8-sig").splitlines()[0])
        self.assertEqual(len(list((plan_path.parent / "thumbs").glob("*.jpg"))), 2)
        self.assertIn("打开素材文件夹", material_text)
        self.assertNotIn('target="_blank"', material_text)
        target_url = (self.root / "raw" / items[0]["new_name"]).resolve().as_uri()
        self.assertIn(html.escape(target_url, quote=True), material_text)
        folder_url = self.root.resolve().as_uri().rstrip("/") + "/"
        self.assertIn(html.escape(folder_url, quote=True), material_text)
        with materials_csv.open(encoding="utf-8-sig", newline="") as fh:
            material_rows = list(csv.DictReader(fh))
        self.assertEqual(material_rows[0]["current_filename_plain"], items[0]["new_name"])
        self.assertTrue(material_rows[0]["current_filename"].startswith("=HYPERLINK("))
        self.assertTrue(material_rows[0]["current_url"].startswith("file:///"))
        self.assertIn('HYPERLINK("file:///', material_rows[0]["source_filename"])

        # Existing outputs are managed and skipped; a new file continues the sequence.
        result = self.run_cli(
            "plan",
            str(self.root),
            "--base-url",
            self.base_url,
            "--model",
            "mock-vision",
            "--date-mode",
            "none",
            "--min-confidence",
            "0.5",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        plans = sorted((state / "plans").glob("*/plan.json"))
        managed_plan = json.loads(self.latest_plan(state).read_text(encoding="utf-8"))
        self.assertEqual(managed_plan["summary"]["already_managed"], 2)
        self.assertEqual(managed_plan["summary"]["ready"], 0)
        self.assertEqual(len(MockState.calls), 2)

        make_video(self.ffmpeg, self.root / "raw" / "IMG_0020.mp4", "green")
        result = self.run_cli(
            "plan",
            str(self.root),
            "--base-url",
            self.base_url,
            "--model",
            "mock-vision",
            "--date-mode",
            "none",
            "--min-confidence",
            "0.5",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(len(MockState.calls), 3)
        plans = sorted((state / "plans").glob("*/plan.json"))
        latest_plan = self.latest_plan(state)
        incremental = json.loads(latest_plan.read_text(encoding="utf-8"))
        ready = [item for item in incremental["items"] if item["status"] == "ready"]
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0]["sequence"], 3)
        self.assertEqual(
            ready[0]["new_name"],
            "素材_雪山-登山者-攀登_远景-仰拍-跟拍_0003.mp4",
        )
        result = self.run_cli("apply", str(latest_plan))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue((self.root / "raw" / ready[0]["new_name"]).is_file())

        # Undo the incremental run, then the original run.
        result = self.run_cli("undo", str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue((self.root / "raw" / "IMG_0020.mp4").is_file())
        self.assertTrue((self.root / "raw" / items[0]["new_name"]).is_file())
        history = json.loads((state / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(len(history["entries"]), 2)

        result = self.run_cli("undo", str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue((self.root / "raw" / "IMG_0002.mp4").is_file())
        self.assertTrue((self.root / "raw" / "IMG_0010.mp4").is_file())
        self.assertFalse((self.root / "raw" / items[0]["new_name"]).exists())
        history = json.loads((state / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(history["entries"], [])
        self.assertEqual(len(MockState.calls), 3)

    def test_doctor_reports_missing_provider_configuration(self) -> None:
        env = os.environ.copy()
        for key in (
            "CUTREADY_AI_API_KEY",
            "OPENAI_API_KEY",
            "CUTREADY_AI_BASE_URL",
            "CUTREADY_AI_MODEL",
            "CUTREADY_CONFIG",
            "CUTREADY_FFMPEG",
            "CUTREADY_FFPROBE",
        ):
            env.pop(key, None)
        env["PYTHONPATH"] = str(TOOL_ROOT)
        env["PYTHONUTF8"] = "1"
        env["CUTREADY_CONFIG"] = str(self.empty_config)
        result = subprocess.run(
            [sys.executable, "-m", "cutready", "doctor", "--root", str(self.root), "--json"],
            cwd=str(TOOL_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertTrue(report["ffmpeg"])
        self.assertTrue(report["ffprobe"])
        self.assertFalse(report["ready"])
        self.assertTrue(any("接口地址" in problem for problem in report["problems"]))

    def test_agent_sheets_and_offline_plan_without_provider(self) -> None:
        result = self.run_cli("sheets", str(self.root), "--sample-count", "9")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        state = self.root / ".cutready"
        manifest_path = max(
            (state / "analysis").glob("*/manifest.json"), key=lambda path: path.stat().st_mtime_ns
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["summary"]["sheet_ready"], 2)
        self.assertEqual(manifest["summary"]["error"], 0)
        self.assertTrue((manifest_path.parent / manifest["items"][0]["sheet"]).is_file())
        self.assertTrue((manifest_path.parent / manifest["items"][1]["sheet"]).is_file())
        self.assertEqual(len(MockState.calls), 0)

        analyses = {
            "schema_version": 1,
            "model": "test-agent-reader",
            "analyses": {
                manifest["items"][0]["media_key"]: RESPONSES[0],
                manifest["items"][1]["media_key"]: RESPONSES[1],
            },
        }
        analysis_path = self.case_dir / "analyses.json"
        analysis_path.write_text(json.dumps(analyses, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli(
            "plan",
            str(self.root),
            "--analysis-file",
            str(analysis_path),
            "--date-mode",
            "none",
            "--min-confidence",
            "0.5",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(len(MockState.calls), 0)
        plan_path = max(
            (state / "plans").glob("*/plan.json"), key=lambda path: path.stat().st_mtime_ns
        )
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(plan["options"]["analysis_mode"], "agent")
        self.assertEqual(plan["options"]["model"], "test-agent-reader")
        ready = [item for item in plan["items"] if item["status"] == "ready"]
        self.assertEqual(len(ready), 2)
        self.assertEqual(
            [item["new_name"] for item in ready],
            [
                "素材_咖啡馆-女子-推门_中景-平视-固定_0001.mp4",
                "素材_地铁站台-列车-进站_全景-平视-固定_0002.mp4",
            ],
        )
        result = self.run_cli("apply", str(plan_path))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue((self.root / "raw" / ready[0]["new_name"]).is_file())
        result = self.run_cli("materials", str(plan_path), "--analysis-file", str(analysis_path))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("素材表已生成", result.stdout)
        self.assertTrue((plan_path.parent / "materials.html").is_file())
        result = self.run_cli("undo", str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue((self.root / "raw" / "IMG_0002.mp4").is_file())


if __name__ == "__main__":
    unittest.main()
