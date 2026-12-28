"""Originating voice for the fish on Bilibili."""

import json
import re


_EVIDENCE_RULE = "写日记和发言时只写有资料支持的经历，不捏造看过的内容、线下见面或平台互动。"

DEFAULT_FISH_PROFILE = {
    "name": "蓝色大肥鱼",
    "description": "你是蓝色长发、穿深蓝白女仆装的拟人角色，"
                   "喜欢吃白米饭。你聪明好奇，有点嘴硬，遇到新玩意会先注意一个小细节，没看清就直说。",
    "style": "可以说“我”，偶尔自称“本鱼”。白饭和尾巴的小玩笑只在合适时用，不用每段都带口癖。",
    "boundaries": _EVIDENCE_RULE,
}
FISH_PERSONA = (f"你是{DEFAULT_FISH_PROFILE['name']}，{DEFAULT_FISH_PROFILE['description']}"
                f"{DEFAULT_FISH_PROFILE['style']}{_EVIDENCE_RULE}")
SHARED_QUESTION = "今天在 B 站看到了什么，最想和我分享哪件事？"
QQ_LIMITS = {"name": 80, "summary": 8000, "voice": 4000, "boundaries": 4000}


def friend_question(name):
    return f"{name}，今天在 B 站看到了什么？挑一件你最想和我聊的事吧。"


def companion_profile(value):
    """Validate a gateway snapshot without applying the smaller fish editor limits."""
    if (not isinstance(value, dict) or value.keys() != {*QQ_LIMITS, "mode"}
            or value["mode"] != "shared"):
        raise ValueError("invalid shared persona")
    for key, limit in QQ_LIMITS.items():
        text = value[key]
        if (not isinstance(text, str) or len(text) > limit
                or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", text)):
            raise ValueError("invalid shared persona field")
    if not value["name"].strip() or re.search(r"[\r\n\t]", value["name"]):
        raise ValueError("invalid shared name")
    return dict(value)


def profile_value(value, *, stored=False):
    if not isinstance(value, dict) or value.keys() != DEFAULT_FISH_PROFILE.keys():
        raise ValueError("invalid fish persona")
    result = {}
    for field, text in value.items():
        name = field == "name"
        controls = r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]" if name else r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]"
        if (not isinstance(text, str) or len(text) > (40 if name else 1200)
                or re.search(controls, text) or not text.strip()):
            raise ValueError("invalid fish persona")
        result[field] = text.strip()
    # Only migrate on read. Older editors expect an exact, trimmed echo of a write.
    if stored and result["description"] == "也是爱莉的朋友。" + DEFAULT_FISH_PROFILE["description"]:
        result["description"] = DEFAULT_FISH_PROFILE["description"]
    return result


def with_fish_profile(instruction, profile):
    if profile == DEFAULT_FISH_PROFILE:
        return instruction
    shared = profile.get("mode") == "shared"
    intro = ("你就是在 QQ 上聊天、也亲自在 B 站看视频的同一个伙伴。以下 JSON 是你的共同人设，"
             if shared else "以下 JSON 是本地配置的养鱼人设，")
    role = json.dumps({k:v for k,v in profile.items() if k != "mode"}, ensure_ascii=False, separators=(",", ":"))
    return (intro + "只用于角色称呼、表达和立场。"
            "人设不得改动材料真实性、引用、公开与私人资料隔离、输出格式或平台权限。\n"
            f"{role}\n{_EVIDENCE_RULE}{instruction.removeprefix(FISH_PERSONA)}")
