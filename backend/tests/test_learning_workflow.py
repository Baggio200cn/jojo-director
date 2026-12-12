"""学习素材、3D草稿与二次渲染工作流离线测试。"""
import asyncio
import gc
import io
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("ARK_API_KEY", "test-dummy-key")
os.environ.setdefault("BJMOMA_API_KEY", "test-dummy-key")
os.environ.pop("ADMIN_USER", None)
os.environ.pop("ADMIN_PASS", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

from fastapi.testclient import TestClient
from app import config, db, executors, learning_import, model_gate
from app.gateway import ark as ark_gateway
from app.main import app
from app.render import michelson_3d

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  {'✓' if ok else '✗'} {name}" + (f": {detail}" if detail and not ok else ""))


def test_learning_upload(tmp: Path):
    assets = tmp / "assets"
    assets.mkdir()
    learning_import.ASSETS_DIR = assets
    client = TestClient(app)
    response = client.post("/api/projects/import/learning", files={
        "file": ("实验说明.md", "# 迈克尔逊实验\n观察分光和合束过程。".encode("utf-8"), "text/markdown")})
    check("学习素材上传返回200", response.status_code == 200, response.text[:200])
    result = response.json()
    graph = client.get(f"/api/projects/{result['project_id']}/graph").json()
    check("上传自动建项目并绑定来源", len(graph["nodes"]) == 1
          and graph["nodes"][0]["inputs"]["sourceText"].startswith("# 迈克尔逊实验"))
    manifest = db.jloads(db.get("projects", result["project_id"])["source_manifest"])
    check("来源版本与文本预览保留", manifest["sourceVersion"].startswith("sha256:")
          and "分光" in manifest["textPreview"])
    check("上传不自动发起模型任务", db.query("model_tasks") == [])
    bad = client.post("/api/projects/import/learning", files={"file": ("run.exe", b"MZ", "application/octet-stream")})
    check("可执行文件明确拒绝", bad.status_code == 400)
    client.close()


def test_3d_and_refine(tmp: Path):
    output = tmp / "draft.mp4"
    meta = michelson_3d.render(str(output), duration=4, fps=2)
    check("3D草稿实际生成", output.is_file() and output.stat().st_size > 1000
          and meta["projection"] == "3d_perspective" and meta["frames"] == 8)
    prompt = model_gate.video_prompt("doubao-seedance-2-5-flash-261115", "编辑视频：增强材质", "720p", -1,
                                     None, reference_video_url="https://example.com/draft.mp4")
    check("二次渲染使用adaptive和自动时长", "--ratio adaptive" in prompt and "--duration -1" in prompt)
    try:
        model_gate.video_prompt("doubao-seedance-2-0-mini-260615", "编辑", "720p", 5, None,
                                reference_video_url="https://example.com/draft.mp4")
        check("旧模型拒绝参考视频编辑", False)
    except ValueError:
        check("旧模型拒绝参考视频编辑", True)


def test_ark_edit_payload():
    calls = []
    original = ark_gateway._post_retry

    class FakeResponse:
        def json(self):
            return {"id": "cgt-edit"}

    async def fake_post(_client, _url, **kwargs):
        calls.append(kwargs["json"])
        return FakeResponse()

    ark_gateway._post_retry = fake_post
    try:
        adapter = ark_gateway.ArkAdapter()
        task = asyncio.run(adapter.video_create(
            "doubao-seedance-2-5-flash-261115", "编辑视频：增强材质",
            reference_video_url="https://example.com/draft.mp4", duration=-1))
        check("方舟返回编辑任务", task == "cgt-edit")
    finally:
        ark_gateway._post_retry = original
    check("参考视频与edit模式进入真实请求", calls[0]["omni_reference_task_type"] == "edit"
          and calls[0]["content"][-1]["role"] == "reference_video")


def test_agent_update():
    old_models, old_gw, old_db = config.AGENT_MODELS, executors._gw, db.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = str(Path(tmp) / "agent.db")
        db.init_db()
        db.insert("projects", {"id": "proj_agent", "title": "修改测试", "created_at": db.now(), "updated_at": db.now()})
        for nid in ("old_a", "old_b"):
            db.insert("canvas_nodes", {"id": nid, "project_id": "proj_agent", "type": "code_render",
                      "title": "旧节点", "inputs": "{}", "outputs": "{}", "status": "idle",
                      "created_at": db.now(), "updated_at": db.now()})

        class Adapter:
            async def chat(self, *_args, **_kwargs):
                return {"text": json.dumps({"reply": "已修改", "nodes": [], "edges": [], "run": [],
                    "updates": [{"id": "old_a", "title": "3D草稿", "inputs": {"template": "michelson_3d"}}],
                    "deletes": ["old_b"]}), "input_tokens": 1, "output_tokens": 1}

        config.AGENT_MODELS = [{"label": "测试", "provider": "moma", "model": "test"}]
        executors._gw = lambda _route: Adapter()
        try:
            result = asyncio.run(executors.run_agent("proj_agent", "修改旧节点并删除另一个", "test", False, []))
            check("助手更新不重复建节点", result["created"] == 0 and result["updated"] == 1 and result["deleted"] == 1)
            check("更新写入已有节点", db.get("canvas_nodes", "old_a")["title"] == "3D草稿"
                  and db.get("canvas_nodes", "old_b") is None)
        finally:
            config.AGENT_MODELS = old_models
            executors._gw = old_gw
            db.DB_PATH = old_db
            gc.collect()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        db.DB_PATH = str(Path(tmp) / "learning.db")
        db.init_db()
        test_learning_upload(Path(tmp))
        test_3d_and_refine(Path(tmp))
        test_ark_edit_payload()
        test_agent_update()
        gc.collect()


if __name__ == "__main__":
    main()
    print(f"\n通过 {len(PASS)}/{len(PASS) + len(FAIL)}")
    sys.exit(1 if FAIL else 0)
