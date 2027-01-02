"""Check the AoiTalk Worker listener or its existing HTTPS route."""
import argparse
from urllib.parse import urlsplit
import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin', default='http://127.0.0.1:8768')
    args = parser.parse_args()
    origin = args.origin.rstrip('/')
    p = urlsplit(origin)
    if (p.scheme != 'https' and origin != 'http://127.0.0.1:8768') or not p.hostname or p.username or p.password or p.path or p.query or p.fragment:
        parser.error('Use an HTTPS origin or the local default')
    with httpx.Client(timeout=8, follow_redirects=False, trust_env=False, headers={'Accept': 'application/json, text/event-stream'}) as client:
        health = client.get(origin + '/aoitalk-worker/health')
        health.raise_for_status()
        if health.json().get('service') != 'aoitalk-worker-gateway':
            raise RuntimeError('Unexpected worker service')
        if client.post(origin + '/aoitalk-worker/api', json={'action': 'list'}).status_code != 401:
            raise RuntimeError('Worker API did not reject a missing token')
        response = client.post(origin + '/aoitalk-worker/mcp', json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
            'params': {'protocolVersion': '2025-03-26', 'capabilities': {}, 'clientInfo': {'name': 'setup', 'version': '1'}},
        })
        response.raise_for_status()
        if 'result' not in response.json():
            raise RuntimeError('Worker MCP initialization failed')
    print('Worker health, authentication and MCP discovery OK')


if __name__ == '__main__':
    main()
