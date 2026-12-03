from __future__ import annotations

import os
from pathlib import Path
from string import Formatter

from pydantic import BaseModel, Field, model_validator

from ..storage.atomic import read_json, write_json

ROOT = Path(__file__).resolve().parents[2]
REPO = "Qwen/Qwen3.5-0.8B"
REVISION = "2fc06364715b967f1860aea9cf38778875588b17"
TARGET_TOKENS = 384
MAX_TOKENS = 512
CAPTION_MIN_TOKENS = 100
CAPTION_TARGET_TOKENS = 200
SHARD_CAPTION_MIN_TOKENS = 120
SHARD_SHORT_CAPTION_RATIO = 0.20
SHARD_CAPTION_APPEND_MIN_TOKENS = 180
SHARD_CAPTION_APPEND_TARGET_TOKENS = 200


class TextEncoding(BaseModel):
    tokenizer_path: str = "models/text/qwen3.5-0.8b"
    revision: str = REVISION
    max_length: int = Field(default=MAX_TOKENS, ge=1, le=MAX_TOKENS)
    template: str = "{caption}"
    add_special_tokens: bool = True
    chat_template: bool = False
    system_prompt: str = ""

    @model_validator(mode="after")
    def valid_template(self):
        if not self.tokenizer_path.strip():
            raise ValueError("请填写 tokenizer 目录")
        fields = list(Formatter().parse(self.template))
        for _, key, spec, conversion in fields:
            if key is not None and (key not in ("caption", "tag") or spec or conversion):
                raise ValueError("训练文本模板只支持 {caption} 和 {tag}")
        if not any(key in ("caption", "tag") for _, key, _, _ in fields):
            raise ValueError("模板至少需要 {caption} 或 {tag}")
        return self

    @property
    def target_length(self):
        return min(TARGET_TOKENS, self.max_length)

    @property
    def uses_tags(self):
        return any(key == "tag" for _, key, _, _ in Formatter().parse(self.template))

    @property
    def path(self):
        path = Path(self.tokenizer_path)
        return path if path.is_absolute() else ROOT / path


def settings_path():
    return Path(os.environ.get("TAGGER_TEXT_ENCODING_CONFIG") or ROOT / "work/conflicts/learning/text_encoding.json")


def load():
    return TextEncoding.model_validate(read_json(settings_path()) or {})


def save(value: TextEncoding):
    write_json(settings_path(), value.model_dump())
    return value


def length_instruction(*, zh: bool = False):
    spec = load()
    minimum = min(CAPTION_MIN_TOKENS, spec.max_length)
    target = min(CAPTION_TARGET_TOKENS, spec.target_length, spec.max_length)
    if zh:
        return (f"- 描述以约 {target} token 为目标；图中信息充足时尽量不少于 {minimum} token。"
                f"{spec.target_length} token 是软上限，必要的可见细节可以超过；最终训练文本不得超过 "
                f"{spec.max_length} token。优先写主体、场景和清楚可见的细节，精简重复内容与小字；"
                "信息不足时宁可简短，也不要为了凑长度推测或补写。")
    return (f"- Aim for about {target} tokens of description, and reach at least {minimum} when the image supports it. "
            f"{spec.target_length} tokens is a soft limit; essential visible detail may exceed it, but the final training text must not exceed {spec.max_length} tokens. "
            "Prioritize the subject, setting, and clearly visible details; shorten repetition and small print. If the image does not support more detail, stay concise rather than guessing or padding.")
