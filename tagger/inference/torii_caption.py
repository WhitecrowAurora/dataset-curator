"""Torii 官方分角色 JSON 与既有 caption 文本契约的适配。"""
from __future__ import annotations

import json


def is_torii(model):
    return "toriigate" in str(model).lower().replace("-", "").replace("_", "")


def caption_prompt():
    from ..hair_color.vlm import TORII_PROMPT
    from ..text_encoding.settings import length_instruction
    return TORII_PROMPT + "\n# Description length:\n" + length_instruction()


def configure_payload(payload, *, engine=""):
    from ..hair_color.vlm import TORII_SYSTEM
    payload["messages"][0]["content"] = TORII_SYSTEM
    payload["messages"][1]["content"][-1]["text"] = caption_prompt()
    payload.update(stop=["<|im_end|>", "<|endoftext|>"], cache_prompt=False)
    if engine == "llamacpp":
        # 让 chat API 在模型模板之后约束 JSON；全局 grammar 会误约束 assistant 前缀。
        payload["response_format"] = {"type": "json_object", "schema": {
            "type": "object", "additionalProperties": {"type": "string"}}}
    return payload


def caption_text(text):
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        if not raw.endswith("}"):
            raise
        fields = raw[:-1].rstrip(" \t\r\n")
        # Python 3.12 将错误定位到右花括号，3.13+ 指向它前面的逗号。
        if not fields.endswith(",") or exc.pos not in (len(fields) - 1, len(raw) - 1):
            raise
        value = json.loads(fields[:-1] + "}")
    if not isinstance(value, dict):
        raise ValueError("Torii 没有返回描述对象")
    # 水印中的署名属于图内文字，不参与正文的画师归因检查。
    parts = [v.strip() for key, v in value.items()
             if key.strip().casefold() not in ("watermark", "watermarks")
             and isinstance(v, str) and v.strip().lower() not in ("", "none", "null")]
    if not parts:
        raise ValueError("Torii 描述为空")
    return " ".join(parts)
