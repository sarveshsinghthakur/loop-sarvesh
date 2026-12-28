"""Voice router: ElevenLabs configuration, voices, TTS, STT and voice turns."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class ConfigBody(BaseModel):
    provider: str | None = None
    enabled: bool | None = None
    voice_id: str | None = None
    voice_name: str | None = None
    model_id: str | None = None
    stt_model: str | None = None
    output_format: str | None = None
    stability: float | None = None
    similarity_boost: float | None = None
    style: float | None = None
    speaker_boost: bool | None = None
    agent_id: str | None = None
    phone_number_id: str | None = None
    base_url: str | None = None


class KeyBody(BaseModel):
    api_key: str
    provider: str | None = None


class TTSBody(BaseModel):
    text: str
    voice_id: str | None = None
    save: bool = True


class CallBody(BaseModel):
    to_number: str
    authorized: bool = False
    first_message: str = ""


@router.get("/config")
def get_config():
    return svc().voice.get_config()


@router.put("/config")
def update_config(body: ConfigBody):
    return svc().voice.update_config(body.model_dump(exclude_none=True))


@router.post("/key")
def set_key(body: KeyBody):
    try:
        return svc().voice.set_api_key(body.api_key, body.provider)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/key")
def clear_key():
    return svc().voice.clear_api_key()


@router.get("/voices")
async def voices():
    try:
        return await svc().voice.voices()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.post("/test")
async def test():
    return await svc().voice.test()


@router.post("/tts")
async def tts(body: TTSBody):
    try:
        result = await svc().voice.synthesize(body.text, voice_id=body.voice_id, save=body.save)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))
    return Response(content=result["audio"], media_type=result["mime"], headers={"X-LOOP-Audio": result.get("file") or ""})


@router.post("/stt")
async def stt(file: UploadFile = File(...)):
    try:
        data = await file.read()
        return await svc().voice.transcribe(data, file.filename or "speech.webm")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.post("/turn")
async def turn(file: UploadFile = File(...), conversation_id: str = Form(""), agent: str = Form("voice")):
    try:
        data = await file.read()
        return await svc().voice.turn(
            data, conversation_id=conversation_id or None,
            filename=file.filename or "speech.webm", agent=agent or "voice",
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.get("/audio/{name}")
def audio(name: str):
    try:
        path = svc().voice.audio_path(name)
    except FileNotFoundError:
        raise HTTPException(404, "Audio not found")
    return FileResponse(path, media_type=svc().voice.audio_mime(name))


@router.post("/call")
async def call(body: CallBody):
    try:
        return await svc().voice.outbound_call(body.to_number, authorized=body.authorized, first_message=body.first_message)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))
