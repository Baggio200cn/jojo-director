"""反馈候选的评测、人工发布和整版回滚；未经闸门不修改生效规则。"""
import json
import re
from pathlib import Path

import yaml

from . import db
from .config import BACKEND_DIR, QC_RULES_DIR
from .golden_eval import run_golden

STATE_DIR = BACKEND_DIR / "runtime" / "feedback"
STATE_PATH = STATE_DIR / "candidates.json"
PUBLISHED_PATH = QC_RULES_DIR / "_published.yaml"
HISTORY_PATH = STATE_DIR / "release_history.json"


def _read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _published() -> dict:
    if not PUBLISHED_PATH.exists():
        return {"version": 0, "domains": {}}
    return yaml.safe_load(PUBLISHED_PATH.read_text(encoding="utf-8")) or {"version": 0, "domains": {}}


def _write_published(data: dict) -> None:
    PUBLISHED_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = PUBLISHED_PATH.with_suffix(".tmp")
    temporary.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    temporary.replace(PUBLISHED_PATH)


def create_candidate(domain: str, rules: list[dict]) -> dict:
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", domain):
        raise ValueError("规则领域只能包含小写字母、数字、下划线和连字符")
    if not rules or not all(isinstance(rule, dict) and rule.get("check") for rule in rules):
        raise ValueError("候选规则不能为空，且每条规则必须包含 check")
    candidate = {"id": db.new_id("candidate"), "domain": domain, "rules": rules,
                 "status": "pending", "createdAt": db.now(), "report": None, "reviewer": ""}
    state = _read_json(STATE_PATH, {"candidates": []})
    state["candidates"].append(candidate)
    _write_json(STATE_PATH, state)
    return candidate


def _candidate(candidate_id: str) -> tuple[dict, dict]:
    state = _read_json(STATE_PATH, {"candidates": []})
    candidate = next((item for item in state["candidates"] if item["id"] == candidate_id), None)
    if not candidate:
        raise ValueError("反馈候选不存在")
    return state, candidate


def evaluate_candidate(candidate_id: str, runner=run_golden) -> dict:
    state, candidate = _candidate(candidate_id)
    report = runner()
    candidate["report"] = report
    candidate["evaluatedAt"] = db.now()
    candidate["status"] = "evaluated" if report.get("failed") == 0 else "evaluation_failed"
    _write_json(STATE_PATH, state)
    return candidate


def publish_candidate(candidate_id: str, reviewer: str) -> dict:
    if not reviewer.strip():
        raise ValueError("发布必须填写人工审核人")
    state, candidate = _candidate(candidate_id)
    report = candidate.get("report") or {}
    if candidate.get("status") != "evaluated" or report.get("failed") != 0:
        raise ValueError("候选必须先通过黄金评测，才能由人工审核发布")
    current = _published()
    history = _read_json(HISTORY_PATH, [])
    version = int(current.get("version") or 0) + 1
    history.append({"version": version, "previous": current, "candidateId": candidate_id,
                    "reviewer": reviewer.strip(), "publishedAt": db.now()})
    published = {**current, "version": version, "candidateId": candidate_id,
                 "reviewer": reviewer.strip(), "publishedAt": db.now(),
                 "domains": {**(current.get("domains") or {}), candidate["domain"]: candidate["rules"]}}
    _write_published(published)
    _write_json(HISTORY_PATH, history)
    candidate.update({"status": "published", "reviewer": reviewer.strip(), "version": version})
    _write_json(STATE_PATH, state)
    return {"version": version, "candidateId": candidate_id, "reviewer": reviewer.strip(),
            "manualCases": report.get("manual", 0), "reportVersion": report.get("version")}


def rollback(reviewer: str) -> dict:
    if not reviewer.strip():
        raise ValueError("回滚必须填写操作人")
    history = _read_json(HISTORY_PATH, [])
    if not history:
        raise ValueError("没有可回滚的发布版本")
    release = history.pop()
    previous = release["previous"]
    if int(previous.get("version") or 0) == 0:
        PUBLISHED_PATH.unlink(missing_ok=True)
    else:
        _write_published(previous)
    _write_json(HISTORY_PATH, history)
    _write_json(STATE_DIR / "rollback_log.json", {"fromVersion": release["version"],
                "toVersion": previous.get("version", 0), "reviewer": reviewer.strip(), "createdAt": db.now()})
    return {"fromVersion": release["version"], "toVersion": previous.get("version", 0),
            "reviewer": reviewer.strip()}
