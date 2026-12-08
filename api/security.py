"""
Seguridad de la API: API key + rate limit por IP.

- require_api_key: exige la cabecera X-API-Key igual a la variable de entorno API_KEY.
  Si API_KEY no está definida la API falla cerrada (503) en vez de quedar abierta.
- rate_limit: límite de peticiones por minuto por IP (RATE_LIMIT_PER_MINUTE, por defecto 60).
  Es en memoria y de ventana fija: vale porque uvicorn corre con un solo worker (ver Dockerfile).
"""
import logging
import os
import secrets
import threading
import time

from fastapi import HTTPException, Request, Security
from fastapi.security import APIKeyHeader

logger = logging.getLogger(__name__)

DEFAULT_RATE_LIMIT_PER_MINUTE = 60
WINDOW_SECONDS = 60

if not os.environ.get("API_KEY"):
    logger.warning("API_KEY no está definida: los endpoints protegidos responderán 503 hasta que se configure")

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(provided: str | None = Security(api_key_header)):
    """Dependencia de FastAPI: valida la cabecera X-API-Key."""
    expected = os.environ.get("API_KEY")
    if not expected:
        logger.error("Petición rechazada: API_KEY no está configurada en el servidor")
        raise HTTPException(status_code=503, detail="API key no configurada en el servidor")

    # compare_digest en tiempo constante; encode() evita TypeError con caracteres no ASCII
    if not provided or not secrets.compare_digest(provided.encode(), expected.encode()):
        raise HTTPException(
            status_code=401,
            detail="API key inválida o ausente",
            headers={"WWW-Authenticate": "ApiKey"},
        )


def client_ip(request: Request) -> str:
    """
    IP del cliente detrás del proxy (Traefik en Coolify).

    Se usa la ÚLTIMA entrada de X-Forwarded-For: es la que añade nuestro proxy; las anteriores
    las puede falsificar el cliente. Sin la cabecera (acceso directo) se usa la IP del socket.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"


_rate_lock = threading.Lock()
_rate_window = None
_rate_counts: dict[str, int] = {}


def _limit_per_minute() -> int:
    try:
        return max(1, int(os.environ.get("RATE_LIMIT_PER_MINUTE", DEFAULT_RATE_LIMIT_PER_MINUTE)))
    except ValueError:
        return DEFAULT_RATE_LIMIT_PER_MINUTE


def rate_limit(request: Request):
    """Dependencia de FastAPI: máximo de peticiones por minuto por IP; responde 429 al pasarse."""
    global _rate_window
    ip = client_ip(request)
    now = time.time()
    window = int(now // WINDOW_SECONDS)

    with _rate_lock:
        if window != _rate_window:
            # Ventana nueva: se vacía todo, así la memoria queda acotada sin limpieza extra
            _rate_window = window
            _rate_counts.clear()
        _rate_counts[ip] = _rate_counts.get(ip, 0) + 1
        exceeded = _rate_counts[ip] > _limit_per_minute()

    if exceeded:
        retry_after = max(1, WINDOW_SECONDS - int(now % WINDOW_SECONDS))
        logger.warning(f"Rate limit superado por {ip}")
        raise HTTPException(
            status_code=429,
            detail="Demasiadas peticiones",
            headers={"Retry-After": str(retry_after)},
        )
