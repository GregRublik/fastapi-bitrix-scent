"""HTTP-действие для бизнес-процессов Битрикс24.

Обработчик кастомного действия, зарегистрированного методом
``bizproc.activity.add``. Когда бизнес-процесс доходит до действия,
Битрикс24 отправляет POST-запрос на ``HANDLER`` (JSON или
``application/x-www-form-urlencoded``). Обработчик выполняет указанный
HTTP-запрос и возвращает результат в бизнес-процесс методом
``bizproc.event.send``.

Ожидаемые параметры действия (``properties``, регистрируются в
``PROPERTIES`` при вызове ``bizproc.activity.add``):

``method``
    HTTP-метод: GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS.
    По умолчанию POST.
``url``
    Абсолютный http(s)-адрес запроса. Обязательный.
``headers``
    Заголовки: JSON-объект ``{"X-Key": "value"}`` или строки
    ``"X-Key: value"`` (по одной в строке).
``query``
    Query-параметры: JSON-объект или строка ``"a=1&b=2"``.
``body``
    Тело запроса. Если это JSON, оно уходит как есть.
``bodyType``
    auto | json | form | text | none. По умолчанию auto — JSON
    определяется по первому символу ``{`` или ``[``.
``timeout``
    Таймаут в секундах (1..600). По умолчанию 30.
``verifySsl``
    Проверять SSL-сертификат. По умолчанию Y.
``followRedirects``
    Следовать редиректам. По умолчанию Y.

Возвращаемые в бизнес-процесс значения (``RETURN_VALUES``; ключи должны
совпадать с ``RETURN_PROPERTIES`` при регистрации действия):

``statusCode``
    Код ответа (int). 0 — если запрос не удался.
``isSuccess``
    Y для 2xx, иначе N.
``responseBody``
    Тело ответа (text).
``responseHeaders``
    Заголовки ответа в виде JSON-строки (text).
``error``
    Текст ошибки, если запрос не удался (text).

Пример значений для регистрации действия::

    PROPERTIES = {
        "method": {
            "Name": {"ru": "Метод запроса", "en": "Request method"},
            "Type": "select", "Required": "Y", "Multiple": "N",
            "Default": "POST",
            "Options": {
                "GET": "GET", "POST": "POST", "PUT": "PUT",
                "PATCH": "PATCH", "DELETE": "DELETE",
                "HEAD": "HEAD", "OPTIONS": "OPTIONS",
            },
        },
        "url": {
            "Name": {"ru": "URL", "en": "URL"},
            "Type": "string", "Required": "Y", "Multiple": "N",
        },
        "headers": {
            "Name": {"ru": "Заголовки", "en": "Headers"},
            "Description": {"ru": 'JSON или строки "Ключ: значение"'},
            "Type": "text", "Required": "N", "Multiple": "N",
        },
        "query": {
            "Name": {"ru": "Query-параметры", "en": "Query params"},
            "Type": "text", "Required": "N", "Multiple": "N",
        },
        "body": {
            "Name": {"ru": "Тело запроса", "en": "Request body"},
            "Type": "text", "Required": "N", "Multiple": "N",
        },
        "bodyType": {
            "Name": {"ru": "Тип тела", "en": "Body type"},
            "Type": "select", "Required": "N", "Multiple": "N",
            "Default": "auto",
            "Options": {
                "auto": "auto", "json": "JSON",
                "form": "x-www-form-urlencoded", "text": "text",
                "none": "none",
            },
        },
        "timeout": {
            "Name": {"ru": "Таймаут, сек", "en": "Timeout, sec"},
            "Type": "int", "Required": "N", "Multiple": "N", "Default": 30,
        },
        "verifySsl": {
            "Name": {"ru": "Проверять SSL", "en": "Verify SSL"},
            "Type": "bool", "Required": "N", "Multiple": "N", "Default": "Y",
        },
        "followRedirects": {
            "Name": {"ru": "Следовать редиректам", "en": "Follow redirects"},
            "Type": "bool", "Required": "N", "Multiple": "N", "Default": "Y",
        },
    }

    RETURN_PROPERTIES = {
        "statusCode": {
            "Name": {"ru": "Код ответа", "en": "Status code"},
            "Type": "int", "Multiple": "N", "Default": None,
        },
        "isSuccess": {
            "Name": {"ru": "Успешно", "en": "Is success"},
            "Type": "bool", "Multiple": "N", "Default": "N",
        },
        "responseBody": {
            "Name": {"ru": "Тело ответа", "en": "Response body"},
            "Type": "text", "Multiple": "N", "Default": None,
        },
        "responseHeaders": {
            "Name": {"ru": "Заголовки ответа", "en": "Response headers"},
            "Type": "text", "Multiple": "N", "Default": None,
        },
        "error": {
            "Name": {"ru": "Ошибка", "en": "Error"},
            "Type": "text", "Multiple": "N", "Default": None,
        },
    }

Действие нужно регистрировать с ``USE_SUBSCRIPTION: "Y"``, иначе
бизнес-процесс не дождётся результата и не получит ``RETURN_VALUES``.
"""

import json
import re
from typing import Annotated, Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit

from aiohttp import ClientSession, ClientTimeout
from fastapi import APIRouter, Depends, Request
from loguru import logger

from src.depends import get_bitrix_service, get_http_session
from src.services.bitrix import BitrixService


router = APIRouter(tags=["REST"])

_ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_DROPPED_REQUEST_HEADERS = {"host", "content-length", "transfer-encoding", "connection"}
_BRACKET_RE = re.compile(r"[\[\]]")
_MAX_TIMEOUT = 600.0


@router.post("/rest/", tags=["REST"], summary="HTTP-запрос из бизнес-процесса Битрикс24")
async def http_request_activity(
    request: Request,
    http_session: Annotated[ClientSession, Depends(get_http_session)],
    bitrix_service: Annotated[BitrixService, Depends(get_bitrix_service)],
):
    """
    Обработчик действия: выполняет HTTP-запрос из параметров действия
    и возвращает ответ в бизнес-процесс.
    """
    payload = await _read_payload(request)

    properties = payload.get("properties") or {}
    if not isinstance(properties, dict):
        properties = {}
    properties = {str(key).strip().lower(): value for key, value in properties.items()}

    try:
        return_values = await _execute_http(http_session, properties)
    except Exception as exc:  # noqa: BLE001 — любая ошибка не должна подвешивать действие
        logger.exception("HTTP-действие: не удалось выполнить запрос")
        return_values = _error_result(f"{type(exc).__name__}: {exc}")

    log_message = _log_message(properties, return_values)
    logger.info(f"HTTP-действие: {log_message}")

    await _complete_activity(bitrix_service, payload, return_values, log_message)

    return {"result": True, **return_values}


async def _execute_http(http_session: ClientSession, properties: dict[str, Any]) -> dict[str, Any]:
    """Выполняет HTTP-запрос по параметрам действия и собирает RETURN_VALUES."""
    method = str(_prop(properties, "method", default="POST")).strip().upper() or "POST"
    if method not in _ALLOWED_METHODS:
        return _error_result(f"Неподдерживаемый HTTP-метод: {method}")

    url = str(_prop(properties, "url", default="")).strip()
    parsed_url = urlsplit(url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        return _error_result("Параметр url должен содержать абсолютный http(s)-адрес")

    headers = {
        name: value
        for name, value in _parse_headers(_prop(properties, "headers")).items()
        if name.lower() not in _DROPPED_REQUEST_HEADERS
    }
    query = _parse_query(_prop(properties, "query"))
    body = _prepare_body(
        _prop(properties, "body"),
        headers,
        str(_prop(properties, "bodytype", default="auto")).strip().lower(),
    )
    timeout = _as_timeout(_prop(properties, "timeout"))
    verify_ssl = _as_bool(_prop(properties, "verifyssl"), default=True)
    follow_redirects = _as_bool(_prop(properties, "followredirects"), default=True)

    request_kwargs: dict[str, Any] = {
        "method": method,
        "url": url,
        "headers": headers or None,
        "params": query or None,
        "timeout": timeout,
        "allow_redirects": follow_redirects,
    }
    if body is not None:
        request_kwargs["data"] = body
    if not verify_ssl:
        request_kwargs["ssl"] = False

    async with http_session.request(**request_kwargs) as response:
        raw_body = await response.read()
        try:
            response_body = raw_body.decode(response.charset or "utf-8", errors="replace")
        except LookupError:
            response_body = raw_body.decode("utf-8", errors="replace")

        return {
            "statusCode": response.status,
            "isSuccess": "Y" if 200 <= response.status < 300 else "N",
            "responseBody": response_body,
            "responseHeaders": json.dumps(dict(response.headers), ensure_ascii=False),
            "error": "",
        }


async def _complete_activity(
    bitrix_service: BitrixService,
    payload: dict[str, Any],
    return_values: dict[str, Any],
    log_message: str,
) -> None:
    """Возвращает результат в бизнес-процесс через bizproc.event.send."""
    event_token = payload.get("event_token")
    if not event_token:
        # Действие зарегистрировано с USE_SUBSCRIPTION='N' или это ручной тест:
        # бизнес-процесс не ждёт ответа, возвращать нечего.
        return

    auth = payload.get("auth")
    access_token = auth.get("access_token") if isinstance(auth, dict) else None

    try:
        await bitrix_service.send_request(
            "bizproc.event.send",
            auth_token=access_token or None,
            json={
                "EVENT_TOKEN": event_token,
                "RETURN_VALUES": return_values,
                "LOG_MESSAGE": log_message,
            },
        )
    except Exception:  # noqa: BLE001 — ошибку возврата только логируем
        logger.exception("HTTP-действие: не удалось вернуть результат в бизнес-процесс")


async def _read_payload(request: Request) -> dict[str, Any]:
    """Читает payload от Битрикс24: JSON или form-urlencoded с плоскими ключами."""
    raw = await request.body()
    if not raw:
        return {}

    if raw.lstrip()[:1] in (b"{", b"["):
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict):
            return data

    content_type = request.headers.get("content-type", "").lower()
    if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        return _unflatten(form.multi_items())

    try:
        return _unflatten(parse_qsl(raw.decode("utf-8"), keep_blank_values=True))
    except UnicodeDecodeError:
        return {}


def _unflatten(items: Iterable[tuple[str, Any]]) -> dict[str, Any]:
    """Превращает плоские ключи ``properties[method]`` в вложенный словарь."""
    root: dict[str, Any] = {}
    for key, value in items:
        parts = [part for part in _BRACKET_RE.split(str(key)) if part]
        if not parts:
            continue

        container: Any = root
        for index, part in enumerate(parts):
            if index == len(parts) - 1:
                _put(container, part, value)
                break

            next_part = parts[index + 1]
            if isinstance(container, list):
                position = int(part) if part.isdigit() else len(container)
                while len(container) <= position:
                    container.append(None)
                if not isinstance(container[position], (dict, list)):
                    container[position] = [] if next_part.isdigit() else {}
                container = container[position]
            else:
                if not isinstance(container.get(part), (dict, list)):
                    container[part] = [] if next_part.isdigit() else {}
                container = container[part]

    return root


def _put(container: Any, key: str, value: Any) -> None:
    if isinstance(container, list):
        position = int(key) if key.isdigit() else len(container)
        while len(container) <= position:
            container.append(None)
        container[position] = value
        return

    if key in container:
        existing = container[key]
        if isinstance(existing, list):
            existing.append(value)
        else:
            container[key] = [existing, value]
    else:
        container[key] = value


def _prop(properties: dict[str, Any], name: str, default: Any = None) -> Any:
    value = properties.get(name)
    if value is None or value == "":
        return default
    return value


def _parse_headers(value: Any) -> dict[str, str]:
    """Понимает JSON-объект, список строк и строки вида ``Ключ: значение``."""
    if not value:
        return {}

    if isinstance(value, dict):
        if value and all(str(key).isdigit() for key in value):
            value = [value[key] for key in sorted(value, key=lambda item: int(item))]
        else:
            return {
                str(name).strip(): str(header_value).strip()
                for name, header_value in value.items()
                if str(name).strip()
            }

    if isinstance(value, (list, tuple, set)):
        lines = [str(item) for item in value]
    else:
        text = str(value).strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                return {
                    str(name).strip(): str(header_value).strip()
                    for name, header_value in parsed.items()
                    if str(name).strip()
                }
        lines = text.splitlines()

    headers: dict[str, str] = {}
    for line in lines:
        line = line.strip()
        if not line or ":" not in line:
            continue
        name, _, header_value = line.partition(":")
        name = name.strip()
        if name:
            headers[name] = header_value.strip()
    return headers


def _parse_query(value: Any) -> dict[str, str]:
    """Понимает JSON-объект и строку ``a=1&b=2``."""
    if not value:
        return {}

    if isinstance(value, dict):
        return {str(key): str(item) for key, item in value.items() if item is not None}

    if isinstance(value, (list, tuple, set)):
        value = "&".join(str(item) for item in value)

    text = str(value).strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            return {str(key): str(item) for key, item in parsed.items() if item is not None}

    return dict(parse_qsl(text, keep_blank_values=True))


def _prepare_body(body: Any, headers: dict[str, str], body_type: str) -> str | None:
    """Готовит тело запроса и при необходимости проставляет Content-Type."""
    if body is None or body_type in ("none", "no", "empty"):
        return None

    if body_type in ("form", "urlencoded"):
        if isinstance(body, dict):
            text = urlencode(body, doseq=True)
        elif isinstance(body, (list, tuple)):
            text = urlencode([(str(key), str(item)) for key, item in body])
        else:
            text = str(body)
        _set_content_type(headers, "application/x-www-form-urlencoded")
        return text or None

    if isinstance(body, (dict, list)):
        text = json.dumps(body, ensure_ascii=False)
        _set_content_type(headers, "application/json; charset=utf-8")
        return text

    text = str(body)
    if not text:
        return None

    if body_type == "json" or (body_type == "auto" and text.lstrip()[:1] in ("{", "[")):
        _set_content_type(headers, "application/json; charset=utf-8")
    elif body_type in ("text", "raw"):
        _set_content_type(headers, "text/plain; charset=utf-8")
    return text


def _set_content_type(headers: dict[str, str], value: str) -> None:
    if not any(name.lower() == "content-type" for name in headers):
        headers["Content-Type"] = value


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "y", "yes", "true", "on"}


def _as_timeout(value: Any, default: float = 30.0) -> ClientTimeout:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = default
    seconds = max(1.0, min(seconds, _MAX_TIMEOUT))
    return ClientTimeout(total=seconds)


def _error_result(message: str) -> dict[str, Any]:
    return {
        "statusCode": 0,
        "isSuccess": "N",
        "responseBody": "",
        "responseHeaders": "",
        "error": message,
    }


def _log_message(properties: dict[str, Any], return_values: dict[str, Any]) -> str:
    method = str(_prop(properties, "method", default="POST")).strip().upper() or "POST"
    target = _safe_url(str(_prop(properties, "url", default="")))
    if return_values.get("error"):
        return f"{method} {target} — ошибка: {return_values['error']}"
    return f"{method} {target} — статус {return_values.get('statusCode')}"


def _safe_url(url: str) -> str:
    """URL без query-строки — чтобы не писать в логи токены и прочие секреты."""
    parsed = urlsplit(url)
    if parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return url
