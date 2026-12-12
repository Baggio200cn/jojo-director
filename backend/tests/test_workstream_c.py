# -*- coding: utf-8 -*-
"""工作流 C 冒烟测试：不调用任何外部 API，零成本。
用法：cd backend && python tests/test_workstream_c.py

覆盖：
  C1  compose 排序契约 clip_order_key（shot_index → 上游帧 shot_index → 标题镜头N → 画布行序）
  C2  执行器注册表（10 类型齐全 + sim_import 占位报错 + 未知类型报错）
  C3  配对帧质检（首帧→尾帧送审顺序 + 静态图过滤视频/口播断言）
  C4  逐镜配音时间轴（按画面补停顿 + 字幕不占无配音时段）
  C5  确定性首尾帧序列（10秒本地视频 + 双帧契约）
  C6  完整合成（逐镜配音 + 自定义音乐 + 字幕 + 音轨）
  C7  lifespan 启动（import 期无 DB 副作用；TestClient 启动后 health 通过 + 卡死节点复位）
"""
import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 冒烟测试不调外部 API：用占位 Key 让适配器通过初始化（真实 Key 在部署机 .env，不入库）
os.environ.setdefault("ARK_API_KEY", "test-dummy-key")
os.environ.setdefault("BJMOMA_API_KEY", "test-dummy-key")

from app import db, executors  # noqa: E402

db.init_db()  # 测试用库为克隆仓库内的全新空库（生产库在部署机，不受影响）

PASS, FAIL = [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'✓' if ok else '✗'} {name}" + (f": {detail}" if detail and not ok else ""))


def mk_project(tag: str) -> str:
    pid = db.new_id("proj")
    db.insert("projects", {"id": pid, "title": f"C组测试-{tag}", "status": "draft",
                           "created_at": db.now(), "updated_at": db.now()})
    return pid


def mk_node(pid: str, type_: str, title: str = "", inputs: dict | None = None,
            x: float = 0, y: float = 0, status: str = "idle") -> str:
    nid = db.new_id("node")
    db.insert("canvas_nodes", {
        "id": nid, "project_id": pid, "type": type_, "title": title,
        "position_x": x, "position_y": y,
        "inputs": json.dumps(inputs or {}, ensure_ascii=False),
        "outputs": "{}", "status": status,
        "created_at": db.now(), "updated_at": db.now()})
    return nid


def mk_edge(pid: str, src: str, tgt: str) -> None:
    db.insert("canvas_edges", {"id": db.new_id("edge"), "project_id": pid,
                               "source_node_id": src, "target_node_id": tgt,
                               "source_handle": "output", "target_handle": "input"})


def cleanup(pid: str) -> None:
    with db._conn() as c:
        for tbl in ("canvas_nodes", "canvas_edges", "model_tasks", "assets"):
            c.execute(f"DELETE FROM {tbl} WHERE project_id=?", (pid,))
        c.execute("DELETE FROM projects WHERE id=?", (pid,))


# ── C1：clip_order_key 四级契约 ─────────────────────────────
def test_clip_order() -> None:
    pid = mk_project("排序")
    try:
        # ① 自身带 shot_index（最高优先，哪怕标题写着镜头9）
        n1 = mk_node(pid, "video", "镜头9", {"shot_index": 1}, x=999, y=999)
        # ③ 只有标题"镜头N"
        n3 = mk_node(pid, "video", "镜头2", {}, x=10, y=0)
        # ② 自身不带，上游图像节点带 shot_index=3
        img3 = mk_node(pid, "image", "", {"shot_index": 3})
        n2 = mk_node(pid, "video", "", {}, x=5, y=0)
        mk_edge(pid, img3, n2)
        # ④ 全裸节点按画布行序(y,x)
        n4 = mk_node(pid, "video", "", {}, x=0, y=7)
        ordered = sorted([n4, n3, n2, n1],
                         key=lambda i: executors.clip_order_key(db.get("canvas_nodes", i)))
        titles = [db.get("canvas_nodes", i)["id"] for i in ordered]
        check("C1 四级排序契约", titles == [n1, n3, n2, n4],
              f"实际顺序={titles}，期望={[n1, n3, n2, n4]}")
    finally:
        cleanup(pid)


# ── C2：执行器注册表 ────────────────────────────────────────
def test_registry() -> None:
    expect = {"script", "storyboard", "image", "video", "code_render",
              "compose", "qc", "ref_video", "enhance", "tts", "sim_import"}
    check("C2 注册表类型齐全", expect <= set(executors.EXECUTORS),
          f"缺 {expect - set(executors.EXECUTORS)}")

    pid = mk_project("注册表")
    try:
        # sim_import 占位：执行应失败并带"占位"说明，状态回 failed
        nid = mk_node(pid, "sim_import")
        try:
            asyncio.run(executors.execute_node(nid))
            check("C2 sim_import 占位报错", False, "未抛异常")
        except Exception as e:
            out = db.jloads(db.get("canvas_nodes", nid)["outputs"])
            check("C2 sim_import 占位报错", "占位" in str(e) and "ref_video" in str(e)
                  and db.get("canvas_nodes", nid)["status"] == "failed"
                  and "error" in out, str(e)[:80])
        # 未知类型：明确报错而非静默
        nid2 = mk_node(pid, "not_a_type")
        try:
            asyncio.run(executors.execute_node(nid2))
            check("C2 未知类型报错", False, "未抛异常")
        except Exception as e:
            check("C2 未知类型报错", "暂不支持" in str(e), str(e)[:80])
    finally:
        cleanup(pid)


# ── C3：配对帧质检的图片顺序与断言阶段 ──────────────────────
def test_pair_qc_contract() -> None:
    pid = mk_project("配对质检")
    first = mk_node(pid, "image", "镜头1·首帧", {"shot_index": 1}, status="succeeded")
    last = mk_node(pid, "image", "镜头1·尾帧", {"shot_index": 1}, status="succeeded")
    qc = mk_node(pid, "qc", "镜头1·尾帧质检", {
        "domain": "general", "pair_first_node": first,
        "assertions": [{"text": "教师先给手势，学生随后完成动作"}, "尾帧双脚并拢", "蹲姿被表述为临时减负姿势"],
    })
    mk_edge(pid, last, qc)
    db.update("canvas_nodes", first, {"outputs": json.dumps({"asset_url": "/assets/first.png"})})
    db.update("canvas_nodes", last, {"outputs": json.dumps({"asset_url": "/assets/last.png", "qc": "legacy"})})
    captured = []
    original_chat = executors._chat_json
    original_data_uri = executors._asset_to_data_uri

    async def fake_chat(_route, messages, **_kwargs):
        captured.extend(messages)
        return {"results": []}, {"input_tokens": 1, "output_tokens": 1, "reported_model": "fake"}

    executors._chat_json = fake_chat
    executors._asset_to_data_uri = lambda url: url
    try:
        asyncio.run(executors._run_qc(db.get("canvas_nodes", qc)))
        content = captured[-1]["content"]
        images = [item["image_url"]["url"] for item in content if item["type"] == "image_url"]
        prompt = content[0]["text"]
        check("C3 配对质检先发首帧再发尾帧", images == ["/assets/first.png", "/assets/last.png"],
              f"实际={images}")
        check("C3 静态图过滤视频与口播断言", "教师先给手势" not in prompt
              and "蹲姿被表述" not in prompt and "尾帧双脚并拢" in prompt)
    finally:
        executors._chat_json = original_chat
        executors._asset_to_data_uri = original_data_uri
        cleanup(pid)


def test_video_qc_reference_labels() -> None:
    pid = mk_project("视频参考帧")
    first = mk_node(pid, "image", "首帧", status="succeeded")
    last = mk_node(pid, "image", "尾帧", status="succeeded")
    video = mk_node(pid, "video", "视频", {"first_frame_node": first, "last_frame_node": last}, status="succeeded")
    qc = mk_node(pid, "qc", "视频质检", {"domain": "general", "assertions": ["尾帧双脚并拢"]})
    mk_edge(pid, video, qc)
    db.update("canvas_nodes", first, {"outputs": json.dumps({"asset_url": "/assets/first.png"})})
    db.update("canvas_nodes", last, {"outputs": json.dumps({"asset_url": "/assets/last.png"})})
    path = executors.ASSETS_DIR / "c_qc_video.mp4"
    db.update("canvas_nodes", video, {"outputs": json.dumps({"asset_url": "/assets/c_qc_video.mp4"})})
    captured = []
    original_chat = executors._chat_json
    original_data_uri = executors._asset_to_data_uri

    async def fake_chat(_route, messages, **_kwargs):
        captured.extend(messages)
        return {"results": []}, {"input_tokens": 1, "output_tokens": 1, "reported_model": "fake"}

    executors._chat_json = fake_chat
    executors._asset_to_data_uri = lambda url: url
    try:
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1",
                        "-pix_fmt", "yuv420p", str(path)], capture_output=True, check=True)
        asyncio.run(executors._run_qc(db.get("canvas_nodes", qc)))
        content = captured[-1]["content"]
        images = [item["image_url"]["url"] for item in content if item["type"] == "image_url"]
        check("C3 视频参考首帧不参与动作次序", content[-4]["type"] == "text"
              and "不属于视频抽帧" in content[-4]["text"] and images[-2] == "/assets/first.png")
        check("C3 视频参考尾帧不参与动作次序", content[-2]["type"] == "text"
              and "不属于视频抽帧" in content[-2]["text"] and images[-1] == "/assets/last.png")
    finally:
        executors._chat_json = original_chat
        executors._asset_to_data_uri = original_data_uri
        path.unlink(missing_ok=True)
        for extracted in executors.ASSETS_DIR.glob(f"qcframe_{qc}_*.jpg"):
            extracted.unlink(missing_ok=True)
        cleanup(pid)


# ── C4：逐镜配音时间轴与字幕时长 ────────────────────────────
def test_voice_timeline() -> None:
    pid = mk_project("逐镜配音")
    compose = mk_node(pid, "compose")
    created = []
    try:
        videos = []
        for shot in (1, 2):
            video = executors.ASSETS_DIR / f"c_voice_{shot}.mp4"
            voice = executors.ASSETS_DIR / f"c_voice_{shot}.mp3"
            created += [video, voice]
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=5",
                            "-pix_fmt", "yuv420p", str(video)], capture_output=True, check=True)
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=duration=2", str(voice)],
                           capture_output=True, check=True)
            tts = mk_node(pid, "tts", f"镜头{shot}配音", {"shot_index": shot}, status="succeeded")
            db.update("canvas_nodes", tts, {"outputs": json.dumps({"asset_url": f"/assets/{voice.name}"})})
            videos.append(str(video))
        timeline, durations = executors._voice_plan(db.get("canvas_nodes", compose), videos, [1, 2], "c_voice")
        created.append(Path(timeline))
        check("C4 配音按镜头停顿并覆盖全部画面", abs(executors._media_duration(timeline) - 10) < 0.2
              and durations == {1: 2.0, 2: 2.0}, f"实际={executors._media_duration(timeline)}")
        srt = executors._build_srt({"segments": [
            {"seconds": 5, "narration": "第一句。"}, {"seconds": 5, "narration": "第二句。"},
        ]}, 10, durations)
        check("C4 字幕不占无配音停顿", "00:00:00,000 --> 00:00:01,950" in srt
              and "00:00:05,000 --> 00:00:06,950" in srt, srt)
    finally:
        for path in created:
            Path(path).unlink(missing_ok=True)
        cleanup(pid)


# ── C5：确定性首尾帧序列视频 ────────────────────────────────
def test_frame_sequence() -> None:
    pid = mk_project("首尾帧序列")
    first = executors.ASSETS_DIR / "c_sequence_first.png"
    last = executors.ASSETS_DIR / "c_sequence_last.png"
    output = None
    try:
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=1280x720", "-frames:v", "1", str(first)], capture_output=True, check=True)
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=red:s=1280x720", "-frames:v", "1", str(last)], capture_output=True, check=True)
        node = mk_node(pid, "video", "镜头1·视频")
        result = asyncio.run(executors._run_frame_sequence(db.get("canvas_nodes", node), {
            "first_frame_url": "/assets/c_sequence_first.png", "last_frame_url": "/assets/c_sequence_last.png",
        }))
        output = executors.ASSETS_DIR / result["asset_url"].split("/")[-1]
        check("C5 首尾帧序列输出10秒", abs(executors._media_duration(str(output)) - 10) < 0.2
              and result["engine"] == "frame_sequence" and output.is_file())
        check("C5 首尾帧序列使用本地免费引擎", result["resolution"] == "1280x720"
              and len(result["source_frames"]) == 2)
    finally:
        first.unlink(missing_ok=True)
        last.unlink(missing_ok=True)
        if output:
            output.unlink(missing_ok=True)
        cleanup(pid)


# ── C6：完整合成的配音与自定义音乐混合 ──────────────────────
def test_compose_audio_mix() -> None:
    pid = mk_project("完整音频合成")
    compose = mk_node(pid, "compose", inputs={
        "burn_subtitles": "是", "bgm": "舒缓垫乐", "bgm_url": "/assets/c_compose_bgm.mp4", "shot_duration": 2,
    })
    created = []
    try:
        for shot in (1, 2):
            video = executors.ASSETS_DIR / f"c_compose_{shot}.mp4"
            voice = executors.ASSETS_DIR / f"c_compose_voice_{shot}.mp3"
            created += [video, voice]
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1",
                            "-pix_fmt", "yuv420p", str(video)], capture_output=True, check=True)
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=duration=0.5", str(voice)],
                           capture_output=True, check=True)
            video_node = mk_node(pid, "video", f"镜头{shot}", {"shot_index": shot}, status="succeeded")
            db.update("canvas_nodes", video_node, {"outputs": json.dumps({"asset_url": f"/assets/{video.name}"})})
            mk_edge(pid, video_node, compose)
            tts = mk_node(pid, "tts", f"镜头{shot}配音", {"shot_index": shot}, status="succeeded")
            db.update("canvas_nodes", tts, {"outputs": json.dumps({"asset_url": f"/assets/{voice.name}", "duration": 0.5})})
        script = mk_node(pid, "script", status="succeeded")
        db.update("canvas_nodes", script, {"outputs": json.dumps({"script": {"segments": [
            {"seconds": 1, "narration": "第一句。"}, {"seconds": 1, "narration": "第二句。"},
        ]}})})
        bgm = executors.ASSETS_DIR / "c_compose_bgm.mp4"
        created.append(bgm)
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1",
                        "-f", "lavfi", "-i", "sine=duration=1", "-shortest", str(bgm)],
                       capture_output=True, check=True)
        result = asyncio.run(executors._run_compose(db.get("canvas_nodes", compose)))
        output = executors.ASSETS_DIR / result["asset_url"].split("/")[-1]
        created.append(output)
        check("C6 完整合成混入逐镜配音和自定义音乐", "已混入配音+BGM" in result["note"]
              and abs(executors._media_duration(str(output)) - 4) < 0.2
              and executors._has_audio(str(output)), f"{result['note']}，时长={executors._media_duration(str(output))}")
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                                "-show_entries", "stream=sample_rate,channels", "-of", "json", str(output)],
                               capture_output=True, text=True, check=True)
        audio = json.loads(probe.stdout)["streams"][0]
        check("C6 成片音轨为48kHz双声道", audio["sample_rate"] == "48000" and audio["channels"] == 2,
              f"实际={audio}")
    finally:
        for path in created:
            Path(path).unlink(missing_ok=True)
        cleanup(pid)


# ── C7：lifespan 启动 ───────────────────────────────────────
def test_lifespan() -> None:
    from fastapi.testclient import TestClient
    from app.main import app
    # 埋一个卡死节点，验证 lifespan 启动自愈把它复位
    pid = mk_project("lifespan")
    nid = mk_node(pid, "script", status="running")
    try:
        with TestClient(app) as client:
            r = client.get("/api/health")
            check("C7 lifespan 启动 + health", r.status_code == 200 and r.json().get("ok"))
        n = db.get("canvas_nodes", nid)
        out = db.jloads(n["outputs"])
        check("C7 卡死节点启动复位", n["status"] == "failed" and "中断" in out.get("error", ""))
    finally:
        cleanup(pid)


if __name__ == "__main__":
    print("═══ 工作流 C 冒烟测试 ═══")
    test_clip_order()
    test_registry()
    test_pair_qc_contract()
    test_video_qc_reference_labels()
    test_voice_timeline()
    test_frame_sequence()
    test_compose_audio_mix()
    test_lifespan()
    print(f"\n通过 {len(PASS)}/{len(PASS) + len(FAIL)}")
    sys.exit(1 if FAIL else 0)
