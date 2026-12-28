import asyncio

import pytest

from stdio_bridge import gateway_url, main


@pytest.mark.parametrize('base', ['http://example.org', 'https://user@example.org',
                                  'http://127.0.0.1:8765', 'https://example.org/?a=b',
                                  'https://example.org/other', 'https://example.org/#part'])
def test_untrusted_gateway(base: str) -> None:
    with pytest.raises(ValueError):
        gateway_url(base)


@pytest.mark.parametrize('base', ['http://127.0.0.1:18765', 'https://example.org'])
def test_gateway_endpoint(base: str) -> None:
    assert gateway_url(base + '/') == base + '/mcp'


def test_token_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('MEM0_MCP_TOKEN', raising=False)
    monkeypatch.delenv('MUSERECALL_URL', raising=False)
    with pytest.raises(SystemExit, match='MEM0_MCP_TOKEN'):
        asyncio.run(main())
