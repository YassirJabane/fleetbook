import time
from typing import Any, Callable

import httpx
import jwt
from fastapi import HTTPException, Request, status
from jwt import PyJWK

from app.config import Settings, get_settings
from app.utils.logging import get_logger

logger = get_logger("auth")

JwksFetcher = Callable[[str], dict[str, Any]]


def _default_jwks_fetcher(certs_url: str) -> dict[str, Any]:
    with httpx.Client(timeout=5.0) as client:
        resp = client.get(certs_url)
        resp.raise_for_status()
        return resp.json()


class CloudflareAccessVerifier:
    """
    Verifica crittografica dei JWT emessi da Cloudflare Zero Trust Access.
    Controlla firma RS256 tramite JWKS pubblico del team, issuer, audience,
    scadenza e coerenza con l'header Cf-Access-Authenticated-User-Email.
    """

    def __init__(
        self,
        jwks_ttl_seconds: int = 3600,
        jwks_fetcher: JwksFetcher | None = None,
    ) -> None:
        self._jwks_ttl_seconds = jwks_ttl_seconds
        self._jwks_fetcher = jwks_fetcher or _default_jwks_fetcher
        self._cached_keys: dict[str, Any] = {}
        self._cache_expires_at: float = 0.0
        self._cached_domain: str = ""

    def clear_cache(self) -> None:
        self._cached_keys = {}
        self._cache_expires_at = 0.0
        self._cached_domain = ""

    def _get_signing_key(self, team_domain: str, kid: str | None) -> Any:
        now = time.monotonic()
        if (
            not self._cached_keys
            or now >= self._cache_expires_at
            or self._cached_domain != team_domain
            or (kid and kid not in self._cached_keys)
        ):
            certs_url = f"https://{team_domain}/cdn-cgi/access/certs"
            try:
                jwks_data = self._jwks_fetcher(certs_url)
            except Exception as exc:
                logger.warning("Impossibile recuperare JWKS Cloudflare Access", extra={"extra_data": {"error": str(exc)}})
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Servizio di verifica identità Cloudflare temporaneamente non disponibile",
                ) from exc

            keys_list = jwks_data.get("keys") or []
            parsed: dict[str, Any] = {}
            for jwk_dict in keys_list:
                key_id = jwk_dict.get("kid")
                if key_id:
                    parsed[key_id] = PyJWK.from_dict(jwk_dict).key
            if not parsed and keys_list:
                parsed["__default__"] = PyJWK.from_dict(keys_list[0]).key

            self._cached_keys = parsed
            self._cached_domain = team_domain
            self._cache_expires_at = now + self._jwks_ttl_seconds

        if kid and kid in self._cached_keys:
            return self._cached_keys[kid]
        if not kid and "__default__" in self._cached_keys:
            return self._cached_keys["__default__"]
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Chiave di firma JWT Cloudflare non riconosciuta",
        )

    def verify_jwt(self, token: str, settings: Settings) -> dict[str, Any]:
        if not settings.cf_access_team_domain or not settings.cf_access_aud:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Configurazione Cloudflare Access incompleta (CF_ACCESS_TEAM_DOMAIN / CF_ACCESS_AUD)",
            )

        try:
            unverified_header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token Cloudflare Access malformato",
            ) from exc

        alg = unverified_header.get("alg", "RS256")
        if alg not in {"RS256", "RS384", "RS512", "ES256"}:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Algoritmo JWT non consentito",
            )

        signing_key = self._get_signing_key(
            settings.cf_access_team_domain,
            unverified_header.get("kid"),
        )
        expected_issuer = f"https://{settings.cf_access_team_domain}"

        try:
            claims = jwt.decode(
                token,
                key=signing_key,
                algorithms=[alg],
                audience=settings.cf_access_aud,
                issuer=expected_issuer,
                options={
                    "require": ["exp", "iss", "aud"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Sessione Cloudflare Access scaduta",
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token Cloudflare Access non valido",
            ) from exc

        email = (claims.get("email") or "").strip().lower()
        if not email:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token Cloudflare Access privo di indirizzo email",
            )
        claims["email"] = email
        return claims


verifier = CloudflareAccessVerifier()


def extract_authenticated_email(request: Request, settings: Settings | None = None) -> str:
    """
    Estrae e verifica crittograficamente l'email dell'utente autenticato.
    In produzione è consentita SOLO l'autenticazione tramite JWT Cloudflare Access
    verificato contro il JWKS. L'header Cf-Access-Authenticated-User-Email non è
    mai accettato da solo senza un JWT valido corrispondente.
    In ENV=dev/test è consentito MOCK_USER_EMAIL (o X-Mock-User-Email) solo se
    non viene inviato un JWT Cloudflare esplicito.
    """
    cfg = settings or get_settings()

    jwt_token = request.headers.get("Cf-Access-Jwt-Assertion") or request.cookies.get("CF_Authorization")
    header_email = (request.headers.get("Cf-Access-Authenticated-User-Email") or "").strip().lower()

    if jwt_token:
        claims = verifier.verify_jwt(jwt_token, cfg)
        jwt_email = claims["email"]
        if header_email and header_email != jwt_email:
            logger.warning(
                "Discordanza tra header email Cloudflare e claim JWT",
                extra={"extra_data": {"header_email": header_email, "jwt_email": jwt_email}},
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Identità header non coerente con il token verificato",
            )
        return jwt_email

    # Modalità DEV / TEST mock esplicitamente vietata in production
    if not cfg.is_prod:
        mock_header = (request.headers.get("X-Mock-User-Email") or "").strip().lower()
        mock_cookie = (request.cookies.get("DEV_MOCK_EMAIL") or "").strip().lower() if cfg.is_dev else ""
        candidate = mock_header or mock_cookie or cfg.mock_user_email
        if candidate:
            return candidate

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Autenticazione Cloudflare Access richiesta",
    )
