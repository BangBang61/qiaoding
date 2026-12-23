import os
import unittest
import urllib.request
from unittest import mock

from app.generation.weknora_client import WeKnoraClient, WeKnoraError


class FakeResponse:
    def __init__(self, payload=b'{}'):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeStream:
    def __init__(self, lines):
        self.lines = lines

    def __iter__(self):
        return iter([line.encode('utf-8') for line in self.lines])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class RetryTests(unittest.TestCase):
    def test_request_retries_transient_connection_errors(self):
        client = WeKnoraClient('http://localhost:8080/api/v1', 'key')
        failures = [OSError(10048, 'address already in use'),
                    OSError(10054, 'connection reset')]

        def open_side_effect(request, timeout=None):
            if failures:
                raise failures.pop(0)
            return FakeResponse(b'{"data": {"id": "session-1"}}')

        with mock.patch.object(client._opener, 'open', side_effect=open_side_effect), \
                mock.patch('app.generation.weknora_client.time.sleep') as sleep:
            self.assertEqual(client.create_session('title'), 'session-1')
        self.assertEqual(sleep.call_count, 2)

    def test_request_gives_up_after_configured_attempts(self):
        client = WeKnoraClient('http://localhost:8080/api/v1', 'key')
        with mock.patch.object(client._opener, 'open',
                               side_effect=OSError(10048, 'address already in use')) as open_mock, \
                mock.patch('app.generation.weknora_client.time.sleep'):
            with self.assertRaises(WeKnoraError):
                client.search_knowledge('query', ['kb-1'])
        self.assertEqual(open_mock.call_count, 5)

    def test_agent_chat_retries_only_before_stream_starts(self):
        client = WeKnoraClient('http://localhost:8080/api/v1', 'key')
        stream = FakeStream([
            'data: {"response_type":"answer","content":"ok"}\n',
            '\n',
            'data: {"response_type":"complete"}\n',
            '\n',
        ])
        attempts = [OSError(10048, 'address already in use'), stream]

        def open_side_effect(request, timeout=None):
            item = attempts.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with mock.patch.object(client._opener, 'open', side_effect=open_side_effect), \
                mock.patch('app.generation.weknora_client.time.sleep'):
            result = client.agent_chat('session-1', 'query', 'agent-1')
        self.assertEqual(result.answer, 'ok')
        self.assertEqual(result.references, [])


class ProxyTests(unittest.TestCase):
    def test_environment_proxy_is_ignored_by_default(self):
        env = {'HTTP_PROXY': 'http://127.0.0.1:7890',
               'HTTPS_PROXY': 'http://127.0.0.1:7890',
               'http_proxy': 'http://127.0.0.1:7890',
               'https_proxy': 'http://127.0.0.1:7890'}
        with mock.patch.dict(os.environ, env, clear=False):
            client = WeKnoraClient('http://weknora.internal:8080/api/v1', 'key')
        handlers = [h for h in client._opener.handlers
                    if isinstance(h, urllib.request.ProxyHandler)]
        # ProxyHandler({}) 不注册任何代理方法，opener 中也不保留代理处理器，
        # 即请求直连 WeKnora，不受 HTTP(S)_PROXY 影响。
        self.assertEqual(handlers, [])

    def test_environment_proxy_can_be_enabled_explicitly(self):
        env = {'HTTP_PROXY': 'http://127.0.0.1:7890',
               'HTTPS_PROXY': 'http://127.0.0.1:7890',
               'http_proxy': 'http://127.0.0.1:7890',
               'https_proxy': 'http://127.0.0.1:7890'}
        with mock.patch.dict(os.environ, env, clear=False):
            client = WeKnoraClient('http://weknora.internal:8080/api/v1', 'key',
                                   use_env_proxy=True)
        handlers = [h for h in client._opener.handlers
                    if isinstance(h, urllib.request.ProxyHandler)]
        self.assertTrue(any(handlers[0].proxies.get(key) for key in ('http', 'https')))


if __name__ == '__main__':
    unittest.main()
