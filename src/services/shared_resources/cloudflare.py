"""Authenticated, bounded transport for deploy/cloudflare-computer. No provider account token."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
from dataclasses import dataclass, field

import httpx


class WorkspaceError(Exception):
    """Only fixed error codes may cross the adapter boundary."""


@dataclass(frozen=True)
class CloudflareComputer:
    origin: str
    key: str = field(repr=False)
    calls: int = 100
    executions: int = 0

    @classmethod
    def configured(cls):
        origin = os.getenv('AOITALK_COMPUTER_ORIGIN', '')
        if not re.fullmatch(r'https://(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}', origin):
            return None
        # Host-bound credential, not inherited by runtimes or copied into app settings.
        try:
            import win32cred
            blob = win32cred.CredRead('AoiTalk/Computer/' + origin[8:], 1)['CredentialBlob']
            key = blob.decode('utf-16-le') if isinstance(blob, bytes) else blob
        except (ImportError, OSError, ValueError, KeyError):
            return None
        except Exception:  # pywintypes.error on a missing credential
            return None
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', key):
            return None
        try:
            calls = int(os.getenv('AOITALK_COMPUTER_DAILY', '0'))
            executions = int(os.getenv('AOITALK_COMPUTER_CODE_MONTHLY', '0'))
        except ValueError:
            return None
        if not 1 <= calls <= 1000 or not 0 <= executions <= 500:
            return None
        return cls(origin, key, calls, executions)

    async def send(self, workspace, seq, action, **fields):
        payload = {'workspace': workspace, 'seq': seq, 'action': action, **fields}
        try:
            async with asyncio.timeout(18), httpx.AsyncClient(
                trust_env=False, follow_redirects=False, timeout=15,
            ) as client, client.stream(
                'POST', self.origin + '/v1/workspace', json=payload,
                headers={'Authorization': 'Bearer ' + self.key, 'Accept-Encoding': 'identity'},
            ) as response:
                if response.status_code in (401, 403, 404):
                    raise WorkspaceError('authentication')
                if response.status_code == 429:
                    raise WorkspaceError('rate_limit')
                if response.status_code != 200 or response.headers.get('content-encoding', 'identity') != 'identity':
                    raise WorkspaceError('unavailable')
                raw = bytearray()
                async for chunk in response.aiter_raw():
                    if len(raw) + len(chunk) > 524288:
                        raise WorkspaceError('output_limit')
                    raw.extend(chunk)
            if self.key.encode() in raw:
                raise WorkspaceError('blocked')
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise WorkspaceError('protocol')
            if 'result' not in data:
                error = data.get('error')
                raise WorkspaceError(error if error in ('busy', 'stale', 'ENOENT', 'EEXIST', 'EISDIR',
                    'ENOTDIR', 'storage_limit', 'output_limit', 'operation_failed') else 'protocol')
            result = data['result']
            if action == 'exec' and not isinstance(result, dict):
                raise WorkspaceError('protocol')
            if action == 'download':
                content = base64.b64decode(result['data'], validate=True)
                if hashlib.sha256(content).hexdigest() != fields['sha256']:
                    raise WorkspaceError('integrity')
            if action == 'publish' and not re.fullmatch(r'https://[a-z0-9.-]+/' + fields['sha256'], result['url']):
                raise WorkspaceError('protocol')
            if action == 'artifact' and not re.fullmatch('[a-f0-9]{64}', result['sha256']):
                raise WorkspaceError('protocol')
            if action == 'connect' and not all(type(result[k]) is bool for k in ('code', 'clone', 'publish')):
                raise WorkspaceError('protocol')
            return result, int(data.get('storage', 0))
        except (httpx.HTTPError, TimeoutError):
            raise WorkspaceError('disconnected') from None
        except (ValueError, KeyError, TypeError, RecursionError):
            raise WorkspaceError('protocol') from None
