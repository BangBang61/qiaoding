"""WeKnora HTTP 客户端：建会话、agent-chat 流式问答、发现智能体与知识库。

只依赖标准库，便于本地 CLI 运行，也便于后续被 FastAPI 路由复用。
认证使用 X-API-Key 请求头；agent-chat 返回 SSE 流，事件类型见
WeKnora 官方 client/agent.go（answer / references / error / complete）。
"""
import json
import os
import random
import time
from http.client import HTTPException
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass


class WeKnoraError(Exception):
    """对 WeKnora API 错误做脱敏后的统一异常。"""


@dataclass
class AgentChatResult:
    """agent-chat 拼接后的完整结果（含 WeKnora complete 事件回传的用量）。"""

    answer: str
    references: list
    usage: dict | None = None
    duration_ms: float | None = None
    model_id: str | None = None


_USAGE_COUNTER_KEYS = (
    'prompt_tokens', 'completion_tokens', 'total_tokens',
    'cached_tokens', 'cache_read_tokens', 'cache_write_tokens', 'cache_miss_tokens',
)


def _normalize_usage(raw) -> dict | None:
    """只保留白名单内的 token 计数，避免把模型供应商原文写入产物。"""
    if not isinstance(raw, dict):
        return None
    usage = {key: raw[key] for key in _USAGE_COUNTER_KEYS
             if type(raw.get(key)) is int and raw[key] >= 0}
    if isinstance(raw.get('cache_reported'), bool):
        usage['cache_reported'] = raw['cache_reported']
    status = raw.get('cache_status')
    if isinstance(status, str) and status:
        usage['cache_status'] = status[:40]
    return usage or None


DEFAULT_LONG_QUERY_CHARS = 50000


def _long_query_chars() -> int:
    try:
        return int(os.getenv('WEKNORA_LONG_QUERY_CHARS', str(DEFAULT_LONG_QUERY_CHARS)))
    except (TypeError, ValueError):
        return DEFAULT_LONG_QUERY_CHARS


def _agent_chat_body(query: str, agent_id: str,
                     knowledge_base_ids: list[str] | None = None) -> dict:
    body = {"query": query, "agent_id": agent_id, "channel": "api"}
    # knowledge_base_ids 只用于确实需要 WeKnora 内部检索的调用；章节写作
    # 由后端先经 /knowledge-search 检索并把命中注入 query，再以空列表调用
    # agent-chat，避免对超长提示词重复做 embedding/rerank 检索。
    if knowledge_base_ids:
        body["knowledge_base_ids"] = list(knowledge_base_ids)
    limit = _long_query_chars()
    if limit > 0 and len(query) > limit:
        # BM25 over a 100k+ character chapter prompt takes minutes; semantic
        # retrieval is fast and the full prompt still reaches the model.
        body["disable_keywords_match"] = True
    return body


def _sse_events(reader):
    """解析 SSE 流，逐个 yield 反序列化后的事件 dict。

    遵循 SSE 协议：多行 data: 用换行连接，空行结束一个事件；忽略 event: 行，
    处理开头的 BOM。见 WeKnora client/agent.go 的 processAgentSSEStream。
    """
    data_lines = []
    first = True
    for raw in reader:
        line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if first:
            line = line.lstrip("﻿")
            first = False
        line = line.rstrip("\r\n")
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            data_lines.append(value)
        elif line == "" and data_lines:
            payload = "\n".join(data_lines)
            data_lines = []
            try:
                event = json.loads(payload)
            except json.JSONDecodeError:
                raise WeKnoraError("WeKnora SSE 事件不是有效 JSON") from None
            if not isinstance(event, dict) or not isinstance(event.get("response_type"), str):
                raise WeKnoraError("WeKnora SSE 事件结构不合法")
            yield event


class WeKnoraClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 120.0,
                 use_env_proxy: bool = False):
        base_url = base_url.rstrip("/")
        if not base_url:
            raise WeKnoraError("WEKNORA_BASE_URL 不能为空")
        if not api_key:
            raise WeKnoraError("缺少 WEKNORA_API_KEY")
        self.base_url = base_url
        self.api_key = api_key
        self.timeout = timeout
        # WeKnora 通常是内网/本机服务，不应经过系统 HTTP(S)_PROXY：走代理会在
        # 高并发下额外消耗本地端口并放大连接失败。仅当显式要求时才沿用环境代理。
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({} if not use_env_proxy else None))

    def _headers(self) -> dict:
        return {"X-API-Key": self.api_key, "Content-Type": "application/json"}

    @staticmethod
    def _retry_delay(base_delay: float, attempt: int, cap: float = 20.0) -> None:
        """指数退避并加抖动，避免并发重试同时撞上同一段网络压力窗口。"""
        delay = min(cap, base_delay * (2 ** attempt))
        time.sleep(delay + random.uniform(0, delay * 0.3))

    def _request(self, method: str, path: str, body: dict | None = None,
                 attempts: int = 5, base_delay: float = 1.0) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        for attempt in range(attempts):
            request = urllib.request.Request(
                self.base_url + path, data=data, method=method, headers=self._headers()
            )
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    raise WeKnoraError("WeKnora 响应结构不合法")
                return payload
            except urllib.error.HTTPError as error:
                # 5xx 视为瞬态可重试；4xx 立即失败。
                if error.code >= 500 and attempt < attempts - 1:
                    self._retry_delay(base_delay, attempt)
                    continue
                raise WeKnoraError(f"WeKnora 请求失败（HTTP {error.code}）") from None
            except (OSError, HTTPException):
                # 连接/流读取类瞬态错误（含 Windows 10048 端口耗尽）退避重试。
                if attempt < attempts - 1:
                    self._retry_delay(base_delay, attempt)
                    continue
                raise WeKnoraError("WeKnora 连接或响应读取失败") from None
            except ValueError:
                # JSON 解析失败是永久性错误（响应结构异常），不重试。
                raise WeKnoraError("WeKnora 响应结构不合法") from None
        raise WeKnoraError("WeKnora 连接或响应读取失败")

    def create_session(self, title: str) -> str:
        """新建一个会话，返回 session_id。"""
        payload = self._request("POST", "/sessions", {"title": title})
        try:
            session_id = payload["data"]["id"]
            if not isinstance(session_id, str) or not session_id.strip():
                raise TypeError
            return session_id
        except (KeyError, TypeError):
            raise WeKnoraError("创建会话失败：响应缺少 data.id") from None

    def search_knowledge(self, query: str, knowledge_base_ids: list[str],
                         match_count: int = 6) -> list[dict]:
        payload = self._request('POST', '/knowledge-search', {
            'query': query, 'knowledge_base_ids': list(knowledge_base_ids),
            'match_count': int(match_count)})
        hits = payload.get('data')
        if payload.get('success') is False or not isinstance(hits, list) or any(not isinstance(h, dict) for h in hits):
            raise WeKnoraError('知识库检索响应不合法，章节未生成')
        if any(not isinstance(h.get('id'), str) or not h['id'].strip()
               or not isinstance(h.get('content'), str) or not h['content'].strip() for h in hits):
            raise WeKnoraError('知识库检索片段缺少标识或正文，章节未生成')
        return hits

    def _open_stream(self, request, attempts: int = 5, base_delay: float = 1.0):
        """建立 agent-chat 流。仅在开始读取前重试，避免重复生成整章。"""
        for attempt in range(attempts):
            try:
                return self._opener.open(request, timeout=self.timeout)
            except urllib.error.HTTPError as error:
                if error.code >= 500 and attempt < attempts - 1:
                    self._retry_delay(base_delay, attempt)
                    continue
                raise WeKnoraError(f"agent-chat 请求失败（HTTP {error.code}）") from None
            except (OSError, HTTPException):
                if attempt < attempts - 1:
                    self._retry_delay(base_delay, attempt)
                    continue
                raise WeKnoraError("无法连接 WeKnora") from None

    def agent_chat(
        self,
        session_id: str,
        query: str,
        agent_id: str,
        knowledge_base_ids: list[str] | None = None,
    ) -> AgentChatResult:
        """发起一次 agent-chat，拼接所有 answer 事件得到完整 Markdown。"""
        body = _agent_chat_body(query, agent_id, knowledge_base_ids)
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + f"/agent-chat/{session_id}", data=data, method="POST", headers=self._headers()
        )
        started = time.monotonic()
        response = self._open_stream(request)

        answer_chunks = []
        references = []
        completed = False
        usage = None
        duration_ms = None
        model_id = None
        try:
            with response:
                for event in _sse_events(response):
                    response_type = event["response_type"]
                    if response_type == "answer":
                        content = event.get("content")
                        if not isinstance(content, str):
                            raise WeKnoraError("WeKnora answer 事件缺少文本 content")
                        answer_chunks.append(content)
                    elif response_type == "references":
                        containers = [event]
                        if isinstance(event.get('data'), dict):
                            containers.append(event['data'])
                        for container in containers:
                            for key in ('references', 'knowledge_references'):
                                incoming = container.get(key, [])
                                if incoming is None:
                                    continue
                                if not isinstance(incoming, list) or any(not isinstance(ref, dict) for ref in incoming):
                                    raise WeKnoraError("WeKnora references 事件结构不合法")
                                for ref in incoming:
                                    if ref not in references:
                                        references.append(ref)
                    elif response_type == "error":
                        detail = str(event.get('content', 'unknown')).replace(self.api_key, "[redacted]")[:300]
                        raise WeKnoraError(f"agent 返回错误：{detail}")
                    elif response_type == "complete":
                        completed = True
                        payload = event.get('data') if isinstance(event.get('data'), dict) else {}
                        # WeKnora 把本轮聚合用量放在 complete 事件顶层 usage 与
                        # data.usage（兼容旧版本只在 data 中携带的情况）。
                        usage = _normalize_usage(event.get('usage')) or _normalize_usage(payload.get('usage'))
                        raw_ms = payload.get('total_duration_ms')
                        if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool) and raw_ms >= 0:
                            duration_ms = round(float(raw_ms), 1)
                        raw_model = payload.get('model_id')
                        if isinstance(raw_model, str) and raw_model.strip():
                            model_id = raw_model.strip()[:120]
                        break
        except (OSError, UnicodeError, HTTPException):
            raise WeKnoraError("WeKnora 响应流读取失败，章节未保存") from None
        if not completed:
            raise WeKnoraError("WeKnora 响应中断，未收到 complete 事件，章节未保存")
        if duration_ms is None:
            duration_ms = round((time.monotonic() - started) * 1000.0, 1)
        return AgentChatResult(answer="".join(answer_chunks), references=references,
                               usage=usage, duration_ms=duration_ms, model_id=model_id)

    def list_agents(self) -> list[dict]:
        """列出当前租户可见的智能体，返回 data 列表。"""
        return self._list("/agents")

    def list_knowledge_bases(self) -> list[dict]:
        """列出当前租户可见的知识库，返回 data 列表。"""
        return self._list("/knowledge-bases")

    def list_knowledge(self, kb_id: str, page_size: int = 100) -> list[dict]:
        """列出法规库中的全部文档（不含正文）。"""
        path = f"/knowledge-bases/{urllib.parse.quote(str(kb_id), safe='')}/knowledge"
        return self._list_paged(path, page_size=page_size)

    def list_chunks(self, knowledge_id: str, page_size: int = 100) -> list[dict]:
        """列出单个文档的全部分块（含正文）。"""
        path = f"/chunks/{urllib.parse.quote(str(knowledge_id), safe='')}"
        return self._list_paged(path, page_size=page_size)

    def _list(self, path: str) -> list[dict]:
        items = self._request("GET", path).get("data") or []
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise WeKnoraError("WeKnora 资源列表结构不合法")
        return items

    def _list_paged(self, path: str, page_size: int = 100) -> list[dict]:
        page_size = max(1, min(int(page_size), 100))
        items: list[dict] = []
        page = 1
        while page <= 100:
            separator = '&' if '?' in path else '?'
            payload = self._request(
                'GET', f'{path}{separator}page={page}&page_size={page_size}')
            if payload.get('success') is False:
                raise WeKnoraError('WeKnora 资源列表请求失败')
            rows = payload.get('data') or []
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise WeKnoraError('WeKnora 资源列表结构不合法')
            items.extend(rows)
            total = payload.get('total')
            if isinstance(total, str) and total.isdigit():
                total = int(total)
            if (not rows or len(rows) < page_size
                    or (isinstance(total, int) and len(items) >= total)):
                break
            page += 1
        return items
