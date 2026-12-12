"""驭课微课制作包导入：只生成可审候选，不触发模型或付费媒体任务。"""
import hashlib
import io
import json
import zipfile
from pathlib import Path, PurePosixPath

from . import db
from .config import ASSETS_DIR

FORMAT = "yuke-micro-intro/v1"
MAX_ZIP_BYTES = 60 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_SHOTS = 50
MAX_TOTAL_SECONDS = 900
MAX_FRAME_BYTES = 20 * 1024 * 1024
FRAME_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
METHODS = {"teacher", "slide", "ai", "jojo"}


def _text(value, label: str, limit: int, required: bool = True) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ValueError(f"{label}不能为空")
    if len(text) > limit:
        raise ValueError(f"{label}超过 {limit} 字限制")
    return text


def read_package(content: bytes) -> dict:
    if not content or len(content) > MAX_ZIP_BYTES:
        raise ValueError("制作包为空或超过 60MB 限制")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ValueError("请上传驭课导出的 ZIP 制作包") from exc
    with archive:
        entries = [x for x in archive.infolist()
                   if x.filename.rstrip("/").endswith("JOJO-handoff.json")]
        if len(entries) != 1:
            raise ValueError("制作包应且只应包含一份 JOJO-handoff.json；多课次包请分课导入")
        entry = entries[0]
        if entry.file_size > MAX_JSON_BYTES:
            raise ValueError("交接 JSON 超过 8MB 限制")
        try:
            data = json.loads(archive.read(entry).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("交接 JSON 无法读取") from exc
        package = normalize(data)
        package["referenceFrames"] = _read_reference_frames(
            archive, entry, data.get("referenceFrames") or [],
            {shot["sourceShotId"] for shot in package["shots"]})
    return package


def _read_reference_frames(archive: zipfile.ZipFile, handoff: zipfile.ZipInfo,
                           frames: list, shot_ids: set[int]) -> list[dict]:
    if not isinstance(frames, list) or len(frames) > 100:
        raise ValueError("参考帧清单无效")
    names = {info.filename for info in archive.infolist() if not info.is_dir()}
    handoff_path = PurePosixPath(handoff.filename)
    package_root = handoff_path.parent.parent if handoff_path.parent.name == "JOJO交接" else handoff_path.parent
    normalized = []
    seen = set()
    for index, frame in enumerate(frames, start=1):
        if not isinstance(frame, dict):
            raise ValueError(f"参考帧 {index} 格式无效")
        shot = frame.get("shot")
        edge = frame.get("edge")
        if not isinstance(shot, int) or shot not in shot_ids or edge not in ("首帧", "尾帧"):
            raise ValueError(f"参考帧 {index} 的镜头或帧类型无效")
        if (shot, edge) in seen:
            raise ValueError(f"镜头 {shot} 的{edge}重复")
        seen.add((shot, edge))
        raw_path = _text(frame.get("file"), f"镜头 {shot}{edge}路径", 500)
        path = PurePosixPath(raw_path)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"镜头 {shot}{edge}路径不安全")
        candidates = (str(path), str(package_root / path))
        filename = next((name for name in candidates if name in names), "")
        if not filename:
            raise ValueError(f"镜头 {shot}{edge}文件不存在：{raw_path}")
        suffix = Path(filename).suffix.lower()
        info = archive.getinfo(filename)
        if suffix not in FRAME_SUFFIXES or info.file_size > MAX_FRAME_BYTES:
            raise ValueError(f"镜头 {shot}{edge}须为不超过 20MB 的 PNG/JPEG/WebP 图片")
        content = archive.read(info)
        valid_signature = ((suffix == ".png" and content.startswith(b"\x89PNG\r\n\x1a\n"))
                           or (suffix in (".jpg", ".jpeg") and content.startswith(b"\xff\xd8\xff"))
                           or (suffix == ".webp" and content.startswith(b"RIFF") and content[8:12] == b"WEBP"))
        if not valid_signature:
            raise ValueError(f"镜头 {shot}{edge}文件内容与图片格式不符")
        normalized.append({
            "shot": shot, "edge": edge, "suffix": suffix, "content": content,
            "source": _text(frame.get("source"), "参考帧来源", 500, required=False),
            "productionReady": frame.get("productionReady") is True,
            "contentHash": "sha256:" + hashlib.sha256(content).hexdigest(),
        })
    return normalized


def normalize(data: dict) -> dict:
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError(f"仅支持 {FORMAT} 制作包")
    course = _text(data.get("course"), "课程名称", 200)
    lesson = data.get("lessonNumber")
    if not isinstance(lesson, int) or lesson < 1:
        raise ValueError("课次编号无效")
    source_version = _text(data.get("sourceVersion"), "上游来源版本", 300)
    plan = data.get("plan")
    if not isinstance(plan, dict):
        raise ValueError("制作包缺少分镜方案")
    title = _text(plan.get("title"), "方案标题", 200)
    goal = _text(plan.get("goal"), "教学用途", 1000)
    shots = plan.get("shots")
    if not isinstance(shots, list) or not 1 <= len(shots) <= MAX_SHOTS:
        raise ValueError(f"镜头数量应为 1–{MAX_SHOTS}")
    normalized = []
    total = 0
    seen = set()
    for index, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            raise ValueError(f"镜头 {index} 格式无效")
        shot_id = shot.get("id")
        if not isinstance(shot_id, int) or shot_id < 1 or shot_id in seen:
            raise ValueError("镜头 ID 必须为正整数且不能重复")
        seen.add(shot_id)
        seconds = shot.get("seconds")
        if not isinstance(seconds, int) or not 1 <= seconds <= 60:
            raise ValueError(f"镜头 {shot_id} 时长应为 1–60 秒")
        total += seconds
        method = shot.get("method")
        if method not in METHODS:
            raise ValueError(f"镜头 {shot_id} 制作方式无效")
        visual = _text(shot.get("visual"), f"镜头 {shot_id} 画面", 4000)
        narration = _text(shot.get("narration"), f"镜头 {shot_id} 口播", 4000, required=False)
        prompt = _text(shot.get("prompt"), f"镜头 {shot_id} 提示词", 6000, required=False)
        review = _text(shot.get("review"), f"镜头 {shot_id} 核对事项", 2000, required=False)
        sources = shot.get("sources") or []
        if not isinstance(sources, list) or len(sources) > 20:
            raise ValueError(f"镜头 {shot_id} 来源数量无效")
        sources = [_text(x, f"镜头 {shot_id} 来源", 200) for x in sources]
        route_type = "code_render" if method == "slide" else "live_action" if method == "teacher" else "ai_video"
        normalized.append({
            "index": index,
            "sourceShotId": shot_id,
            "type": route_type,
            "sourceMethod": method,
            "seconds": seconds,
            "first_frame_prompt": prompt or visual,
            "last_frame_delta": "",
            "motion": prompt,
            "frame_elements": [],
            "caption": "",
            "assertions": [],
            "route_status": "needs_review",
            "assertion_status": "needs_review",
            "review_notes": review,
            "sourceSourceIds": sources,
            "narration": narration,
            "visual": visual,
        })
    if total > MAX_TOTAL_SECONDS:
        raise ValueError(f"总时长超过 {MAX_TOTAL_SECONDS} 秒限制")
    sources = []
    for source in data.get("sources") or []:
        if not isinstance(source, dict):
            continue
        sources.append({key: source.get(key) for key in ("id", "type", "label", "version", "usable")
                        if source.get(key) is not None})
    return {
        "course": course,
        "lessonNumber": lesson,
        "sourceVersion": source_version,
        "title": title,
        "goal": goal,
        "shots": normalized,
        "totalSeconds": total,
        "sources": sources,
        "referenceFramesAvailable": len(data.get("referenceFrames") or []),
    }


def create_project(package: dict) -> dict:
    pid = db.new_id("proj")
    script_id = db.new_id("node")
    storyboard_id = db.new_id("node")
    edge_id = db.new_id("edge")
    now = db.now()
    title = f"{package['course']} · 第{package['lessonNumber']}节 · {package['title']}"
    source_manifest = {
        "format": FORMAT,
        "course": package["course"],
        "lessonNumber": package["lessonNumber"],
        "sourceVersion": package["sourceVersion"],
        "sources": package["sources"],
        "referenceFrames": [{key: frame[key] for key in ("shot", "edge", "source", "productionReady", "contentHash")}
                            for frame in package.get("referenceFrames") or []],
        "integration": "yuke-zip-import",
    }
    shots = [dict(shot) for shot in package["shots"]]
    segments = [{
        "index": shot["index"],
        "narration": shot["narration"],
        "visual": shot["visual"],
        "seconds": shot["seconds"],
    } for shot in shots]
    review = {
        "routeReviewRequired": True,
        "assertionReviewRequired": True,
        "referenceFramesAvailable": package["referenceFramesAvailable"],
        "referenceFramesImported": len(package.get("referenceFrames") or []),
        "paidGenerationStarted": False,
    }
    created_files = []
    try:
        with db._conn() as conn:
            conn.execute("INSERT INTO projects (id,title,status,source_manifest,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                         (pid, title, "draft", json.dumps(source_manifest, ensure_ascii=False), now, now))
            conn.execute("INSERT INTO canvas_nodes (id,project_id,type,title,position_x,position_y,inputs,outputs,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (script_id, pid, "script", "驭课确认口播", 80, 160,
                          json.dumps({"goal": package["goal"], "duration": package["totalSeconds"],
                                      "sourceVersion": package["sourceVersion"]}, ensure_ascii=False),
                          json.dumps({"script": {"title": package["title"],
                                                "duration_seconds": package["totalSeconds"],
                                                "segments": segments},
                                      "sourceVersion": package["sourceVersion"]}, ensure_ascii=False),
                          "succeeded", now, now))
            for frame in package.get("referenceFrames") or []:
                asset_id = db.new_id("asset")
                filename = asset_id + frame["suffix"]
                (ASSETS_DIR / filename).write_bytes(frame["content"])
                created_files.append(filename)
                conn.execute("INSERT INTO assets (id,project_id,node_id,kind,filename,meta,created_at,folder,rights,library) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (asset_id, pid, storyboard_id, "image", filename,
                              json.dumps({"source": "yuke_package_frame", "shot": frame["shot"],
                                          "edge": frame["edge"], "evidence": frame["source"],
                                          "contentHash": frame["contentHash"]}, ensure_ascii=False),
                              now, "", "licensed", 0))
                shot = next(shot for shot in shots if shot["sourceShotId"] == frame["shot"])
                shot["ref_first_url" if frame["edge"] == "首帧" else "ref_last_url"] = f"/assets/{filename}"
                shot["provided_frames_ready"] = shot.get("provided_frames_ready", True) and frame["productionReady"]
            for shot in shots:
                if shot.get("provided_frames_ready") and (shot.get("ref_first_url") or shot.get("ref_last_url")):
                    shot["route_mode"] = "provided_frames"
                shot.pop("provided_frames_ready", None)
            storyboard = {
                "title": package["title"],
                "goal": package["goal"],
                "sourceVersion": package["sourceVersion"],
                "shots": shots,
            }
            conn.execute("INSERT INTO canvas_nodes (id,project_id,type,title,position_x,position_y,inputs,outputs,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (storyboard_id, pid, "storyboard", "驭课导入分镜 · 待路线与断言复核", 400, 160,
                          json.dumps({"shot_count": len(shots),
                                      "total_duration": package["totalSeconds"],
                                      "sourceVersion": package["sourceVersion"]}, ensure_ascii=False),
                          json.dumps({"storyboard": storyboard, "importReview": review}, ensure_ascii=False),
                          "succeeded", now, now))
            conn.execute("INSERT INTO canvas_edges (id,project_id,source_node_id,target_node_id,source_handle,target_handle) VALUES (?,?,?,?,?,?)",
                         (edge_id, pid, script_id, storyboard_id, "output", "input"))
    except Exception:
        for filename in created_files:
            (ASSETS_DIR / filename).unlink(missing_ok=True)
        raise
    return {"project_id": pid, "script_node_id": script_id,
            "storyboard_node_id": storyboard_id, "shots": len(package["shots"]),
            "total_seconds": package["totalSeconds"], "review": review}
