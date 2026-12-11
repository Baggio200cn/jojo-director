"""P0/P1 治理离线测试：黄金契约、模型准入、能力路由与可回滚发布。"""
import asyncio
import gc
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("ARK_API_KEY", "test-dummy-key")
os.environ.setdefault("BJMOMA_API_KEY", "test-dummy-key")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from app import config, course_context, db, error_guidance, executors, feedback_release, golden_eval, model_gate

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  {'✓' if ok else '✗'} {name}" + (f": {detail}" if detail and not ok else ""))


def raises(fn, text):
    try:
        fn()
        return False
    except ValueError as exc:
        return text in str(exc)


def test_golden_and_models():
    cases = golden_eval.load_cases()
    check("黄金集恰好20个唯一场景", len(cases) == 20 and len({case["id"] for case in cases}) == 20)
    flash = "doubao-seedance-2-5-flash-261115"
    mini = "doubao-seedance-2-0-mini-260615"
    check("Seedance 2.5 首尾帧省略 ratio", "--ratio" not in model_gate.video_prompt(flash, "动作", "720p", 5, "first"))
    check("Seedance 2.0 mini 保留 ratio", "--ratio 16:9" in model_gate.video_prompt(mini, "动作", "720p", 5, "first"))
    check("Flash 1080p 在付费前拒绝", raises(lambda: model_gate.video_prompt(flash, "动作", "1080p", 5, None), "不支持"))
    check("Seedance 2.5 支持官方30秒且拒绝31秒", "--duration 30" in model_gate.video_prompt(flash, "动作", "720p", 30, None)
          and raises(lambda: model_gate.video_prompt(flash, "动作", "720p", 31, None), "4–30"))
    check("Seedance 2.0 仍限制15秒", raises(lambda: model_gate.video_prompt(mini, "动作", "720p", 30, None), "4–15"))
    check("未登记模型在付费前拒绝", raises(lambda: model_gate.video_prompt("unknown-model", "动作", "720p", 5, None), "未登记"))
    contract = model_gate.admission_report(flash)
    evidenced = model_gate.admission_report(flash, {"succeeded": True, "assetUrl": "/assets/a.mp4", "resolution": "720p"})
    wrong = model_gate.admission_report(flash, {"succeeded": True, "assetUrl": "/assets/a.mp4", "resolution": "1080p"})
    check("参数契约不等于真实生成准入", contract["contractPassed"] and not contract["admitted"] and not contract["evidencePassed"])
    check("真实成功证据才能准入", evidenced["admitted"] and not wrong["admitted"])


def test_media_contracts():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "one-second.mp4"
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1",
                        "-pix_fmt", "yuv420p", str(path)], capture_output=True, check=True)
        case = {"id": "TEST-DURATION", "asset": str(path), "expected": "pass",
                "engine": "ai", "minSeconds": 0.8, "maxSeconds": 1.2}
        result = golden_eval.evaluate_case(case)
        check("ffmpeg 一秒素材时长契约", result["status"] == "pass" and 0.9 <= result["duration"] <= 1.1)
        too_short = golden_eval.evaluate_case({**case, "minSeconds": 2})
        check("时长不足被识别", too_short["assetStatus"] == "fail" and too_short["status"] == "fail")
        static = golden_eval.evaluate_case({**case, "expected": "reject", "engine": "frame_sequence",
                                            "forbiddenEngines": ["frame_sequence"]})
        check("人体动作静态淡化被判定为拒绝", static["assetStatus"] == "fail" and static["status"] == "pass"
              and any(item["type"] == "engine" and not item["pass"] for item in static["checks"]))


def test_routes_and_context():
    human = course_context.route_for_scene({"motion": "学生站立后连续下蹲并抱膝"})
    deterministic = course_context.route_for_scene({"visual": "PWM 占空比波形逐渐变化"})
    static = course_context.route_for_scene({"visual": "课程封面静态展示"})
    check("能力路由区分动作、确定性图形和静态展示", human["engine"] == "ai"
          and deterministic["route"] == "code_render" and static["engine"] == "frame_sequence")
    old_db = db.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = str(Path(tmp) / "context.db")
        db.init_db()
        pid = "proj_context"
        now = db.now()
        db.insert("projects", {"id": pid, "title": "安全课", "source_manifest": json.dumps({
            "course": "科学安全", "lessonNumber": 1, "sourceVersion": "v3", "sources": [{"id": "teacher"}],
        }, ensure_ascii=False), "created_at": now, "updated_at": now})
        db.insert("canvas_nodes", {"id": "script_context", "project_id": pid, "type": "script", "inputs": "{}",
                  "outputs": json.dumps({"script": {"segments": [{"index": 1, "narration": "听到雷声要下蹲", "seconds": 5}]}}, ensure_ascii=False),
                  "status": "succeeded", "created_at": now, "updated_at": now})
        storyboard = {"storyboard": {"shots": [{"id": 1, "seconds": 5, "visual": "学生防雷",
                      "motion": "旧动作", "assertions": [{"text": "连续下蹲", "phase": "video"}]}]}}
        db.insert("canvas_nodes", {"id": "sb_context", "project_id": pid, "type": "storyboard", "inputs": "{}",
                  "outputs": json.dumps(storyboard, ensure_ascii=False), "status": "succeeded", "created_at": now, "updated_at": now})
        db.insert("canvas_nodes", {"id": "video_context", "project_id": pid, "type": "video", "title": "镜头1",
                  "inputs": json.dumps({"shot_index": 1, "prompt": "残留提示词", "engine": "frame_sequence", "resolution": "1080p"}),
                  "outputs": "{}", "status": "idle", "created_at": now, "updated_at": now})
        db.insert("canvas_nodes", {"id": "qc_context", "project_id": pid, "type": "qc", "title": "镜头1视频质检",
                  "inputs": json.dumps({"shot_index": 1, "assertions": []}), "outputs": "{}", "status": "idle",
                  "created_at": now, "updated_at": now})
        context = course_context.build_course_context(pid)
        check("统一上下文绑定课程来源和口播", context["course"] == "科学安全" and context["sourceVersion"] == "v3"
              and context["scenes"][0]["narration"] == "听到雷声要下蹲")
        storyboard["storyboard"]["shots"][0]["motion"] = "先站立，再连续下蹲并抱膝"
        db.update("canvas_nodes", "sb_context", {"outputs": json.dumps(storyboard, ensure_ascii=False)})
        synced = course_context.sync_project_nodes(pid)
        video = db.jloads(db.get("canvas_nodes", "video_context")["inputs"])
        qc = db.jloads(db.get("canvas_nodes", "qc_context")["inputs"])
        check("上下文同步清除旧提示词并修正路线", synced["updatedCount"] == 2
              and video["prompt"] == "先站立，再连续下蹲并抱膝" and video["engine"] == "ai" and video["resolution"] == "720p")
        check("上下文同步刷新视频断言", qc["assertions"][0]["text"] == "连续下蹲")
        db.DB_PATH = old_db
        gc.collect()


def test_error_guidance():
    privacy = error_guidance.error_guidance("InputImageSensitiveContentDetected.PrivacyInformation: may contain real person")
    endpoint = error_guidance.error_guidance("InvalidEndpoint.ClosedEndpoint")
    resolution = error_guidance.error_guidance("contents[0].text.resolution is not valid: not supported")
    check("隐私错误给出换帧建议", privacy["summary"] == "输入图片未通过真人隐私审核"
          and not privacy["retryable"] and any("三维数字人" in item for item in privacy["suggestions"]))
    check("请求 ID 数字不会误判隐私错误为网络故障", error_guidance.classify_error(
        "InputImageSensitiveContentDetected.PrivacyInformation Request id: 021500500") == "content")
    check("关闭 EP 与分辨率错误分类", "接入点" in endpoint["summary"] and "720p" in resolution["suggestions"][0])
    old_db = db.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = str(Path(tmp) / "errors.db")
        db.init_db()
        db.insert("projects", {"id": "proj_error", "title": "错误提示", "created_at": db.now(), "updated_at": db.now()})
        db.insert("canvas_nodes", {"id": "node_error", "project_id": "proj_error", "type": "video",
                  "inputs": "{}", "outputs": json.dumps({"error": "InputImageSensitiveContentDetected.PrivacyInformation: may contain real person", "error_class": "content"}),
                  "status": "failed", "created_at": db.now(), "updated_at": db.now()})
        from app.main import get_graph, get_node
        graph_out = next(node for node in get_graph("proj_error")["nodes"] if node["id"] == "node_error")["outputs"]
        node_out = get_node("node_error")["outputs"]
        check("历史错误在画布接口自动补充中文建议", graph_out["error_summary"] == privacy["summary"]
              and node_out["error_suggestions"] and "may contain real person" in node_out["error"])
        db.DB_PATH = old_db
        gc.collect()


def test_agent_fallback():
    check("可用 DeepSeek 为默认助手", config.AGENT_MODELS[0]["model"] == "deepseek-v4-pro-fy")
    check("默认配置移除已关闭火山 EP", all(item["model"] != "ep-m-20260628072122-2qpsz" for item in config.AGENT_MODELS)
          and config.ROUTES["research"]["model"] == "doubao-seed-2-1-pro-260628")
    old_models = config.AGENT_MODELS
    old_gw = executors._gw
    old_db = db.DB_PATH
    broken = {"label": "失效火山端点", "provider": "ark", "model": "ep-closed"}
    working = {"label": "MoMA · DeepSeek V4 Pro", "provider": "moma", "model": "deepseek-v4-pro-fy"}

    class BrokenAdapter:
        async def chat(self, *_args, **_kwargs):
            raise RuntimeError("方舟接口错误 InvalidEndpoint.ClosedEndpoint: endpoint closed Request id: secret-request")

    class WorkingAdapter:
        async def chat(self, *_args, **_kwargs):
            return {"text": '{"nodes":[],"edges":[],"run":[],"reply":"镜头可以拆分"}',
                    "input_tokens": 3, "output_tokens": 2, "reported_model": "deepseek-v4-pro"}

    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = str(Path(tmp) / "agent.db")
        db.init_db()
        db.insert("projects", {"id": "proj_agent", "title": "助手测试", "created_at": db.now(), "updated_at": db.now()})
        config.AGENT_MODELS = [broken, working]
        executors._gw = lambda route: BrokenAdapter() if route["provider"] == "ark" else WorkingAdapter()
        try:
            result = asyncio.run(executors.run_agent("proj_agent", "镜头超过10秒怎么办", "ep-closed", False, []))
            check("失效端点自动切换可用模型", result["fallback"] and result["model"]["model"] == working["model"])
            check("助手回复明示实际切换", "已切换" in result["reply"] and "镜头可以拆分" in result["reply"]
                  and "secret-request" not in result["reply"])
        finally:
            config.AGENT_MODELS = old_models
            executors._gw = old_gw
            db.DB_PATH = old_db
            gc.collect()


def test_feedback_release():
    old = {name: getattr(feedback_release, name) for name in ("STATE_DIR", "STATE_PATH", "PUBLISHED_PATH", "HISTORY_PATH")}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        feedback_release.STATE_DIR = root
        feedback_release.STATE_PATH = root / "candidates.json"
        feedback_release.PUBLISHED_PATH = root / "_published.yaml"
        feedback_release.HISTORY_PATH = root / "history.json"
        try:
            candidate = feedback_release.create_candidate("general", [{"id": "F-1", "check": "动作必须连续"}])
            check("未经评测不能发布", raises(lambda: feedback_release.publish_candidate(candidate["id"], "教师A"), "先通过"))
            evaluated = feedback_release.evaluate_candidate(candidate["id"], runner=lambda: {
                "version": "golden-v1", "caseCount": 20, "passed": 20, "failed": 0, "manual": 0, "cases": [],
            })
            check("候选评测结果留痕", evaluated["status"] == "evaluated" and evaluated["report"]["caseCount"] == 20)
            check("评测通过仍必须人工审核", raises(lambda: feedback_release.publish_candidate(candidate["id"], ""), "审核人"))
            published = feedback_release.publish_candidate(candidate["id"], "教师A")
            check("审核后可发布版本", published["version"] == 1 and feedback_release._published()["domains"]["general"][0]["id"] == "F-1")
            rolled = feedback_release.rollback("教师B")
            check("发布后可整版回滚", rolled["toVersion"] == 0 and not feedback_release.PUBLISHED_PATH.exists())
        finally:
            for name, value in old.items():
                setattr(feedback_release, name, value)


if __name__ == "__main__":
    print("═══ P0/P1 治理测试 ═══")
    test_golden_and_models()
    test_media_contracts()
    test_routes_and_context()
    test_error_guidance()
    test_agent_fallback()
    test_feedback_release()
    print(f"\n通过 {len(PASS)}/{len(PASS) + len(FAIL)}")
    sys.exit(1 if FAIL else 0)
