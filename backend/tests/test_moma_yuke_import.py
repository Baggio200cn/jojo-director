"""MoMA 路由与驭课 ZIP 导入的离线契约测试。"""
import asyncio
import gc
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

os.environ.setdefault("ARK_API_KEY", "test-dummy-key")
os.environ.setdefault("BJMOMA_API_KEY", "test-dummy-key")
os.environ.pop("ADMIN_USER", None)
os.environ.pop("ADMIN_PASS", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from app import db, executors, yuke_import
from app.config import AGENT_MODELS
from app.gateway import ark as ark_gateway
from app.gateway import bjmoma as moma_gateway
from app.main import app

PASS, FAIL = [], []


def check(name, ok):
    (PASS if ok else FAIL).append(name)
    print(f"  {'✓' if ok else '✗'} {name}")


def package_zip(production_ready=True):
    plan = {
        "title": "PWM 调光原理",
        "goal": "解释占空比与亮度的关系",
        "shots": [
            {"id": 1, "seconds": 10, "method": "ai", "visual": "PWM 波形逐渐变化",
             "narration": "占空比改变，平均功率随之改变。", "prompt": "展示 PWM 波形",
             "sources": ["ppt-1"], "review": "核对占空比方向"},
            {"id": 2, "seconds": 5, "method": "teacher", "visual": "教师调节灯光",
             "narration": "观察灯光变化。", "prompt": "", "sources": ["video-1"],
             "review": "使用教师自有录屏"},
        ],
    }
    handoff = {
        "format": "yuke-micro-intro/v1", "course": "LED 驱动器", "lessonNumber": 1,
        "sourceVersion": "blueprint-v7", "sources": [
            {"id": "ppt-1", "type": "ppt_outline", "label": "课件", "version": "ppt-v3", "usable": True,
             "content": {"shouldNotBeDuplicated": True}},
        ],
        "plan": plan, "referenceFrames": [
            {"shot": 1, "edge": "首帧", "file": "分镜参考图/镜头01-首帧.png", "source": "教师审核构图", "productionReady": production_ready},
            {"shot": 1, "edge": "尾帧", "file": "分镜参考图/镜头01-尾帧.png", "source": "教师审核构图", "productionReady": production_ready},
        ], "videoGenerated": False,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("第1节/JOJO交接/JOJO-handoff.json", json.dumps(handoff, ensure_ascii=False))
        for edge in ("首帧", "尾帧"):
            zf.writestr(f"第1节/分镜参考图/镜头01-{edge}.png", b"\x89PNG\r\n\x1a\n" + edge.encode("utf-8"))
    return buf.getvalue()


async def test_moma_adapter():
    calls = []

    async def fake_request(method, url, body=None, stream_to=None):
        calls.append((method, url, body))
        if url.endswith("/chat/completions"):
            return {"model": "kimi-k3", "choices": [{"message": {"content": '{"ok":true}'}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 3}}
        return {"data": [{"url": "https://example.invalid/image.png"}], "usage": {}}

    original = moma_gateway._request
    moma_gateway._request = fake_request
    try:
        adapter = moma_gateway.BjmomaAdapter()
        chat = await adapter.chat("kimi-k3", [{"role": "user", "content": "test"}], json_mode=True)
        image = await adapter.image("doubao-seedream-5-0-260128", "PWM waveform")
    finally:
        moma_gateway._request = original
    check("MoMA chat OpenAI 兼容协议", chat["text"] == '{"ok":true}' and chat["reported_model"] == "kimi-k3")
    check("MoMA chat 使用 /v1 路径", calls[0][1].endswith("/v1/chat/completions"))
    check("MoMA image 使用独立图像路径", image["url"].endswith("image.png")
          and calls[1][1].endswith("/v1/images/generations"))


async def test_ark_video_prompts():
    original = ark_gateway._post_retry
    calls = []

    class FakeResponse:
        def json(self):
            return {"id": "cgt-test"}

    async def fake_post(_client, _url, **kwargs):
        calls.append(kwargs["json"])
        return FakeResponse()

    ark_gateway._post_retry = fake_post
    try:
        adapter = ark_gateway.ArkAdapter()
        await adapter.video_create("doubao-seedance-2-5-flash-261115", "test", "data:first", "data:last")
        await adapter.video_create("doubao-seedance-2-0-mini-260615", "test", "data:first", "data:last")
    finally:
        ark_gateway._post_retry = original
    text25 = calls[0]["content"][0]["text"]
    text20 = calls[1]["content"][0]["text"]
    check("Seedance 2.5 首尾帧省略 ratio", "--ratio" not in text25
          and "--resolution 480p" in text25 and "--duration 5" in text25)
    check("Seedance 2.0 首尾帧保留 ratio", "--ratio 16:9" in text20)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = str(Path(tmp) / "test.db")
        assets_dir = Path(tmp) / "assets"
        assets_dir.mkdir()
        yuke_import.ASSETS_DIR = assets_dir
        executors.ASSETS_DIR = assets_dir
        db.init_db()
        client = TestClient(app)
        content = package_zip()
        r = client.post("/api/projects/import/yuke", files={"file": ("lesson.zip", content, "application/zip")})
        check("ZIP 导入返回 200", r.status_code == 200)
        if r.status_code != 200:
            print(r.text)
            client.close()
            return
        result = r.json()
        pid = result["project_id"]
        check("导入两镜且不发起模型任务", result["shots"] == 2 and db.query("model_tasks") == [])
        graph = client.get(f"/api/projects/{pid}/graph").json()
        check("创建脚本、分镜与连线", len(graph["nodes"]) == 2 and len(graph["edges"]) == 1)
        storyboard = next(n for n in graph["nodes"] if n["type"] == "storyboard")
        shots = storyboard["outputs"]["storyboard"]["shots"]
        check("来源版本绑定", storyboard["outputs"]["storyboard"]["sourceVersion"] == "blueprint-v7")
        check("制作方式保留", shots[0]["sourceMethod"] == "ai" and shots[1]["sourceMethod"] == "teacher")
        check("包内首尾帧实际落盘", result["review"]["referenceFramesImported"] == 2
              and len(list(assets_dir.glob("*.png"))) == 2)
        check("首尾帧绑定到对应分镜", shots[0]["route_mode"] == "provided_frames"
              and shots[0]["ref_first_url"].startswith("/assets/")
              and shots[0]["ref_last_url"].startswith("/assets/"))
        check("路线与断言待复核", all(s["route_status"] == "needs_review" and s["assertion_status"] == "needs_review"
                                      for s in shots))
        expanded = client.post(f"/api/nodes/{storyboard['id']}/expand_storyboard", json={"domain": "general"})
        check("待复核镜头不能展开付费产线", expanded.status_code == 400)
        project = db.get("projects", pid)
        manifest = json.loads(project["source_manifest"])
        check("项目保存上游清单", manifest["sourceVersion"] == "blueprint-v7"
              and manifest["sources"][0]["id"] == "ppt-1")
        check("不重复存储上游正文", "content" not in manifest["sources"][0])
        for shot in shots:
            shot["route_status"] = "reviewed"
            shot["assertion_status"] = "reviewed"
        patched = client.patch(f"/api/nodes/{storyboard['id']}", json={"outputs": storyboard["outputs"]})
        check("复核状态可保存", patched.status_code == 200)
        expanded = client.post(f"/api/nodes/{storyboard['id']}/expand_storyboard", json={"domain": "general"})
        check("复核后可展开包内帧产线", expanded.status_code == 200)
        provided_nodes = [n for n in client.get(f"/api/projects/{pid}/graph").json()["nodes"]
                          if n["type"] == "image" and n["inputs"].get("use_ref_as_output") == "是"]
        check("展开后直接引用包内首尾帧", len(provided_nodes) == 2)
        for frame_node in provided_nodes:
            output = asyncio.run(executors._run_image(db.get("canvas_nodes", frame_node["id"])))
            check(f"{frame_node['title']}直用成功", output["engine"] == "ref_anchor"
                  and (assets_dir / output["asset_url"].split("/")[-1]).is_file())
        check("包内帧直用不调用图片模型", db.query("model_tasks") == [])
        check("执行器支持 ark 与 moma", executors._gw({"provider": "ark"}) is executors.ark
              and executors._gw({"provider": "moma"}) is executors.bjmoma)
        check("旧 bjmoma 路由兼容", executors._gw({"provider": "bjmoma"}) is executors.bjmoma)
        check("Agent 提供双供应商选项", {m["provider"] for m in AGENT_MODELS} == {"ark", "moma"})
        reference_only = client.post("/api/projects/import/yuke", files={
            "file": ("reference.zip", package_zip(production_ready=False), "application/zip")})
        reference_graph = client.get(f"/api/projects/{reference_only.json()['project_id']}/graph").json()
        reference_storyboard = next(n for n in reference_graph["nodes"] if n["type"] == "storyboard")
        reference_shot = reference_storyboard["outputs"]["storyboard"]["shots"][0]
        check("示意图默认只作参考不冒充成品帧", reference_shot["ref_first_url"].startswith("/assets/")
              and reference_shot.get("route_mode") != "provided_frames")
        bad = client.post("/api/projects/import/yuke", files={"file": ("bad.zip", b"not-a-zip", "application/zip")})
        check("非法 ZIP 明确拒绝", bad.status_code == 400)
        asyncio.run(test_moma_adapter())
        asyncio.run(test_ark_video_prompts())
        client.close()
        gc.collect()


if __name__ == "__main__":
    main()
    print(f"\n通过 {len(PASS)}/{len(PASS) + len(FAIL)}")
    sys.exit(1 if FAIL else 0)
