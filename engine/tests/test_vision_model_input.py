"""Model-layer image input across OpenAI-compatible, Anthropic and OCI adapters, with stub servers and
synthetic Pillow images."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import unittest
from typing import Any

import httpx2 as httpx
from PIL import Image, ImageDraw

from desk_engine.errors import Forbidden, UpstreamError
from desk_engine.llm import anthropic as anthropic_mod
from desk_engine.llm import oci as oci_mod
from desk_engine.llm import openai_compat as openai_mod
from desk_engine.llm.anthropic import AnthropicModel
from desk_engine.llm.base import ChatMessage, ImageInput, complete
from desk_engine.llm.oci import OCIModel
from desk_engine.llm.openai_compat import OpenAICompatible
from desk_engine.llm.registry import build_model

from .helpers import Harness, Router
from .test_oci_provider import BASE as OCI_BASE
from .test_oci_provider import CHAT as OCI_CHAT
from .test_oci_provider import COMPARTMENT, FINGERPRINT, PEM, TENANCY, USER
from .test_oci_provider import answer as oci_answer
from .test_oci_provider import verify as oci_verify


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def synthetic_png(label: str = "INV-9901 TOTAL 420.00 SAR") -> ImageInput:
    """Draw an invented document image in memory (never a real receipt)."""
    img = Image.new("RGB", (240, 80), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([4, 4, 235, 75], outline=(0, 0, 0), width=2)
    draw.text((14, 30), label, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return ImageInput("image/png", base64.b64encode(buf.getvalue()).decode("ascii"))


def sse_openai(text: str) -> httpx.Response:
    chunks = [
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 12, "completion_tokens": 4}},
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def sse_anthropic(text: str) -> httpx.Response:
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 15}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 5}},
        {"type": "message_stop"},
    ]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


class VisionModelInput(unittest.TestCase):
    def setUp(self) -> None:
        openai_mod._REFUSES_VISION.clear()
        anthropic_mod._REFUSES_VISION.clear()
        oci_mod._REFUSES_VISION.clear()

    def test_chat_message_roundtrip_and_catalog_flag(self) -> None:
        plain = ChatMessage("user", "Hello")
        self.assertNotIn("images", plain.to_dict())
        self.assertEqual(ChatMessage.from_dict(plain.to_dict()).images, [])

        img = synthetic_png()
        with_img = ChatMessage("user", "Check this", images=[img])
        restored = ChatMessage.from_dict(with_img.to_dict())
        self.assertEqual(restored.images, [img])

    def test_openai_compatible_image_payload_and_refusal_cache(self) -> None:
        router = Router()
        seen: list[dict[str, Any]] = []

        def ok_handler(req: httpx.Request) -> httpx.Response:
            seen.append(json.loads(req.content))
            return sse_openai("Read INV-9901")

        router.add("POST", "https://api.example.test/v1/chat/completions", ok_handler)
        model = OpenAICompatible(label="Stub", base_url="https://api.example.test/v1", api_key="k",
                                 model="vision-1", transport=router.transport())

        # Text-only messages keep the exact existing string shape.
        run(complete(model, [ChatMessage("user", "Plain text")]))
        self.assertEqual(seen[-1]["messages"], [{"role": "user", "content": "Plain text"}])

        # Image messages serialize multimodal content parts.
        img = synthetic_png()
        res = run(complete(model, [ChatMessage("user", "Read figure", images=[img])]))
        self.assertEqual(res.text, "Read INV-9901")
        msg = seen[-1]["messages"][0]
        self.assertEqual(msg["role"], "user")
        self.assertEqual(msg["content"][0], {"type": "text", "text": "Read figure"})
        self.assertEqual(msg["content"][1]["type"], "image_url")
        self.assertEqual(msg["content"][1]["image_url"]["url"], f"data:image/png;base64,{img.data_b64}")

        # A model that refuses image input raises vision_unsupported and is cached without retrying.
        text_only = OpenAICompatible(label="Stub", base_url="https://api.example.test/v1", api_key="k",
                                     model="text-only-1", transport=router.transport())
        router.add("POST", "https://api.example.test/v1/chat/completions",
                   lambda req: httpx.Response(400, json={"error": {"message": "This model does not support image input."}}))
        before = len(router.requests)
        with self.assertRaises(UpstreamError) as ctx:
            run(complete(text_only, [ChatMessage("user", "Read figure", images=[img])]))
        self.assertEqual(ctx.exception.code, "vision_unsupported")
        self.assertEqual(len(router.requests), before + 1)

        # Second attempt fails immediately from _REFUSES_VISION with zero network calls.
        with self.assertRaises(UpstreamError) as ctx2:
            run(complete(text_only, [ChatMessage("user", "Read again", images=[img])]))
        self.assertEqual(ctx2.exception.code, "vision_unsupported")
        self.assertEqual(len(router.requests), before + 1)

    def test_anthropic_image_payload_and_refusal(self) -> None:
        router = Router()
        seen: list[dict[str, Any]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(json.loads(req.content))
            return sse_anthropic("Anthropic saw image")

        router.add("POST", "https://api.anthropic.test/v1/messages", handler)
        model = AnthropicModel(label="Claude", base_url="https://api.anthropic.test/v1", api_key="k",
                               model="claude-vision", transport=router.transport())
        img = synthetic_png()
        res = run(complete(model, [ChatMessage("user", "Inspect", images=[img])]))
        self.assertEqual(res.text, "Anthropic saw image")
        blocks = seen[-1]["messages"][0]["content"]
        self.assertEqual(blocks[0]["type"], "text")
        self.assertEqual(blocks[1]["type"], "image")
        self.assertEqual(blocks[1]["source"], {"type": "base64", "media_type": "image/png", "data": img.data_b64})

        router.add("POST", "https://api.anthropic.test/v1/messages",
                   lambda req: httpx.Response(400, json={"error": {"message": "unsupported content type: image"}}))
        before = len(router.requests)
        with self.assertRaises(UpstreamError) as ctx:
            run(complete(model, [ChatMessage("user", "Inspect", images=[img])]))
        self.assertEqual(ctx.exception.code, "vision_unsupported")
        with self.assertRaises(UpstreamError):
            run(complete(model, [ChatMessage("user", "Inspect", images=[img])]))
        self.assertEqual(len(router.requests), before + 1)

    def test_oci_signed_image_payload_and_refusal(self) -> None:
        router = Router()
        seen: list[dict[str, Any]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            oci_verify(req)
            seen.append(json.loads(req.content))
            return oci_answer("OCI saw image")

        router.add("POST", OCI_CHAT, handler)
        model = OCIModel(label="OCI", base_url=OCI_BASE, model="cohere.command-vision", private_key=PEM,
                         tenancy=TENANCY, user=USER, fingerprint=FINGERPRINT, compartment_id=COMPARTMENT,
                         transport=router.transport())
        img = synthetic_png()
        res = run(complete(model, [ChatMessage("user", "Inspect OCI", images=[img])]))
        self.assertEqual(res.text, "OCI saw image")
        parts = seen[-1]["chatRequest"]["messages"][0]["content"]
        self.assertEqual(parts[0], {"type": "TEXT", "text": "Inspect OCI"})
        self.assertEqual(parts[1], {"type": "IMAGE", "source": {
            "type": "BASE64", "mediaType": "image/png", "data": img.data_b64}})

    def test_sealed_workspace_blocks_cloud_vision_and_masks_local_text(self) -> None:
        router = Router()
        captured: list[dict[str, Any]] = []

        def local_handler(req: httpx.Request) -> httpx.Response:
            captured.append(json.loads(req.content))
            return sse_openai("Local vision ok")

        router.add("POST", "http://127.0.0.1:11434/v1/chat/completions", local_handler)
        router.add("GET", "http://127.0.0.1:11434/v1/models", {"data": [{"id": "llava"}]})
        h = Harness(router=router)
        try:
            ws = h.setup_workspace(with_model=False)
            cloud = h.api("POST", f"/api/w/{ws}/providers", json={
                "kind": "openai", "label": "Cloud", "api_key": "sk-test", "models": ["gpt-4o"]})
            local = h.api("POST", f"/api/w/{ws}/providers", json={
                "kind": "openai_compatible", "label": "Local", "base_url": "http://127.0.0.1:11434/v1"})
            h.api("PATCH", f"/api/w/{ws}", json={"egress_policy": "sealed"})

            with self.assertRaises(Forbidden) as ctx:
                build_model(h.engine, ws, cloud["id"], "gpt-4o")
            self.assertEqual(ctx.exception.code, "egress_blocked")

            mdl = build_model(h.engine, ws, local["id"], "llava")
            img = synthetic_png()
            res = run(complete(mdl, [ChatMessage(
                "user", "Check IBAN SA44 2000 0001 2345 6789 1234 with image", images=[img])]))
            self.assertEqual(res.text, "Local vision ok")
            parts = captured[-1]["messages"][0]["content"]
            self.assertIn("SA44 **** 1234", parts[0]["text"])
            self.assertNotIn("2000 0001 2345 6789", parts[0]["text"])
            self.assertEqual(parts[1]["type"], "image_url")
        finally:
            h.close()


    def test_image_validation_errors_are_not_cached_as_vision_refusals(self) -> None:
        router = Router()
        img = synthetic_png()
        model = OpenAICompatible(label="Stub", base_url="https://api.example.test/v1", api_key="k",
                                 model="vision-cap", transport=router.transport())

        for msg in (
            "Invalid image: the file is larger than 20 MB",
            "Invalid base64 image data",
            '{"detail":[{"msg":"expected a string"}]}',
        ):
            router.add("POST", "https://api.example.test/v1/chat/completions",
                       lambda req, m=msg: httpx.Response(400, json={"error": {"message": m}}))
            with self.assertRaises(UpstreamError) as ctx:
                run(complete(model, [ChatMessage("user", "Read figure", images=[img])]))
            self.assertEqual(ctx.exception.code, "llm_error")
            self.assertNotIn((model.base_url, model.model), openai_mod._REFUSES_VISION)

        # A subsequent valid image request still goes through.
        router.add("POST", "https://api.example.test/v1/chat/completions",
                   lambda req: sse_openai("Read ok after oversized image"))
        res = run(complete(model, [ChatMessage("user", "Read figure", images=[img])]))
        self.assertEqual(res.text, "Read ok after oversized image")

    def test_cloud_vision_off_by_default_blocks_non_local_images(self) -> None:
        router = Router()
        captured: list[dict[str, Any]] = []

        def cloud_handler(req: httpx.Request) -> httpx.Response:
            captured.append(json.loads(req.content))
            return sse_openai("Cloud vision ok")

        router.add("POST", "https://api.openai.com/v1/chat/completions", cloud_handler)
        h = Harness(router=router)
        try:
            ws = h.setup_workspace(with_model=False)
            cloud = h.api("POST", f"/api/w/{ws}/providers", json={
                "kind": "openai", "label": "Cloud", "api_key": "sk-test", "models": ["gpt-4o"]})
            img = synthetic_png()

            # Default workspace has cloud_vision off: images are blocked before any network call.
            mdl = build_model(h.engine, ws, cloud["id"], "gpt-4o")
            before = len(router.requests)
            with self.assertRaises(Forbidden) as ctx:
                run(complete(mdl, [ChatMessage("user", "Read receipt", images=[img])]))
            self.assertEqual(ctx.exception.code, "egress_blocked")
            self.assertEqual(len(router.requests), before)

            # Enabling cloud_vision allows images to reach the cloud model.
            h.api("PATCH", f"/api/w/{ws}", json={"cloud_vision": True})
            mdl_enabled = build_model(h.engine, ws, cloud["id"], "gpt-4o")
            res = run(complete(mdl_enabled, [ChatMessage("user", "Read receipt", images=[img])]))
            self.assertEqual(res.text, "Cloud vision ok")
            self.assertEqual(captured[-1]["messages"][0]["content"][1]["type"], "image_url")
        finally:
            h.close()


    def test_image_size_400_is_not_cached_as_vision_refusal(self) -> None:
        router = Router()
        img = synthetic_png()
        mdl = OpenAICompatible(label="Stub", base_url="https://api.example.test/v1", api_key="k",
                               model="vision-size-1", transport=router.transport())

        for msg in ("Invalid image_url: the file is larger than 20 MB", "image input too large"):
            router.add("POST", "https://api.example.test/v1/chat/completions",
                       lambda req, m=msg: httpx.Response(400, json={"error": {"message": m}}))
            before = len(router.requests)
            with self.assertRaises(UpstreamError) as ctx:
                run(complete(mdl, [ChatMessage("user", "Read figure", images=[img])]))
            self.assertNotEqual(ctx.exception.code, "vision_unsupported")
            self.assertEqual(len(router.requests), before + 1)

        # Model must not be cached in _REFUSES_VISION; subsequent valid calls still reach the network.
        router.add("POST", "https://api.example.test/v1/chat/completions",
                   lambda req: sse_openai("Read ok after resize"))
        before = len(router.requests)
        res = run(complete(mdl, [ChatMessage("user", "Read smaller figure", images=[img])]))
        self.assertEqual(res.text, "Read ok after resize")
        self.assertEqual(len(router.requests), before + 1)


    def test_explicit_image_refusal_400_is_cached_as_vision_unsupported(self) -> None:
        router = Router()
        img = synthetic_png()
        cases = (
            ("vision-refusal-openai", "Invalid content type. image_url is only supported by certain models."),
            ("vision-refusal-llamacpp", "image input is not supported - hint: if this is unexpected, you may need to provide the mmproj"),
        )
        for model_name, msg in cases:
            mdl = OpenAICompatible(label="Stub", base_url="https://api.example.test/v1", api_key="k",
                                   model=model_name, transport=router.transport())
            router.add("POST", "https://api.example.test/v1/chat/completions",
                       lambda req, m=msg: httpx.Response(400, json={"error": {"message": m}}))
            with self.assertRaises(UpstreamError) as ctx:
                run(complete(mdl, [ChatMessage("user", "Read figure", images=[img])]))
            self.assertEqual(ctx.exception.code, "vision_unsupported")
            self.assertIn((mdl.base_url, mdl.model), openai_mod._REFUSES_VISION)

            # Cached refusal must short-circuit subsequent image calls without hitting the network.
            before = len(router.requests)
            with self.assertRaises(UpstreamError) as cached_ctx:
                run(complete(mdl, [ChatMessage("user", "Read figure again", images=[img])]))
            self.assertEqual(cached_ctx.exception.code, "vision_unsupported")
            self.assertEqual(len(router.requests), before)


if __name__ == "__main__":
    unittest.main()
