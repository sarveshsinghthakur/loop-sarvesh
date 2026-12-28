"""Image generation with configurable providers.

Providers are independent of the chat model. API keys live in the encrypted
vault under ``image:<provider>``. Every generated image is saved locally and
recorded in history; nothing is faked when a provider call fails.
"""
from __future__ import annotations

import base64
import shutil
import time
import uuid
from pathlib import Path

import httpx
from sqlalchemy import select

from backend.core.errors import NotConfigured
from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import ImageGeneration, Setting
from backend.providers.adapters import redact_secret

_ORIG_IMAGE_ASYNC_CLIENT = httpx.AsyncClient

log = get_logger("images")

PROVIDERS = {
    "gemini": {
        "label": "Google Gemini / Imagen",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "models": ["gemini-2.5-flash-image", "gemini-2.5-flash-image-preview", "imagen-4.0-generate-001"],
        "default_model": "gemini-2.5-flash-image",
        "supports_img2img": True,
    },
    "openai": {
        "label": "OpenAI (gpt-image-1 / dall-e-3)",
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-image-1", "dall-e-3", "dall-e-2"],
        "default_model": "gpt-image-1",
        "supports_img2img": True,
    },
    "stability": {
        "label": "Stability AI",
        "base_url": "https://api.stability.ai",
        "models": ["sd3.5-large", "sd3.5-medium", "core"],
        "default_model": "core",
        "supports_img2img": True,
    },
    "generic": {
        "label": "Custom OpenAI-compatible image API",
        "base_url": "",
        "models": ["custom"],
        "default_model": "custom",
        "supports_img2img": False,
    },
}

SIZE_BY_RATIO = {
    "1:1": "1024x1024",
    "16:9": "1792x1024",
    "9:16": "1024x1792",
    "4:3": "1024x768",
    "3:4": "768x1024",
    "3:2": "1536x1024",
    "2:3": "1024x1536",
}


class ImageService:
    def __init__(self, db: Database, services=None):
        self.db = db
        self._services = services
        self._http_client: httpx.AsyncClient | None = None

    def _client_ctx(self, timeout: float = 180.0):
        if httpx.AsyncClient is not _ORIG_IMAGE_ASYNC_CLIENT:
            return httpx.AsyncClient(timeout=timeout), True
        if self._http_client is None or self._http_client.is_closed:
            limits = httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=30.0)
            self._http_client = httpx.AsyncClient(timeout=timeout, limits=limits)
        return self._http_client, False

    async def aclose(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()
        self._http_client = None

    @property
    def services(self):
        if self._services is None:
            from backend.services.container import get_services

            self._services = get_services()
        return self._services

    @property
    def images_dir(self) -> Path:
        d = Path(self.services.settings.data_dir) / "images"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ----------------------------------------------------------------- config
    def get_config(self) -> dict:
        with self.db.session() as s:
            row = s.get(Setting, "image_config")
            stored = row.value if row and isinstance(row.value, dict) else {}
        cfg = {
            "provider": "gemini",
            "model": "gemini-2.5-flash-image",
            "base_url": "",
            "default_ratio": "1:1",
            "default_size": "1024x1024",
            "output_dir": "",
            **stored,
        }
        cfg["has_key"] = bool(self._key(cfg["provider"]))
        cfg["providers"] = PROVIDERS
        return cfg

    def update_config(self, values: dict) -> dict:
        allowed = {"provider", "model", "base_url", "default_ratio", "default_size", "output_dir"}
        with self.db.session() as s:
            row = s.get(Setting, "image_config")
            current = dict(row.value or {}) if row and isinstance(row.value, dict) else {}
            for key, value in (values or {}).items():
                if key in allowed and value is not None:
                    current[key] = value
            if row:
                row.value = current
            else:
                s.add(Setting(key="image_config", value=current))
        return self.get_config()

    def _key(self, provider: str | None = None) -> str:
        provider = provider or self.get_config()["provider"]
        return self.services.vault.get(f"image:{provider}") or ""

    def set_api_key(self, api_key: str, provider: str | None = None) -> dict:
        provider = provider or self.get_config()["provider"]
        key = (api_key or "").strip()
        if not key:
            raise ValueError("API key is empty")
        self.services.vault.set(f"image:{provider}", key)
        return {"ok": True, "provider": provider, "has_key": True}

    # -------------------------------------------------------------- generate
    async def generate(
        self,
        prompt: str,
        *,
        ratio: str | None = None,
        size: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        reference_image: bytes | None = None,
        reference_name: str = "reference.png",
        variations: int = 1,
    ) -> dict:
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("Prompt is empty")
        cfg = self.get_config()
        provider = provider or cfg["provider"]
        model = model or cfg.get("model") or PROVIDERS.get(provider, {}).get("default_model", "")
        ratio = ratio or cfg.get("default_ratio") or "1:1"
        size = size or SIZE_BY_RATIO.get(ratio) or cfg.get("default_size") or "1024x1024"
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown image provider: {provider}")
        key = self._key(provider)
        if not key:
            raise NotConfigured(f"Image provider '{provider}' has no API key. Add one in Image settings.")

        variations = max(1, min(4, int(variations or 1)))
        items: list[dict] = []
        try:
            if provider == "gemini":
                images = await self._gemini(prompt, key, cfg, model, ratio, reference_image, variations)
            elif provider == "stability":
                images = await self._stability(prompt, key, cfg, model, ratio, reference_image)
            else:
                images = await self._openai_like(prompt, key, cfg, provider, model, size, reference_image, reference_name, variations)
        except Exception as exc:  # noqa: BLE001 - record the real failure
            safe_err = redact_secret(str(exc), key)
            self._record(prompt, provider, model, size, ratio, "", "image/png", "error", safe_err, {})
            raise RuntimeError(safe_err) from exc

        for data, mime in images:
            path = self._save(data, mime)
            items.append(self._record(prompt, provider, model, size, ratio, path, mime, "done", "", {"reference": bool(reference_image)}))
        return {"ok": True, "images": items}

    async def _gemini(self, prompt, key, cfg, model, ratio, reference, variations):
        """Gemini image models use generateContent; Imagen models use predict."""
        use_cfg_base = cfg.get("provider") == "gemini" and cfg.get("base_url")
        base = (cfg["base_url"] if use_cfg_base else "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        model = model or "gemini-2.5-flash-image"
        out: list[tuple[bytes, str]] = []
        client, should_close = self._client_ctx(240)
        try:
            if model.startswith("imagen"):
                body = {
                    "instances": [{"prompt": prompt}],
                    "parameters": {"sampleCount": variations, "aspectRatio": ratio},
                }
                res = await client.post(f"{base}/models/{model}:predict", headers=headers, json=body, timeout=240)
                if res.status_code >= 400:
                    raise RuntimeError(redact_secret(f"Gemini Imagen request failed ({res.status_code}): {res.text[:300]}", key))
                payload = res.json()
                for item in payload.get("predictions", []):
                    data = item.get("bytesBase64Encoded") or item.get("bytes_base64_encoded")
                    if data:
                        out.append((base64.b64decode(data), item.get("mimeType") or "image/png"))
            else:
                parts: list[dict] = [{"text": prompt}]
                if reference:
                    parts.append({"inline_data": {
                        "mime_type": "image/png",
                        "data": base64.b64encode(reference).decode("ascii"),
                    }})
                body = {
                    "contents": [{"role": "user", "parts": parts}],
                    "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
                }
                res = await client.post(f"{base}/models/{model}:generateContent", headers=headers, json=body, timeout=240)
                if res.status_code >= 400:
                    raise RuntimeError(redact_secret(f"Gemini image request failed ({res.status_code}): {res.text[:300]}", key))
                payload = res.json()
                for candidate in payload.get("candidates", []) or []:
                    for part in (candidate.get("content") or {}).get("parts", []) or []:
                        inline = part.get("inlineData") or part.get("inline_data")
                        if inline and inline.get("data"):
                            mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                            out.append((base64.b64decode(inline["data"]), mime))
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Gemini image API unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()
        if not out:
            # Gemini may refuse or return text only; surface that instead of a blank card.
            text = ""
            for candidate in (payload.get("candidates", []) or []) if isinstance(payload, dict) else []:
                for part in (candidate.get("content") or {}).get("parts", []) or []:
                    text += part.get("text") or ""
            raise RuntimeError(f"Gemini returned no image. {text[:300]}".strip())
        return out

    async def _openai_like(self, prompt, key, cfg, provider, model, size, reference, ref_name, variations):
        base = (cfg.get("base_url") if provider != "openai" else "") or PROVIDERS[provider]["base_url"]
        base = base.rstrip("/")
        headers = {"Authorization": f"Bearer {key}"}
        out: list[tuple[bytes, str]] = []
        client, should_close = self._client_ctx(180)
        try:
            if reference:
                files = {"image": (ref_name, reference, "application/octet-stream")}
                data = {"prompt": prompt, "model": model, "n": str(variations), "size": size}
                res = await client.post(f"{base}/images/edits", headers=headers, data=data, files=files, timeout=180)
            else:
                body = {"prompt": prompt, "model": model, "n": variations, "size": size, "response_format": "b64_json"}
                res = await client.post(f"{base}/images/generations", headers=headers, json=body, timeout=180)
            if res.status_code >= 400:
                raise RuntimeError(redact_secret(f"{provider} image request failed ({res.status_code}): {res.text[:300]}", key))
            payload = res.json()
            for item in payload.get("data", []):
                if item.get("b64_json"):
                    out.append((base64.b64decode(item["b64_json"]), "image/png"))
                elif item.get("url"):
                    dl = await client.get(item["url"], timeout=120)
                    dl.raise_for_status()
                    out.append((dl.content, dl.headers.get("content-type", "image/png")))
        except httpx.HTTPError as exc:
            raise RuntimeError(f"{provider} image API unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()
        if not out:
            raise RuntimeError("The image provider returned no image data")
        return out

    async def _stability(self, prompt, key, cfg, model, ratio, reference):
        use_cfg_base = cfg.get("provider") == "stability" and cfg.get("base_url")
        base = (cfg["base_url"] if use_cfg_base else "https://api.stability.ai").rstrip("/")
        endpoint = "stable-image/generate/sd3" if model.startswith("sd3") else "stable-image/generate/core"
        headers = {"Authorization": f"Bearer {key}", "Accept": "image/*"}
        data = {"prompt": prompt, "aspect_ratio": ratio, "output_format": "png"}
        if model.startswith("sd3"):
            data["model"] = model
        files = {}
        if reference:
            files["image"] = ("reference.png", reference, "application/octet-stream")
            data["mode"] = "image-to-image"
            data["strength"] = "0.65"
        client, should_close = self._client_ctx(180)
        try:
            res = await client.post(f"{base}/v2beta/{endpoint}", headers=headers, data=data, files=files or None, timeout=180)
            if res.status_code >= 400:
                raise RuntimeError(redact_secret(f"Stability image request failed ({res.status_code}): {res.text[:300]}", key))
            return [(res.content, "image/png")]
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Stability image API unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()

    # --------------------------------------------------------------- storage
    def _save(self, data: bytes, mime: str) -> str:
        ext = "jpg" if "jpeg" in mime else "webp" if "webp" in mime else "png"
        name = f"img-{int(time.time())}-{uuid.uuid4().hex[:8]}.{ext}"
        (self.images_dir / name).write_bytes(data)
        return name

    def image_path(self, name: str) -> Path:
        root = self.images_dir.resolve()
        target = (root / name).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise FileNotFoundError("Image not found")
        return target

    def _record(self, prompt, provider, model, size, ratio, path, mime, status, error, params) -> dict:
        with self.db.session() as s:
            row = ImageGeneration(
                prompt=prompt, provider=provider, model=model, size=size, aspect_ratio=ratio,
                status=status, error=error, image_path=path, mime=mime, params=params,
            )
            s.add(row)
            s.flush()
            return self._serialize(row)

    @staticmethod
    def _serialize(row: ImageGeneration) -> dict:
        return {
            "id": row.id,
            "prompt": row.prompt,
            "provider": row.provider,
            "model": row.model,
            "size": row.size,
            "aspect_ratio": row.aspect_ratio,
            "status": row.status,
            "error": row.error,
            "image_path": row.image_path,
            "mime": row.mime,
            "params": row.params or {},
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }

    def history(self, limit: int = 50) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(ImageGeneration).order_by(ImageGeneration.created_at.desc()).limit(limit)).scalars().all()
            return [self._serialize(r) for r in rows]

    def delete(self, image_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(ImageGeneration, image_id)
            if not row:
                return False
            if row.image_path:
                try:
                    self.image_path(row.image_path).unlink()
                except FileNotFoundError:
                    pass
            s.delete(row)
        return True

    def export(self, image_id: str, folder: str, *, approved: bool = False) -> dict:
        """Copy an image to a user-selected, authorized folder."""
        if not approved:
            raise PermissionError("Exporting a file to a folder needs approval.")
        from backend.core.paths import resolve_safe_path

        with self.db.session() as s:
            row = s.get(ImageGeneration, image_id)
            if not row or not row.image_path:
                raise ValueError("Image not found")
            name = row.image_path
        target_dir = resolve_safe_path(folder, self.services.settings)
        if not target_dir.is_dir():
            raise NotADirectoryError(f"Not a folder: {folder}")
        dest = Path(target_dir) / name
        shutil.copyfile(self.image_path(name), dest)
        return {"ok": True, "path": str(dest)}
