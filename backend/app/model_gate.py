"""模型准入：声明能力约束，在付费调用前拒绝不兼容参数。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class VideoProfile:
    resolutions: tuple[str, ...]
    frame_pairs: bool = True
    omit_ratio_with_first_frame: bool = False
    min_duration: int = 4
    max_duration: int = 15


VIDEO_PROFILES = {
    "doubao-seedance-2-0-mini-260615": VideoProfile(("480p", "720p")),
    "doubao-seedance-2-0-260128": VideoProfile(("480p", "720p", "1080p", "4k")),
    "doubao-seedance-2-0-fast-260128": VideoProfile(("480p", "720p")),
    "doubao-seedance-2-5-260628": VideoProfile(("480p", "720p", "1080p", "4k"), omit_ratio_with_first_frame=True, max_duration=30),
    "doubao-seedance-2-5-flash-261115": VideoProfile(("480p", "720p"), omit_ratio_with_first_frame=True, max_duration=30),
}
EP_ALIASES = {"ep-m-20260707005449-xssjl": "doubao-seedance-2-0-mini-260615"}


def canonical_model(model: str) -> str:
    return EP_ALIASES.get(model, model)


def video_prompt(model: str, prompt: str, resolution: str, duration: int,
                 first_frame_url: str | None, ratio: str = "16:9",
                 reference_video_url: str | None = None) -> str:
    canonical = canonical_model(model)
    profile = VIDEO_PROFILES.get(canonical)
    if not profile:
        raise ValueError(f"未登记视频模型能力档案：{canonical}；请先完成模型准入")
    if resolution not in profile.resolutions:
        raise ValueError(f"{canonical} 不支持 {resolution}；可选 {profile.resolutions}")
    if reference_video_url:
        if not canonical.startswith("doubao-seedance-2-5"):
            raise ValueError("参考视频二次渲染当前仅支持 Seedance 2.5 系列")
        return f"{prompt} --ratio adaptive --duration -1"
    if not profile.min_duration <= duration <= profile.max_duration:
        raise ValueError(f"{canonical} 视频时长须在 {profile.min_duration}–{profile.max_duration} 秒范围内")
    if first_frame_url and not profile.frame_pairs:
        raise ValueError(f"{canonical} 不支持首尾帧驱动")
    ratio_option = "" if first_frame_url and profile.omit_ratio_with_first_frame else f" --ratio {ratio}"
    return f"{prompt}{ratio_option} --resolution {resolution} --duration {duration}"


def admission_report(model: str, evidence: dict | None = None) -> dict:
    canonical = canonical_model(model)
    profile = VIDEO_PROFILES.get(canonical)
    if not profile:
        return {"model": canonical, "admitted": False, "reason": "缺少能力档案"}
    report = {"model": canonical, "admitted": False, "resolutions": profile.resolutions,
              "omitRatioWithFirstFrame": profile.omit_ratio_with_first_frame,
              "durationRange": [profile.min_duration, profile.max_duration],
              "contractPassed": True, "evidencePassed": False,
              "reason": "参数契约通过，待真实生成成功证据"}
    if evidence:
        report["evidencePassed"] = bool(
            evidence.get("succeeded") and evidence.get("assetUrl")
            and evidence.get("resolution") in profile.resolutions)
        report["admitted"] = report["evidencePassed"]
        report["reason"] = "参数契约与真实生成证据均通过" if report["evidencePassed"] else "参数契约通过，但缺少真实生成成功证据"
    return report
