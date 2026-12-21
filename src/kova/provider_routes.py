"""Authenticated provider management shared by desktop and terminal clients."""
from __future__ import annotations

import asyncio
import re
import secrets
import time
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from kova import modes, provider_auth, providers, egress
from kova.config import Config, ProviderEntry, save_config
from kova.pairing import require_capability


class ProviderBody(BaseModel):
    kind: str = 'custom'
    id: str = ''
    name: str = ''
    base_url: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    auth: dict = Field(default_factory=dict, repr=False)
    consent: bool = False
    models: list[str] = Field(default_factory=list)
    active: str | None = None
    legacy_name: str | None = None
    login_id: str | None = None


class ProviderModelsBody(BaseModel):
    models: list[str] = Field(default_factory=list)
    active: str | None = None


#: How long one provider's model catalog is reused between model-picker opens.
#: Long enough that opening the composer twice never waits on the network,
#: short enough that a model added upstream shows up without a restart.
CATALOG_TTL = 60.0


def public_provider(p: ProviderEntry) -> dict:
    return {'id': p.id, 'name': p.name, 'kind': p.kind, 'base_url': p.base_url,
            'adapter': p.adapter, 'authenticated': bool(p.api_key or p.auth.get('access_token') or p.auth.get('source')),
            'account': p.auth.get('email', ''),
            'capabilities': sorted(providers.capabilities(p))}


def public_spec(spec: providers.ProviderSpec) -> dict:
    """One catalog entry with its declared capabilities as a JSON list."""
    return {**asdict(spec), 'capabilities': sorted(providers.spec_capabilities(spec))}


def install_provider_routes(app, config: Config, require_token):
    from fastapi.exceptions import RequestValidationError
    from fastapi.exception_handlers import request_validation_exception_handler
    from fastapi.responses import JSONResponse

    @app.exception_handler(RequestValidationError)
    async def safe_validation(request, exc):
        if request.url.path.startswith('/providers') or request.url.path == '/models':
            return JSONResponse(status_code=422, content={'detail': 'Invalid provider fields. Check the address, key and headers.'})
        return await request_validation_exception_handler(request, exc)

    router = APIRouter(dependencies=[Depends(require_token)])
    write = [Depends(require_capability('providers:write'))]
    pending: dict = {}

    async def build(body: ProviderBody):
        if body.base_url:
            egress.check_url(body.base_url)
        identifier = body.id or body.kind
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', identifier):
            raise providers.ProviderError('Connection name must contain only letters, numbers, hyphens or underscores.')
        base_url = body.base_url
        if body.kind == 'local':
            from kova import server_finder
            found = await asyncio.to_thread(server_finder.connect, base_url or '', api_key=body.api_key)
            if not found.answered:
                raise providers.ProviderError('Could not reach that server. Check the address and try again.')
            base_url = found.base_url
        p = providers.make_provider(body.kind, identifier=identifier, name=body.name or identifier,
                                    base_url=base_url, api_key=body.api_key, headers=body.headers)
        # The provider kind declares how it authenticates; reject anything else.
        caps = providers.capabilities(p)
        if body.consent and 'harness_login' not in caps:
            raise providers.ProviderError('Only an installed agent login needs consent.')
        if body.auth and 'harness_login' not in caps and ('browser_login' not in caps or body.auth.get('source')):
            raise providers.ProviderError('Sign in using the provider login flow.')
        if body.auth and 'browser_login' in caps:
            p.auth = body.auth  # CLI-owned login, sent over the authenticated loopback API only
        if 'harness_login' in caps:
            provider_auth.reuse_codex(p, consent=body.consent)
        if body.login_id:
            attempt = pending.get(body.login_id)
            if not attempt or not attempt.done.is_set() or not attempt.result or attempt.error or 'browser_login' not in caps:
                raise providers.ProviderError('Finish sign-in before adding this provider.')
            p.auth = dict(attempt.result)
        return p

    async def catalog(p):
        try:
            return await asyncio.to_thread(providers.list_models, p)
        except providers.ProviderError as exc:
            raise HTTPException(400, str(exc)) from None

    catalogs: dict[str, tuple[float, list[str]]] = {}

    def forget(identifier: str | None = None) -> None:
        """Drop cached catalogs after anything that can change them."""
        if identifier is None:
            catalogs.clear()
        else:
            catalogs.pop(identifier, None)

    def connected(identifier: str) -> ProviderEntry:
        config.bind_providers()
        p = next((p for p in config.providers if p.id == identifier), None)
        if p is None:
            raise HTTPException(404, 'No provider with that name.')
        return p

    @router.get('/providers/catalog')
    async def choices():
        return {'providers': [public_spec(s) for s in providers.CATALOG],
                'harness_available': provider_auth.detect_harness()}

    @router.get('/capabilities')
    async def contract(model: str | None = None):
        """The capability contract, for every UI layer to consult.

        Without a query the contract describes the active model; ``?model=``
        describes one named model, so a composer can gate the selection it
        actually sends. An unknown name is a 404 rather than a silent fallback
        to a different model's declarations.

        ``capabilities`` is what that model's provider declares; ``offered`` is
        what each chat mode offers once every gate has agreed (see
        :data:`kova.providers.CAPABILITY_GATES`), which is what a UI reads for
        the mode it is in. The server enforces the same declarations, so a
        client that forces an unsupported action is refused rather than
        silently obeyed.
        """
        config.bind_providers()
        if model:
            entry = next((m for m in config.models if m.name == model), None)
            if entry is None:
                raise HTTPException(404, f"unknown model '{model}'")
        else:
            try:
                entry = config.active_model()
            except KeyError:
                entry = None
        provider = entry._provider if entry is not None else None
        caps = providers.capabilities(provider)
        if entry is None or not entry.vision:
            caps = caps - {'vision'}
        return {'provider': provider.id if provider else '',
                'capabilities': sorted(caps),
                'offered': {mode: sorted(providers.offered(provider, mode) & caps | (providers.offered(provider, mode) & {'approvals'})) for mode in modes.MODES}}

    @router.get('/providers')
    async def listing():
        config.bind_providers()
        return [public_provider(p) for p in config.providers]

    @router.get('/providers/{identifier}/models',
                dependencies=[Depends(require_capability('models:read'))])
    async def provider_models(identifier: str):
        """Every model one connected provider offers, for the pickers.

        The connection already holds the credentials, so this asks the provider
        and never prompts. One catalog is cached for a minute, so opening the
        composer twice does not wait on the network twice.
        """
        p = connected(identifier)
        cached = catalogs.get(identifier)
        if cached is not None and time.monotonic() - cached[0] < CATALOG_TTL:
            return {'models': cached[1]}
        models = await catalog(p)
        catalogs[identifier] = (time.monotonic(), models)
        return {'models': models}

    @router.post('/providers/{identifier}/diagnostics',
                  dependencies=[Depends(require_capability('models:read'))])
    async def provider_diagnostics(identifier: str):
        """Probe exactly one saved connection and report non-sensitive health data.

        This deliberately bypasses the model-catalog cache: the user asked to
        test the connection now. providers.list_models contacts only this
        provider's configured URL, applies Local only, and sanitizes errors.
        """
        p = connected(identifier)
        started = time.monotonic()
        models = await catalog(p)
        return {'ok': True, 'model_count': len(models),
                'latency_ms': round((time.monotonic() - started) * 1000),
                'capabilities': sorted(providers.capabilities(p))}

    @router.post('/providers/{identifier}/models', dependencies=write)
    async def provider_add_models(identifier: str, body: ProviderModelsBody):
        """Add more models from a provider that is already connected."""
        p = connected(identifier)
        available = await catalog(p)
        unknown = [m for m in body.models if m not in available]
        if not body.models:
            raise HTTPException(400, 'Choose models from this provider catalog.')
        if unknown or (body.active and body.active not in available):
            raise HTTPException(400, 'Choose models from this provider catalog.')
        try:
            added = providers.add_models(config, identifier, body.models, active=body.active)
        except providers.ProviderError as exc:
            raise HTTPException(400, str(exc)) from None
        forget(identifier)
        return {'added': added, 'provider': public_provider(p)}

    @router.post('/providers/validate', dependencies=write)
    async def validate(body: ProviderBody):
        try:
            p = await build(body)
        except providers.ProviderError as exc:
            raise HTTPException(400, str(exc)) from None
        return {'models': await catalog(p)}

    @router.post('/providers', dependencies=write)
    async def add(body: ProviderBody):
        try:
            p = await build(body)
            available = await catalog(p)
            if not body.models or any(m not in available for m in body.models) or (body.active and body.active not in body.models):
                raise providers.ProviderError('Choose models from this provider catalog, including an active model.')
            providers.install_provider(config, p, body.models, body.active)
            if body.legacy_name:
                config.active_model().name = body.legacy_name
                config.active = body.legacy_name
                save_config(config)
            if body.login_id:
                pending.pop(body.login_id, None)
            forget(p.id)
            return public_provider(p)
        except providers.ProviderError as exc:
            raise HTTPException(400, str(exc)) from None

    @router.delete('/providers/{identifier}', dependencies=write)
    async def remove(identifier: str):
        try:
            providers.remove_provider(config, identifier)
        except providers.ProviderError as exc:
            raise HTTPException(404, str(exc)) from None
        forget(identifier)
        return {'ok': True}

    @router.post('/providers/{identifier}/logout', dependencies=write)
    async def logout(identifier: str):
        p = next((p for p in config.providers if p.id == identifier), None)
        if not p:
            raise HTTPException(404, 'No provider with that name.')
        confirmed = await asyncio.to_thread(provider_auth.logout, p)
        for model in config.models:
            if model.provider == identifier:
                model.api_key = None
        save_config(config)
        forget(identifier)
        return {'ok': True, 'remote_revocation_confirmed': confirmed}

    @router.post('/providers/{identifier}/login', dependencies=write)
    async def login(identifier: str, body: ProviderBody):
        egress.check_external_process()
        p = next((p for p in config.providers if p.id == identifier), None)
        if not p:
            raise HTTPException(404, 'No provider with that name.')
        caps = providers.capabilities(p)
        if body.api_key and 'api_key' not in caps:
            raise HTTPException(400, f'{p.name} does not use an API key.')
        if body.consent and 'harness_login' not in caps:
            raise HTTPException(400, 'Only an installed agent login needs consent.')
        if body.auth and 'harness_login' not in caps and ('browser_login' not in caps or body.auth.get('source')):
            raise HTTPException(400, 'Use the provider sign-in flow with explicit consent.')
        candidate = ProviderEntry(p.id, p.name, p.base_url, p.kind, p.adapter,
                                  api_key=body.api_key, headers=dict(p.headers), auth=dict(body.auth or p.auth))
        candidate._home = config.home
        try:
            if 'harness_login' in caps:
                provider_auth.reuse_codex(candidate, consent=body.consent)
            await catalog(candidate)
        except providers.ProviderError as exc:
            raise HTTPException(400, str(exc)) from None
        p.auth, p.api_key = candidate.auth, candidate.api_key
        for model in config.models:
            if model.provider == identifier:
                model.api_key = p.api_key
        save_config(config)
        forget(identifier)
        return public_provider(p)

    @router.post('/providers/auth/start', dependencies=write)
    async def start():
        egress.check_url(provider_auth.ISSUER)
        # Bound pending listeners and expire them in LoginAttempt, including cancelled UI flows.
        for key, attempt in list(pending.items()):
            if attempt.done.is_set():
                pending.pop(key)
        if len(pending) >= 4:
            raise HTTPException(429, 'A sign-in is already pending. Finish it or retry in five minutes.')
        key = secrets.token_urlsafe(24)
        save_config(config)  # Persist host identity before the first browser authorization.
        p = providers.make_provider('chatgpt')
        p.auth['ext_agent_host_id'] = config.oauth_host_id
        attempt = provider_auth.LoginAttempt(p)
        pending[key] = attempt
        return {'login_id': key, 'url': attempt.url}

    @router.get('/providers/auth/{key}')
    async def login_status(key: str):
        attempt = pending.get(key)
        if not attempt:
            raise HTTPException(404, 'Sign-in expired. Please retry.')
        if attempt.error:
            raise HTTPException(400, attempt.error)
        return {'complete': bool(attempt.done.is_set() and attempt.result)}

    @router.delete('/providers/auth/{key}', dependencies=write)
    async def cancel(key: str):
        attempt = pending.pop(key, None)
        if attempt:
            attempt.cancel()
        return {'ok': True}

    app.include_router(router)
