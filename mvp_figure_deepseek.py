# -*- coding: utf-8 -*-
"""MVP：图件规划改走 DeepSeek（不动项目，只 import 现有模块）。

复用项目的 build_diagram_prompt / merge_*_and_validate / render，只把
`client.agent_chat(...)` 换成 DeepSeek 直连，验证「结构化 JSON + 校验 + 出图」
这条链路在 DeepSeek 下能不能走通。输出 PNG 和 spec JSON。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.config import load_dotenv                                  # noqa: E402
load_dotenv(BACKEND)

from app.figures.contracts import Placeholder                      # noqa: E402
from app.figures.planner import (                                  # noqa: E402
    GRAPH_TEMPLATE, TREE_DIAGRAM_TEMPLATE,
    _compact_frozen_facts, build_diagram_prompt, extract_json,
)
from app.figures.templates import load_template                    # noqa: E402
from app.figures.validate import (                                 # noqa: E402
    merge_graph_and_validate, merge_tree_and_validate,
)
from app.figures.render import render_spec                         # noqa: E402

RUN = BACKEND / "data" / "plans" / "dd61c889-cd44-4bbb-9d86-d52e62472c23"

_SYSTEM = (
    "你是企业突发环境事件应急预案的图件结构规划器。"
    "只输出一个 JSON 对象，不要解释、不要 Markdown、不要额外文字。"
    "严格执行：graph 有且只有一个入口节点（无入边）、所有节点可达、不得成环；"
    "tree 有且只有一个根节点。所有节点文案只能来自给定的本章正文和企业事实，不得编造。"
)


def _model():
    import os
    from langchain_openai import ChatOpenAI
    from app.model_config import ExtractionChatSettings
    s = ExtractionChatSettings.from_env()
    model = os.getenv("FIGURE_MODEL", "deepseek-chat").strip()
    return ChatOpenAI(
        api_key=s.api_key, base_url=s.base_url, model=model,
        temperature=0.1, timeout=120, max_retries=1, use_responses_api=False,
        model_kwargs={"response_format": {"type": "json_object"}},
        extra_body={"max_tokens": 8000},
    )


def _text(content) -> str:
    if isinstance(content, list):
        return "".join(str(i.get("text") or "") for i in content if isinstance(i, dict))
    return str(content or "")


def main() -> int:
    index = json.loads((RUN / "figures" / "index.json").read_text(encoding="utf-8"))
    fig = index["figures"][0]
    title, caption, fig_id = fig["title"], fig["caption"], fig["figure_id"]
    print(f"图件：{title}（{fig_id}）")

    # 1) 本章正文：找包含该图题的阶段文件
    chapter_text = ""
    for p in sorted((RUN / "stages").glob("阶段*.md")):
        t = p.read_text(encoding="utf-8")
        if title in t:
            chapter_text = t
            print(f"本章正文：{p.name}（{len(t)} 字符）")
            break
    if not chapter_text:
        chapter_text = (RUN / "plan.md").read_text(encoding="utf-8")
        print("未定位到阶段文件，退回整篇 plan.md")

    # 2) 企业事实（精简，同项目逻辑）
    facts = ""
    fp = RUN / "frozen-facts.json"
    if fp.is_file():
        facts = _compact_frozen_facts(fp.read_text(encoding="utf-8"))
        print(f"企业事实（精简）：{len(facts)} 字符")

    ph = Placeholder(line_index=0, title=title, placeholder=fig["placeholder"],
                     figure_id=fig_id, caption=caption,
                     caption_number=fig.get("caption_number", ""), context=chapter_text)
    query = build_diagram_prompt(ph, facts)

    # 3) DeepSeek 直连（带重试，把上次校验错误喂回去）
    from langchain_core.messages import HumanMessage, SystemMessage
    model = _model()
    last_error = "图件规划失败"
    merged = None
    raw_dir = RUN / "figures" / "mvp-deepseek"
    raw_dir.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 3):
        resp = model.invoke([SystemMessage(content=_SYSTEM), HumanMessage(content=query)])
        patch = extract_json(_text(resp.content))
        (raw_dir / f"{fig_id}.patch.raw-{attempt}.json").write_text(
            json.dumps(patch, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n第 {attempt} 次：layout={patch.get('layout')}  "
              f"nodes={len(patch.get('nodes', []))} edges={len(patch.get('edges', []))}")
        try:
            if patch.get("layout") == "tree":
                template = load_template(TREE_DIAGRAM_TEMPLATE)
                patch["template_id"] = template["id"]
                merged = merge_tree_and_validate(template, patch)
            else:
                template = load_template(GRAPH_TEMPLATE)
                patch["template_id"] = template["id"]
                merged = merge_graph_and_validate(template, patch)
            print(f"校验通过：{len(merged.get('nodes', []))} 节点 / "
                  f"{len(merged.get('edges', []))} 边")
            break
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            print(f"校验失败：{last_error}")
            query += f"\n\n【上轮输出不合规】{last_error}。请修正后只输出合法 JSON。"

    if merged is None:
        print(f"\n[失败] {last_error}")
        return 1

    # 4) 渲染 PNG + 存 spec
    out_dir = RUN / "figures" / "mvp-deepseek"
    out_dir.mkdir(parents=True, exist_ok=True)
    spec_path = out_dir / f"{fig_id}.spec.json"
    png_path = out_dir / f"{fig_id}.png"
    spec_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    render_spec(merged, png_path)
    print(f"\n[完成] spec: {spec_path}")
    print(f"[完成] PNG : {png_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
