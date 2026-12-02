"""Защита локальных сервисов от запросов с чужих сайтов (CSRF и DNS rebinding).

Агент и банк-заглушка слушают 127.0.0.1 и не требуют входа — как демо. Но браузер пользователя может открыть
вредоносную страницу, а она — обратиться к http://127.0.0.1:8000. Поэтому:
- Host запроса должен быть локальным именем (иначе это DNS rebinding: чужой домен, указывающий на 127.0.0.1);
- у изменяющих запросов (POST/PATCH/PUT/DELETE) заголовок Origin, если он есть, должен быть локальным
  (браузер всегда ставит Origin на межсайтовые запросы; у скриптов и curl его нет);
- тело запроса ограничено по размеру.
Список имён расширяется переменной ALLOWED_HOSTS (через запятую) — например, если демо открыто по имени сервера.
"""
import os
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

LOCAL = {"127.0.0.1", "localhost", "[::1]", "::1"}
MAX_BODY = 12 * 1024 * 1024  # вложение 8 МБ в base64 + запас


def allowed_hosts() -> set[str]:
    extra = {h.strip().lower() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()}
    return LOCAL | extra


def _hostname(value: str) -> str:
    value = (value or "").strip().lower()
    if value.startswith("["):                      # IPv6 с портом: [::1]:8000
        return value.split("]")[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def check(method: str, headers) -> str | None:
    """Причина отказа или None. headers — отображение с именами в нижнем регистре."""
    hosts = allowed_hosts()
    if _hostname(headers.get("host", "")) not in hosts:
        return "Недопустимый Host"
    origin = headers.get("origin")
    if origin and method.upper() not in ("GET", "HEAD", "OPTIONS"):
        if (urlsplit(origin).hostname or "").lower() not in {h.strip("[]") for h in hosts}:
            return "Запрос с чужого сайта отклонён"
    try:
        if int(headers.get("content-length") or 0) > MAX_BODY:
            return "Слишком большой запрос"
    except ValueError:
        return "Некорректный Content-Length"
    return None


def install(app):
    @app.middleware("http")
    async def _guard(request, call_next):
        reason = check(request.method, request.headers)
        if reason:
            return JSONResponse({"detail": reason}, status_code=413 if "большой" in reason else 403)
        return await call_next(request)
