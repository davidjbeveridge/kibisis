"""Credential-free client configuration adapters; no HTTP transport or OAuth flows."""
from urllib.parse import urlsplit

from .core import RegistryError, validate


def validate_cliproxyapi(provider):
    if provider.get('adapter') != 'cliproxyapi':
        return
    if provider.get('protocol') != 'openai' or provider.get('auth') != 'reference':
        raise RegistryError('CLIProxyAPI uses the OpenAI-compatible interface and a frontend key reference')
    if urlsplit(provider.get('endpoint', '')).path.rstrip('/') != '/v1':
        raise RegistryError('CLIProxyAPI base endpoint must end in /v1')
    if set(provider.get('secretRefs', {})) != {'apiKey'}:
        raise RegistryError('CLIProxyAPI stores only a frontend apiKey reference, never upstream tokens')
    if provider.get('wireApi') not in ('chat-completions', 'responses'):
        raise RegistryError('explicit CLIProxyAPI wire API required')
    if not provider.get('upstreamIdentity'):
        raise RegistryError('explicit nonsecret upstream account identity required')


def provider_plan(doc, project=None, client='openai', profile=None):
    """Deprecated value-free diagnostic. No inference client configuration is emitted."""
    from .inference_boundary import legacy_warnings
    validate(doc, resolved=True)
    if client not in ('openai', 'codex'):
        raise RegistryError('unsupported client adapter')
    return {'schemaVersion': 1, 'deprecated': True, 'previewOnly': True,
            'applied': False, 'verifiedTraffic': False, 'inferenceOwner': 'harness/operator',
            'warnings': legacy_warnings(doc),
            'instruction': 'Use a separately managed harness configuration for inference.'}
