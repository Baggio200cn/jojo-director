"""版本化黄金评测集：文件契约、时长、音频电平与模型裁决对照。"""
import json
import subprocess
from pathlib import Path

import yaml

from .config import ASSETS_DIR, BACKEND_DIR

GOLDEN_ROOT = BACKEND_DIR / "evals" / "golden" / "v1"


def load_cases() -> list[dict]:
    path = GOLDEN_ROOT / "scenes.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data.get("cases") or []


def _asset_path(case: dict) -> Path:
    asset = case["asset"]
    if asset.startswith("/assets/"):
        return ASSETS_DIR / asset.split("/assets/")[-1]
    return GOLDEN_ROOT / asset


def _probe(path: Path) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,width,height,sample_rate,channels",
         "-of", "json", str(path)], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def _mean_volume(path: Path, start: float, seconds: float) -> float:
    result = subprocess.run(
        ["ffmpeg", "-ss", str(start), "-t", str(seconds), "-i", str(path),
         "-vn", "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    for line in result.stderr.splitlines():
        if "mean_volume" in line:
            return float(line.rsplit(" ", 2)[-2])
    raise ValueError("无法读取平均响度")


def evaluate_case(case: dict, verdict: str | None = None) -> dict:
    checks = []
    path = _asset_path(case)
    if not path.is_file():
        checks.append({"type": "file", "pass": False, "detail": "素材文件不存在"})
        return {**case, "status": "fail", "assetStatus": "fail",
                "qualityStatus": "not_evaluated", "checks": checks}
    checks.append({"type": "file", "pass": True, "detail": str(path)})
    probe = _probe(path)
    duration = float(probe["format"].get("duration") or 0)
    if "minSeconds" in case and duration < float(case["minSeconds"]):
        checks.append({"type": "duration", "pass": False, "detail": f"{duration:.3f}s < {case['minSeconds']}s"})
    if "maxSeconds" in case and duration > float(case["maxSeconds"]):
        checks.append({"type": "duration", "pass": False, "detail": f"{duration:.3f}s > {case['maxSeconds']}s"})
    if case.get("engine") in case.get("forbiddenEngines", []):
        checks.append({"type": "engine", "pass": False,
                       "detail": f"禁用路线 {case['engine']}：{case.get('routeReason', '')}"})
    if "audio" in case:
        rule = case["audio"]
        mean = _mean_volume(path, float(rule.get("start", 0)), float(rule.get("seconds", 2)))
        passed = mean >= float(rule["minMeanDb"])
        checks.append({"type": "audio", "pass": passed,
                       "detail": f"平均响度 {mean:.1f}dB，要求 ≥ {rule['minMeanDb']}dB"})
    asset_status = "pass" if all(x["pass"] for x in checks) else "fail"
    actual = verdict or ("reject" if asset_status == "fail" else "pass")
    if verdict:
        checks.append({"type": "verdict", "pass": verdict == case["expected"],
                       "detail": f"模型裁决 {verdict}，人工黄金结论 {case['expected']}"})
        status = "pass" if verdict == case["expected"] else "fail"
    elif case["expected"] == "reject" and asset_status == "pass":
        status = "manual"
    else:
        status = "pass" if actual == case["expected"] else "fail"
    return {**case, "status": status, "assetStatus": asset_status,
            "qualityStatus": "evaluated" if verdict else "not_evaluated",
            "checks": checks, "duration": round(duration, 3)}


def run_golden(verdicts: dict[str, str] | None = None) -> dict:
    cases = [evaluate_case(case, (verdicts or {}).get(case["id"])) for case in load_cases()]
    return {
        "version": "golden-v1",
        "caseCount": len(cases),
        "passed": sum(case["status"] == "pass" for case in cases),
        "failed": sum(case["status"] == "fail" for case in cases),
        "manual": sum(case["status"] == "manual" for case in cases),
        "evaluationMode": "fixture_contracts",
        "note": "pass 表示符合黄金预期或技术契约；manual 需要人工视觉裁决，不代表机器审片通过",
        "cases": cases,
    }
