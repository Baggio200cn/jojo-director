"""统一课程上下文：把来源、口播、动作、能力路线和质检断言绑定到同一镜头。"""
import json

from . import db

DETERMINISTIC_WORDS = ("公式", "波形", "光路", "框图", "条纹", "占空比", "pwm", "电路图", "频谱")
HUMAN_ACTION_WORDS = ("下蹲", "蹲下", "行走", "走路", "转头", "点头", "手势", "微笑", "抱膝",
                      "站立", "抬头", "弯腰", "抬手", "跑步", "跳跃", "教师动作", "连续动作")
STATIC_WORDS = ("静态", "定格", "封面", "标题卡", "静止展示", "静物展示")


def route_for_scene(scene: dict) -> dict:
    text = " ".join(str(scene.get(key) or "") for key in
                    ("title", "visual", "motion", "first_frame_prompt", "last_frame_delta", "caption")).lower()
    if scene.get("type") == "code_render" or any(word in text for word in DETERMINISTIC_WORDS):
        template = "block_diagram"
        if "pwm" in text or "占空比" in text or "波形" in text:
            template = "pwm_waveform"
        elif "迈克尔逊" in text and "光路" in text:
            template = "michelson_lightpath"
        elif "条纹" in text:
            template = "michelson_fringes"
        elif "光路" in text:
            template = "lens_focus"
        return {"route": "code_render", "engine": "code_render", "template": template,
                "reason": "公式、波形、光路或框图应由确定性代码计算"}
    if any(word in text for word in HUMAN_ACTION_WORDS):
        return {"route": "seedance", "engine": "ai", "resolution": "720p",
                "reason": "连续人体动作必须由时序视频模型生成，禁止静态帧淡化替代"}
    if any(word in text for word in STATIC_WORDS):
        return {"route": "frame_sequence", "engine": "frame_sequence",
                "reason": "仅限明确静态展示镜头使用本地首尾帧序列"}
    return {"route": "seedance", "engine": "ai", "resolution": "720p",
            "reason": "非确定性动态画面使用视频模型；无动作时不得自动降级为静态序列"}


def _latest_node(pid: str, type_: str) -> dict | None:
    nodes = db.query("canvas_nodes", "project_id=? AND type=?", (pid, type_))
    return max(nodes, key=lambda node: node.get("updated_at") or "", default=None)


def build_course_context(project_id: str) -> dict:
    project = db.get("projects", project_id)
    if not project:
        raise ValueError("项目不存在")
    manifest = db.jloads(project.get("source_manifest"))
    script_node = _latest_node(project_id, "script")
    storyboard_node = _latest_node(project_id, "storyboard")
    script = db.jloads(script_node["outputs"]).get("script", {}) if script_node else {}
    storyboard = db.jloads(storyboard_node["outputs"]).get("storyboard", {}) if storyboard_node else {}
    segments = {int(segment.get("index", index)): segment
                for index, segment in enumerate(script.get("segments") or [], start=1)}
    scenes = []
    for index, shot in enumerate(storyboard.get("shots") or [], start=1):
        source_shot_id = shot.get("sourceShotId") or shot.get("id") or index
        segment = segments.get(index, {})
        scenes.append({
            "id": str(source_shot_id),
            "shotIndex": index,
            "sourceShotId": source_shot_id,
            "seconds": shot.get("seconds") or segment.get("seconds"),
            "visual": shot.get("visual") or segment.get("visual") or "",
            "narration": shot.get("narration") or segment.get("narration") or "",
            "motion": shot.get("motion") or "",
            "assertions": shot.get("assertions") or [],
            "sources": shot.get("sources") or [],
            "referenceFrames": {key: shot[key] for key in ("ref_first_url", "ref_last_url") if shot.get(key)},
            "route": route_for_scene(shot),
        })
    return {
        "contextVersion": "course-context/v1",
        "projectId": project_id,
        "course": manifest.get("course") or project["title"],
        "lesson": manifest.get("lessonNumber"),
        "title": storyboard.get("title") or script.get("title") or project["title"],
        "sourceVersion": manifest.get("sourceVersion") or storyboard.get("sourceVersion") or "",
        "sourceManifest": manifest,
        "goal": storyboard.get("goal") or (db.jloads(script_node["inputs"]).get("goal") if script_node else ""),
        "style": project.get("style") or "",
        "scriptNodeId": script_node["id"] if script_node else None,
        "storyboardNodeId": storyboard_node["id"] if storyboard_node else None,
        "scenes": scenes,
    }


def sync_project_nodes(project_id: str) -> dict:
    context = build_course_context(project_id)
    scenes = {scene["shotIndex"]: scene for scene in context["scenes"]}
    updated = []
    for node in db.query("canvas_nodes", "project_id=?", (project_id,)):
        if node["type"] not in ("video", "qc"):
            continue
        inputs = db.jloads(node["inputs"])
        shot_index = inputs.get("shot_index")
        if shot_index is None:
            continue
        scene = scenes.get(int(shot_index))
        if not scene:
            continue
        if node["type"] == "video":
            route = scene["route"]
            if scene["motion"]:
                inputs["prompt"] = scene["motion"]
            if route["engine"] != "code_render":
                inputs["engine"] = route["engine"]
                if route.get("resolution"):
                    inputs["resolution"] = route["resolution"]
        else:
            assertions = scene["assertions"]
            if "首帧" in (node.get("title") or "") or "尾帧" in (node.get("title") or ""):
                assertions = [item for item in assertions
                              if not (isinstance(item, dict) and item.get("phase") == "video")]
            inputs["assertions"] = assertions
        db.update("canvas_nodes", node["id"], {
            "inputs": json.dumps(inputs, ensure_ascii=False),
            "updated_at": db.now(),
        })
        updated.append(node["id"])
    return {"projectId": project_id, "contextVersion": context["contextVersion"],
            "updatedNodes": updated, "updatedCount": len(updated), "context": context}
