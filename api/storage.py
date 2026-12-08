"""
Almacenamiento en Redis con respaldo.

Usa primero el Redis local (REDIS_URL, p. ej. el servicio "redis" de docker-compose) y solo
recurre a Upstash (REST) cuando el local falla (sin conexión, timeout...). Si el local responde
que una clave no existe, eso es una respuesta válida y NO se consulta Upstash.

Los clientes se crean de forma perezosa y redis-py reconecta solo, así que cuando el Redis local
vuelve a estar disponible se retoma en la siguiente operación sin reiniciar la app.
"""
import logging
import os

import redis as redis_py
from redis.exceptions import RedisError
from upstash_redis import Redis as UpstashRedis

logger = logging.getLogger(__name__)

# Si el Redis local no responde, no queremos bloquear la petición mucho antes de caer a Upstash
LOCAL_TIMEOUT_SECONDS = 2


class FallbackRedis:
    def __init__(self):
        self._local = None
        self._upstash = None

    def _local_client(self):
        url = os.environ.get("REDIS_URL")
        if not url:
            return None
        if self._local is None:
            self._local = redis_py.Redis.from_url(
                url,
                socket_connect_timeout=LOCAL_TIMEOUT_SECONDS,
                socket_timeout=LOCAL_TIMEOUT_SECONDS,
                decode_responses=True,
            )
        return self._local

    def _upstash_client(self):
        if not (os.environ.get("UPSTASH_REDIS_REST_URL") and os.environ.get("UPSTASH_REDIS_REST_TOKEN")):
            return None
        if self._upstash is None:
            self._upstash = UpstashRedis.from_env()
        return self._upstash

    def _run(self, op, *args, **kwargs):
        local_error = None
        local = self._local_client()
        if local is not None:
            try:
                return getattr(local, op)(*args, **kwargs)
            except (RedisError, OSError) as e:
                local_error = e
                logger.warning(f"Redis local no disponible ({e!r}); usando Upstash")

        upstash = self._upstash_client()
        if upstash is None:
            raise RuntimeError(
                "Ningún Redis disponible: el local falló o no está configurado (REDIS_URL) "
                "y Upstash no está configurado (UPSTASH_REDIS_REST_URL/TOKEN)"
            ) from local_error
        return getattr(upstash, op)(*args, **kwargs)

    def get(self, key):
        return self._run("get", key)

    def set(self, key, value, ex=None):
        return self._run("set", key, value, ex=ex)
