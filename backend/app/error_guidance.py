"""把供应商原始错误转换为可执行的中文修复建议。"""


def classify_error(message: str) -> str:
    text = message.split(" Request id:")[0].lower()
    content_markers = ("sensitivecontentdetected", "privacyinformation", "invalidendpoint",
                       "closedendpoint", "authenticationerror", "invalidparameter", "access denied",
                       "api key doesn't exist", "resolution")
    if any(marker in text for marker in content_markers):
        return "content"
    infra_markers = ("网络异常", "timeout", "connect", "overloaded", "下载失败", "503", "500", "serverbusy")
    return "infra" if any(marker in text for marker in infra_markers) else "content"


def error_guidance(message: str, error_class: str = "content") -> dict:
    text = message.lower()
    if "inputimagesensitivecontentdetected" in text or "may contain real person" in text:
        return {"summary": "输入图片未通过真人隐私审核", "retryable": False, "suggestions": [
            "可先将尾帧留空，尝试单首帧驱动；如果首帧也被拦截，则需要更换首帧",
            "将首尾帧改为明确虚构的三维数字人，不使用照片级真人参考图",
            "必须使用真实人物时，改用授权实拍或供应商认可的真人素材流程，不要重复提交同一图片",
        ]}
    if "closedendpoint" in text or "invalidendpoint" in text:
        return {"summary": "模型接入点已关闭或暂不可用", "retryable": False, "suggestions": [
            "打开 API 配置，把对应能力切换到可用模型，不要重复执行相同节点",
            "文本任务可选用 doubao-seed-2-1-pro-260628；切换后先测试模型目录",
        ]}
    if "authenticationerror" in text or "api key doesn't exist" in text or "access denied" in text:
        return {"summary": "供应商密钥无效或账号没有访问权限", "retryable": False, "suggestions": [
            "打开右上角 API 配置，重新输入对应供应商的 API Key",
            "保存并应用配置后点击“测试模型目录”，确认连通再重跑节点",
        ]}
    if "resolution" in text and ("not support" in text or "not valid" in text or "不支持" in message):
        return {"summary": "当前视频模型不支持所选分辨率", "retryable": False, "suggestions": [
            "Seedance 2.5 Flash 请选择 720p，不要选择 1080p",
            "需要原生 1080p 时，先在 API 配置中切换到已验证支持 1080p 的视频模型",
        ]}
    if "sensitivecontentdetected" in text:
        return {"summary": "输入内容未通过供应商安全审核", "retryable": False, "suggestions": [
            "检查图片、提示词和参考素材，移除可能违规或涉及隐私的内容后再生成",
            "不要重复提交相同内容；保留原始错误供供应商排查",
        ]}
    if "未返回有效 json" in text or "json" in text and "规划" in message:
        return {"summary": "模型没有返回可执行的结构化规划", "retryable": True, "suggestions": [
            "可以重跑一次；仍失败时缩短指令或切换助手模型",
            "检查回复是否包含多个相互矛盾的操作要求",
        ]}
    if error_class == "infra" or any(word in text for word in ("timeout", "connect", "网络异常", "503", "500")):
        return {"summary": "网络或供应商服务暂时异常", "retryable": True, "suggestions": [
            "稍后重跑本节点，无需修改提示词",
            "连续失败时到验收台检查服务状态，不要反复提交付费生成",
        ]}
    return {"summary": "节点参数或输入内容未通过执行检查", "retryable": False, "suggestions": [
        "检查必填提示词、首尾帧、时长和分辨率是否与当前模型匹配",
        "修改后只重跑本节点；原始错误见下方详情",
    ]}


def with_error_guidance(outputs: dict) -> dict:
    if outputs.get("error") and not outputs.get("error_summary"):
        advice = error_guidance(str(outputs["error"]), str(outputs.get("error_class") or "content"))
        outputs = {**outputs, "error_summary": advice["summary"],
                   "error_suggestions": advice["suggestions"], "error_retryable": advice["retryable"]}
    return outputs
