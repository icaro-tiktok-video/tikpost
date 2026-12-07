"""Fail-closed, memory-only private Instagram workflow (unofficial instagrapi)."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
import unicodedata
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/instagram", tags=["private-instagram"])
SESSION_TTL = 30 * 60
APPROVAL_TTL = 5 * 60
RATE_WINDOW = 15 * 60
RATE_LIMIT = 8
MAX_RATE_BUCKETS = 4096
MAX_SESSIONS = 32
ID_RE = re.compile(r"^[0-9a-f]{32}\.[a-z0-9]{1,8}$")
_SESSIONS: dict[str, dict] = {}
_ATTEMPTS: dict[tuple[str, str], deque[float]] = defaultdict(deque)
_LOCK = threading.RLock()


def enabled() -> bool:
    return bool(os.environ.get("IG_AREA_PASSWORD", "").strip() and _origin())


def _origin() -> str:
    configured = os.environ.get("IG_ALLOWED_ORIGIN", "").strip().rstrip("/")
    parts = urlsplit(configured)
    if not configured or parts.scheme != "https" or not parts.netloc or parts.path or parts.query or parts.fragment:
        return ""
    return configured


def _same_origin(request: Request) -> None:
    origin = _origin()
    if not origin or request.headers.get("origin", "").rstrip("/") != origin:
        raise HTTPException(status_code=403, detail="Origem não autorizada.")
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
        raise HTTPException(status_code=415, detail="Content-Type não aceito.")


def _rate_limit(request: Request, action: str) -> None:
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    key = (ip, action)
    with _LOCK:
        if key not in _ATTEMPTS and len(_ATTEMPTS) >= MAX_RATE_BUCKETS:
            oldest = min(_ATTEMPTS, key=lambda k: _ATTEMPTS[k][-1] if _ATTEMPTS[k] else 0)
            _ATTEMPTS.pop(oldest, None)
        bucket = _ATTEMPTS[key]
        while bucket and now - bucket[0] > RATE_WINDOW:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT:
            raise HTTPException(status_code=429, detail="Muitas tentativas. Aguarde antes de tentar novamente.")
        bucket.append(now)
        for old_key in list(_ATTEMPTS):
            if not _ATTEMPTS[old_key] or now - _ATTEMPTS[old_key][-1] > RATE_WINDOW:
                _ATTEMPTS.pop(old_key, None)


def _session(request: Request, *, require_login: bool = False) -> tuple[str, dict]:
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Área bloqueada. Entre novamente.")
    token = auth[7:]
    with _LOCK:
        session = _SESSIONS.get(token)
        if not session or session["expires"] <= time.time():
            _SESSIONS.pop(token, None)
            raise HTTPException(status_code=401, detail="Sessão expirada. Entre novamente.")
        if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), session["csrf"]):
            raise HTTPException(status_code=403, detail="Verificação de segurança inválida.")
        session["expires"] = time.time() + SESSION_TTL
        if require_login and not session.get("client"):
            raise HTTPException(status_code=401, detail="Conecte sua conta do Instagram primeiro.")
        return token, session


class UnlockRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class InstagramLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=256)


class SuggestionsRequest(BaseModel):
    caption: str = Field(max_length=2200)


class DraftRequest(BaseModel):
    video_filename: str = Field(min_length=1, max_length=80)
    caption: str = Field(max_length=2200)


class PublishRequest(BaseModel):
    approval_id: str = Field(min_length=32, max_length=64)
    approved: bool


def _media_file(filename: str) -> Path:
    if not ID_RE.fullmatch(filename):
        raise HTTPException(status_code=400, detail="Vídeo temporário inválido.")
    from app import MEDIA_DIR
    path = MEDIA_DIR / filename
    if not path.is_file() or time.time() - path.stat().st_mtime > 3600:
        raise HTTPException(status_code=410, detail="O vídeo temporário expirou; gere-o novamente.")
    return path


def _caption_tags(caption: str) -> list[str]:
    """Five conservative suggestions from supplied caption words, not factual claims."""
    stop = {"para", "com", "sem", "uma", "uns", "das", "dos", "por", "que", "the", "and", "for", "this", "that", "uma", "mais", "muito", "como", "sobre", "meu", "minha", "seu", "sua", "aqui", "hoje", "porque", "from", "with", "your"}
    words = re.findall(r"[\wÀ-ÿ]{3,}", caption.lower(), flags=re.UNICODE)
    derived = []
    for word in words:
        normalized = unicodedata.normalize("NFKD", word).encode("ascii", "ignore").decode("ascii")
        tag = "#" + re.sub(r"[^a-z0-9_]", "", normalized)[:30]
        if tag != "#" and normalized not in stop and tag not in derived:
            derived.append(tag)
    fallback = ["#reels", "#instagram", "#video", "#conteudo", "#criador" ]
    result = (derived + [t for t in fallback if t not in derived])[:5]
    return result


@router.get("/config")
def config():
    # Deliberately reveals only availability, never whether individual secrets exist.
    return {"enabled": enabled(), "message": "Integração privada indisponível até a configuração segura do servidor." if not enabled() else ""}


@router.post("/unlock")
def unlock(payload: UnlockRequest, request: Request):
    _same_origin(request)
    _rate_limit(request, "unlock")
    expected = os.environ.get("IG_AREA_PASSWORD", "")
    if not enabled() or not hmac.compare_digest(payload.password.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Senha incorreta ou integração ainda não configurada.")
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = time.time()
    with _LOCK:
        for old_token, old_session in list(_SESSIONS.items()):
            if old_session["expires"] <= now:
                _SESSIONS.pop(old_token, None)
        if len(_SESSIONS) >= MAX_SESSIONS:
            raise HTTPException(status_code=503, detail="A área privada está ocupada. Aguarde e tente novamente.")
        _SESSIONS[token] = {"csrf": csrf, "expires": now + SESSION_TTL, "client": None, "username": "", "pending": None}
    return {"token": token, "csrf": csrf, "expires_in": SESSION_TTL}


@router.post("/login")
def instagram_login(payload: InstagramLoginRequest, request: Request):
    _same_origin(request)
    _rate_limit(request, "instagram-login")
    _, session = _session(request)
    submitted_username = payload.username.strip().lstrip("@")
    if not enabled() or not submitted_username or not re.fullmatch(r"[A-Za-z0-9._]{1,30}", submitted_username):
        raise HTTPException(status_code=400, detail="Informe um nome de usuário válido para a conta do Instagram.")
    client = None
    try:
        from instagrapi import Client
        client = Client()
        client.login(submitted_username, payload.password)
        account = client.account_info()
        actual = str(getattr(account, "username", "") or "").strip().lstrip("@")
        if not actual or actual.casefold() != submitted_username.casefold():
            raise ValueError("account mismatch")
    except Exception:
        # Never relay or log upstream exceptions; they can contain submitted data.
        if client is not None and hasattr(client, "password"):
            client.password = None
        raise HTTPException(status_code=502, detail="Não foi possível validar a conta. Confira os dados no próprio formulário e tente mais tarde.") from None
    # The SDK caches the password for automatic relogin; never retain it after
    # this explicit login. If Instagram later expires the session, fail closed.
    if hasattr(client, "password"):
        client.password = None
    payload.password = ""
    session["client"], session["username"] = client, actual
    return {"account": actual, "expires_in": SESSION_TTL}


@router.get("/session")
def current_session(request: Request):
    _, session = _session(request)
    return {"authenticated": bool(session.get("client")), "account": session.get("username", "")}


@router.post("/suggestions")
def suggestions(payload: SuggestionsRequest, request: Request):
    _same_origin(request)
    _rate_limit(request, "suggestions")
    _session(request, require_login=True)
    return {"suggestions": _caption_tags(payload.caption)}


@router.post("/approval")
def make_approval(payload: DraftRequest, request: Request):
    _same_origin(request)
    _rate_limit(request, "approval")
    token, session = _session(request, require_login=True)
    media = _media_file(payload.video_filename)
    if not payload.caption.strip():
        raise HTTPException(status_code=400, detail="A legenda não pode ficar vazia.")
    fingerprint = hashlib.sha256(media.read_bytes()).hexdigest()
    approval_id = secrets.token_urlsafe(32)
    session["pending"] = {"id": approval_id, "file": payload.video_filename, "hash": fingerprint,
                          "caption": payload.caption, "account": session["username"],
                          "expires": time.time() + APPROVAL_TTL, "used": False}
    return {"approval_id": approval_id, "account": session["username"], "caption": payload.caption,
            "video_filename": payload.video_filename, "expires_in": APPROVAL_TTL,
            "note": "Confira a prévia exata; publicar só acontece após sua confirmação explícita."}


@router.post("/publish")
def publish(payload: PublishRequest, request: Request):
    _same_origin(request)
    _rate_limit(request, "publish")
    _, session = _session(request, require_login=True)
    if not payload.approved:
        with _LOCK:
            session["pending"] = None
        raise HTTPException(status_code=409, detail="Publicação cancelada.")
    # Atomic compare-and-consume prevents concurrent duplicate publishes using one approval.
    with _LOCK:
        pending_ref = session.get("pending")
        if not pending_ref or pending_ref["used"] or pending_ref["expires"] <= time.time() or not hmac.compare_digest(payload.approval_id, pending_ref["id"]):
            raise HTTPException(status_code=409, detail="A aprovação expirou ou já foi utilizada. Prepare uma nova prévia.")
        pending_ref["used"] = True
        session["pending"] = None
        pending = dict(pending_ref)
    media = _media_file(pending["file"])
    if not hmac.compare_digest(hashlib.sha256(media.read_bytes()).hexdigest(), pending["hash"]):
        session["pending"] = None
        raise HTTPException(status_code=409, detail="O vídeo mudou; gere uma nova prévia antes de publicar.")
    try:
        current = session["client"].account_info()
        current_username = str(getattr(current, "username", "") or "").strip().lstrip("@")
    except Exception:
        raise HTTPException(status_code=503, detail="Não foi possível confirmar a conta conectada. Nada foi enviado; conecte novamente.") from None
    if (not current_username or current_username.casefold() != pending["account"].casefold()
            or session["username"].casefold() != pending["account"].casefold()):
        raise HTTPException(status_code=409, detail="A conta conectada mudou; prepare uma nova aprovação.")
    # Approval was consumed atomically above; never retry an ambiguous external side effect.
    try:
        result = session["client"].clip_upload(str(media), pending["caption"])
        media_pk = str(getattr(result, "pk", "") or "")
        if not media_pk:
            raise ValueError("missing Instagram media id")
    except Exception:
        raise HTTPException(status_code=502, detail="O envio falhou ou ficou sem confirmação. Não tente publicar de novo até conferir seu perfil do Instagram.") from None
    return {"published": True, "account": pending["account"], "media_id": media_pk}


@router.post("/logout")
def logout(request: Request):
    _same_origin(request)
    token, _ = _session(request)
    with _LOCK:
        _SESSIONS.pop(token, None)
    return {"ok": True}
