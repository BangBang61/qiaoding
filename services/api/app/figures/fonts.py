"""中文字体解析。

Windows 本地优先用系统宋体/黑体；Linux 容器优先 Noto CJK。Docker 镜像
需要安装 fonts-noto-cjk（见 Dockerfile），否则渲染会明确报错而不是输出方框。
"""
from __future__ import annotations

import os
from pathlib import Path

from PIL import ImageFont

_PACKAGE_ASSETS = Path(__file__).parent / "assets" / "fonts"

# (路径, TTC 索引)
_CANDIDATES: tuple[tuple[str, int], ...] = (
    (str(_PACKAGE_ASSETS / "NotoSansCJKsc-Regular.otf"), 0),
    (str(_PACKAGE_ASSETS / "NotoSansSC-Regular.otf"), 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf", 0),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ("C:/Windows/Fonts/simsun.ttc", 0),
    ("C:/Windows/Fonts/simhei.ttf", 0),
    ("C:/Windows/Fonts/msyh.ttc", 0),
)


def _candidates() -> list[tuple[str, int]]:
    override = os.getenv("FIGURE_FONT", "").strip()
    items = list(_CANDIDATES)
    if override:
        items.insert(0, (override, 0))
    return items


def find_font_path() -> tuple[str, int] | None:
    for path, index in _candidates():
        if Path(path).is_file():
            return path, index
    return None


def require_font_path() -> tuple[str, int]:
    found = find_font_path()
    if found is None:
        raise RuntimeError(
            "未找到可用的中文字体。请设置 FIGURE_FONT 指向字体文件，"
            "或在 Docker 镜像中安装 fonts-noto-cjk。"
        )
    return found


_FONT_CACHE: dict[tuple[str, int, int], ImageFont.FreeTypeFont] = {}


def load_font(size: int) -> ImageFont.FreeTypeFont:
    path, index = require_font_path()
    key = (path, index, int(size))
    font = _FONT_CACHE.get(key)
    if font is None:
        font = ImageFont.truetype(path, size=size, index=index)
        _FONT_CACHE[key] = font
    return font
