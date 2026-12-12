"""学习素材上传：单文件建项目、保留来源版本，不自动发起付费生成。"""
import hashlib
import json
from pathlib import Path

from . import db, document_text
from .config import ASSETS_DIR

FORMAT = "jojo-learning-assets/v1"
MAX_FILE_BYTES = 200 * 1024 * 1024
VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".docx", ".pdf"}
ALLOWED_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS | TEXT_EXTENSIONS


def _extract_pdf(content: bytes) -> tuple[str, dict]:
    from pypdf import PdfReader

    reader = PdfReader(__import__("io").BytesIO(content))
    if reader.is_encrypted:
        raise ValueError("加密 PDF 暂不支持，请先解除密码保护")
    if len(reader.pages) > 50:
        raise ValueError("学习用 PDF 暂限 50 页以内")
    text = "\n\n".join(page.extract_text() or "" for page in reader.pages).strip()
    return text[:120_000], {"pageCount": len(reader.pages), "textAvailable": bool(text),
                            "ocrRequired": not bool(text)}


def create_project(filename: str, content: bytes) -> dict:
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("支持 mp4/mov/webm、png/jpg/jpeg/webp、txt/md/csv、docx、pdf")
    if not content or len(content) > MAX_FILE_BYTES:
        raise ValueError("文件为空或超过 200MB 限制")
    original_name = Path(filename).name
    source_type = "video" if ext in VIDEO_EXTENSIONS else "image" if ext in IMAGE_EXTENSIONS else "document"
    text = ""
    parse_meta = {}
    if ext == ".pdf":
        text, parse_meta = _extract_pdf(content)
    elif ext in (".txt", ".md", ".csv", ".docx"):
        parsed = document_text.extract_document(content, ext)
        text = parsed["text"]
        parse_meta = {"parser": parsed["parser"], "textAvailable": bool(text)}
    asset_id = db.new_id("asset")
    stored_name = asset_id + (".mp4" if ext in (".mov", ".webm") else ext)
    (ASSETS_DIR / stored_name).write_bytes(content)
    pid = db.new_id("proj")
    node_id = db.new_id("node")
    now = db.now()
    source_version = "sha256:" + hashlib.sha256(content).hexdigest()
    manifest = {"format": FORMAT, "originalName": original_name, "sourceType": source_type,
                "sourceVersion": source_version, "textPreview": text[:16_000], **parse_meta,
                "paidGenerationStarted": False}
    node_type = "ref_video" if source_type == "video" else "image" if source_type == "image" else "script"
    node_inputs = {"source_asset_url": f"/assets/{stored_name}", "sourceType": source_type,
                   "sourceVersion": source_version, "sourceText": text}
    node_outputs = ({"asset_id": asset_id, "asset_url": f"/assets/{stored_name}", "source": "learning_upload"}
                    if source_type != "document" else {"sourcePreview": text[:4000]})
    node_status = "idle" if source_type != "image" else "succeeded"
    try:
        with db._conn() as conn:
            conn.execute("INSERT INTO projects (id,title,status,source_manifest,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                         (pid, f"学习素材 · {original_name}", "draft", json.dumps(manifest, ensure_ascii=False), now, now))
            conn.execute("INSERT INTO canvas_nodes (id,project_id,type,title,position_x,position_y,inputs,outputs,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (node_id, pid, node_type, f"来源素材 · {original_name}", 100, 180,
                          json.dumps(node_inputs, ensure_ascii=False), json.dumps(node_outputs, ensure_ascii=False),
                          node_status, now, now))
            conn.execute("INSERT INTO assets (id,project_id,node_id,kind,filename,meta,created_at,rights,library) VALUES (?,?,?,?,?,?,?,?,?)",
                         (asset_id, pid, node_id, "video" if source_type == "video" else "image" if source_type == "image" else "doc",
                          stored_name, json.dumps({"source": "learning_upload", "orig_name": original_name}, ensure_ascii=False),
                          now, "own", 0))
    except Exception:
        (ASSETS_DIR / stored_name).unlink(missing_ok=True)
        raise
    return {"project_id": pid, "source_node_id": node_id, "sourceType": source_type,
            "sourceVersion": source_version, "assetUrl": f"/assets/{stored_name}",
            "textAvailable": bool(text), "ocrRequired": parse_meta.get("ocrRequired", False),
            "review": {"paidGenerationStarted": False,
                       "next": "在画布里告诉助手你的教学目标，先形成计划和代码草稿，确认后再渲染"}}
