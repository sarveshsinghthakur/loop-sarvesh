"""Image generation router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class ConfigBody(BaseModel):
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    default_ratio: str | None = None
    default_size: str | None = None
    output_dir: str | None = None


class KeyBody(BaseModel):
    api_key: str
    provider: str | None = None


class GenerateBody(BaseModel):
    prompt: str
    ratio: str | None = None
    size: str | None = None
    provider: str | None = None
    model: str | None = None
    reference_image: str | None = None  # base64
    variations: int = 1


class ExportBody(BaseModel):
    folder: str
    approved: bool = False


@router.get("/config")
def get_config():
    return svc().images.get_config()


@router.put("/config")
def update_config(body: ConfigBody):
    return svc().images.update_config(body.model_dump(exclude_none=True))


@router.post("/key")
def set_key(body: KeyBody):
    try:
        return svc().images.set_api_key(body.api_key, body.provider)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/generate")
async def generate(body: GenerateBody):
    import base64

    reference = None
    if body.reference_image:
        try:
            reference = base64.b64decode(body.reference_image.split(",")[-1])
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "reference_image must be base64")
    try:
        return await svc().images.generate(
            body.prompt, ratio=body.ratio, size=body.size, provider=body.provider,
            model=body.model, reference_image=reference, variations=body.variations,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.post("/generate-upload")
async def generate_upload(
    prompt: str = Form(...),
    ratio: str = Form("1:1"),
    provider: str = Form(""),
    model: str = Form(""),
    file: UploadFile | None = File(None),
):
    data = await file.read() if file else None
    try:
        return await svc().images.generate(
            prompt, ratio=ratio or None, provider=provider or None, model=model or None,
            reference_image=data, reference_name=file.filename if file else "reference.png",
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.get("/history")
def history(limit: int = 50):
    return svc().images.history(limit)


@router.get("/file/{name}")
def image_file(name: str):
    try:
        path = svc().images.image_path(name)
    except FileNotFoundError:
        raise HTTPException(404, "Image not found")
    return FileResponse(path)


@router.post("/{image_id}/export")
def export(image_id: str, body: ExportBody):
    try:
        return svc().images.export(image_id, body.folder, approved=body.approved)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.delete("/{image_id}")
def delete(image_id: str):
    return {"ok": svc().images.delete(image_id)}
