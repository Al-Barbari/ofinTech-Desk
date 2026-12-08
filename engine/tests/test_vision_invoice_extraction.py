"""End-to-end vision invoice extraction: indexing image/scanned PDF attachments without OCR,
attaching normalized images in ``read_document``, enforcing the ``cloud_vision`` workspace boundary,
checking visual-only figures with ``check_invoice``, and falling back when a model refuses vision."""

from __future__ import annotations

import asyncio
import io
import json
import os
import unittest
from typing import Any
from unittest.mock import patch

import httpx2 as httpx
from PIL import Image, ImageDraw
from pypdf import PdfWriter

from desk_engine.agent.invoice_tools import check_invoice
from desk_engine.agent.tools import ToolContext, registry
from desk_engine.knowledge import ocr

from .helpers import FakeLLM, Harness, Router


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def make_invoice_png(*, fmt: str = "PNG", size: tuple[int, int] = (420, 180)) -> bytes:
    """Synthesize an in-memory invoice image (never a real document)."""
    img = Image.new("RGB", size, color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([6, 6, size[0] - 7, size[1] - 7], outline=(0, 0, 0), width=2)
    draw.text((16, 18), "ACME SUPPLIES LTD | VAT 15%", fill=(0, 0, 0))
    draw.text((16, 46), "Invoice: INV-9901 | Date: 2026-11-29", fill=(0, 0, 0))
    draw.text((16, 78), "Item A: 399.99", fill=(0, 0, 0))
    draw.text((16, 110), "Subtotal: 399.99 | VAT (15%): 60.00 | Total: 459.99", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def make_scanned_pdf(png_bytes: bytes) -> bytes:
    """Create a single-page PDF containing only an embedded image and zero text layer."""
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    jpg_buf = io.BytesIO()
    im.save(jpg_buf, format="JPEG", quality=90)
    jpg = jpg_buf.getvalue()

    writer = PdfWriter()
    page = writer.add_blank_page(width=im.width, height=im.height)

    img_obj = DecodedStreamObject()
    img_obj.set_data(jpg)
    img_obj.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(im.width),
        NameObject("/Height"): NumberObject(im.height),
        NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/Filter"): NameObject("/DCTDecode"),
    })
    img_ref = writer._add_object(img_obj)
    xobj = DictionaryObject({NameObject("/Im0"): img_ref})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): xobj})

    content = DecodedStreamObject()
    content.set_data(f"q {im.width} 0 0 {im.height} 0 0 cm /Im0 Do Q".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(content)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def sse_tool_call(call_id: str, name: str, args: dict[str, Any]) -> httpx.Response:
    chunks = [
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
        ]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}],
         "usage": {"prompt_tokens": 20, "completion_tokens": 12}},
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def sse_text(text: str) -> httpx.Response:
    chunks = [
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 30, "completion_tokens": 18}},
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


class VisionInvoiceExtraction(unittest.TestCase):
    def setUp(self) -> None:
        ocr.tesseract.cache_clear()
        ocr.languages.cache_clear()

    def tearDown(self) -> None:
        ocr.tesseract.cache_clear()
        ocr.languages.cache_clear()

    def test_upload_and_read_document_without_ocr(self) -> None:
        with patch.dict(os.environ, {"DESK_OCR": "off"}):
            ocr.tesseract.cache_clear()
            h = Harness()
            self.addCleanup(h.close)
            ws = h.setup_workspace(with_model=False)

            png_data = make_invoice_png(fmt="PNG")
            tif_data = make_invoice_png(fmt="TIFF", size=(2600, 900))
            pdf_data = make_scanned_pdf(png_data)

            up = h.api("POST", f"/api/w/{ws}/documents", files=[
                ("files", ("invoice.png", png_data)),
                ("files", ("scan.tif", tif_data)),
                ("files", ("scanned.pdf", pdf_data)),
            ])
            h.settle()
            self.assertEqual(up["failed"], [])
            docs = {d["name"]: d for d in up["added"]}
            for name in ("invoice.png", "scan.tif", "scanned.pdf"):
                got = h.engine.knowledge.get(ws, docs[name]["id"])
                self.assertEqual(got["status"], "indexed")
                self.assertEqual(got["pages"], 1)

            workspace = dict(h.engine.db.one("SELECT * FROM workspaces WHERE id = ?", (ws,)))
            user = h.engine.db.one("SELECT user_id FROM members WHERE workspace_id = ?", (ws,))["user_id"]
            ctx = ToolContext(h.engine, workspace, user)

            async def read_doc(doc_id: str):
                tools = await registry.for_context(ctx)
                return await tools["read_document"].handler(ctx, {"document_id": doc_id})

            out_png = run(read_doc(docs["invoice.png"]["id"]))
            self.assertEqual(len(out_png.images), 1)
            self.assertEqual(out_png.images[0].mime_type, "image/png")

            # TIFF is converted to PNG and downscaled to <= 2048px for LLM compatibility.
            out_tif = run(read_doc(docs["scan.tif"]["id"]))
            self.assertEqual(len(out_tif.images), 1)
            self.assertEqual(out_tif.images[0].mime_type, "image/png")

            out_pdf = run(read_doc(docs["scanned.pdf"]["id"]))
            self.assertEqual(len(out_pdf.images), 1)
            self.assertIn("visual reading", out_pdf.text)

    def test_visual_check_invoice_never_verified_and_rate_not_added_to_text(self) -> None:
        # The 5 Dec reading (net 399.99, tax 0, total 399.99) on a visual-only document must never be VERIFIED.
        dec5 = check_invoice("", {"net": 399.99, "tax": 0, "total": 399.99, "invoice_date": "2026-11-29"}, visual=True)
        self.assertFalse(dec5["verified"])
        self.assertTrue(dec5["visual_only"])
        self.assertEqual(dec5["rates_in_text"], [])

        # Even consistent arithmetic on a visual-only document returns verified=False (cannot confirm without text).
        consistent = check_invoice(
            "",
            {"net": 399.99, "tax": 60.00, "tax_rate": 15, "total": 459.99,
             "invoice_date": "2026-11-29", "lines": [399.99]},
            visual=True,
        )
        self.assertFalse(consistent["verified"])
        self.assertTrue(consistent["visual_only"])
        self.assertEqual(consistent["problems"], [])
        # Model-given tax_rate is never added to rates_in_text.
        self.assertEqual(consistent["rates_in_text"], [])

        # When text prints 15% and the model passes tax_rate 5, rates_in_text keeps only [15.0] and flags the mismatch.
        mismatch = check_invoice(
            "Tax invoice VAT 15% Subtotal 200.00 VAT 30.00 Total 230.00",
            {"net": 200.00, "tax": 30.00, "tax_rate": 5, "total": 230.00},
        )
        self.assertFalse(mismatch["verified"])
        self.assertEqual(mismatch["rates_in_text"], [15.0])
        self.assertTrue(any("tax_rate 5%" in p for p in mismatch["problems"]))

        # Arithmetic problems are still caught and listed on visual-only documents.
        bad_math = check_invoice("", {"net": 100.00, "tax": 15.00, "total": 120.00}, visual=True)
        self.assertFalse(bad_math["verified"])
        self.assertIn("net 100.00 + tax 15.00 = 115.00, not the total 120.00.", bad_math["problems"])

    def test_cloud_vision_off_by_default_sends_no_image_to_non_local_model(self) -> None:
        with patch.dict(os.environ, {"DESK_OCR": "off"}):
            ocr.tesseract.cache_clear()
            router = Router()
            seen_payloads: list[dict[str, Any]] = []
            doc_id_holder: dict[str, str] = {}

            def chat_handler(req: httpx.Request) -> httpx.Response:
                body = json.loads(req.content)
                seen_payloads.append(body)
                if len(seen_payloads) == 1:
                    return sse_tool_call("call_1", "read_document", {"document_id": doc_id_holder["id"]})
                # Second call must receive plain string content with NO image_url blocks.
                for msg in body["messages"]:
                    self.assertNotIsInstance(msg["content"], list)
                return sse_text("Cloud vision is disabled for this workspace; enable it or use a local model.")

            h = Harness(router=router)
            router.add("POST", f"{FakeLLM.BASE}/chat/completions", chat_handler)
            self.addCleanup(h.close)
            ws = h.setup_workspace()

            up = h.api("POST", f"/api/w/{ws}/documents", files=[("files", ("receipt.png", make_invoice_png()))])
            h.settle()
            doc_id_holder["id"] = up["added"][0]["id"]

            thread = h.api("POST", f"/api/w/{ws}/threads", json={"title": "Default Cloud Vision Off"})
            h.api("POST", f"/api/w/{ws}/threads/{thread['id']}/messages", json={
                "text": "Read this receipt.",
                "attachments": [doc_id_holder["id"]],
            })
            data = h.wait_run(thread["id"])
            final = [m for m in data["messages"] if m["role"] == "assistant" and m["content"]][-1]
            self.assertIn("Cloud vision is disabled", final["content"])

    def test_end_to_end_agent_reads_attached_image_when_cloud_vision_enabled(self) -> None:
        with patch.dict(os.environ, {"DESK_OCR": "off"}):
            ocr.tesseract.cache_clear()
            router = Router()
            seen_payloads: list[dict[str, Any]] = []
            doc_id_holder: dict[str, str] = {}
            tool_outputs: list[str] = []

            def chat_handler(req: httpx.Request) -> httpx.Response:
                body = json.loads(req.content)
                seen_payloads.append(body)
                step = len(seen_payloads)
                if step == 1:
                    return sse_tool_call("call_1", "read_document", {"document_id": doc_id_holder["id"]})
                if step == 2:
                    last_msg = body["messages"][-1]
                    self.assertEqual(last_msg["role"], "user")
                    self.assertTrue(any(p.get("type") == "image_url" for p in last_msg["content"]))
                    return sse_tool_call("call_2", "check_invoice", {
                        "document_id": doc_id_holder["id"],
                        "net": 399.99,
                        "tax": 60.00,
                        "tax_rate": 15,
                        "total": 459.99,
                        "invoice_date": "2026-11-29",
                    })
                for m in body["messages"]:
                    if m["role"] == "tool":
                        tool_outputs.append(m["content"])
                return sse_text(
                    "Extracted INV-9901 (2026-11-29): Net 399.99, VAT (15%) 60.00, Total 459.99 "
                    "(NOT VERIFIED: read from the image, not checked against the document)."
                )

            h = Harness(router=router)
            router.add("POST", f"{FakeLLM.BASE}/chat/completions", chat_handler)
            self.addCleanup(h.close)
            ws = h.setup_workspace()
            h.api("PATCH", f"/api/w/{ws}", json={"cloud_vision": True})

            up = h.api("POST", f"/api/w/{ws}/documents", files=[("files", ("receipt.png", make_invoice_png()))])
            h.settle()
            doc_id = up["added"][0]["id"]
            doc_id_holder["id"] = doc_id

            thread = h.api("POST", f"/api/w/{ws}/threads", json={"title": "Receipt"})
            h.api("POST", f"/api/w/{ws}/threads/{thread['id']}/messages", json={
                "text": "Extract and check this invoice.",
                "attachments": [doc_id],
            })
            data = h.wait_run(thread["id"])
            msgs = data["messages"]
            final = [m for m in msgs if m["role"] == "assistant" and m["content"]][-1]
            self.assertIn("NOT VERIFIED: read from the image, not checked against the document", chr(10).join(tool_outputs))
            self.assertIn("459.99", final["content"])

    def test_vision_unsupported_falls_back_cleanly(self) -> None:
        with patch.dict(os.environ, {"DESK_OCR": "off"}):
            ocr.tesseract.cache_clear()
            router = Router()
            calls = 0
            doc_id_holder: dict[str, str] = {}

            def chat_handler(req: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                body = json.loads(req.content)
                if calls == 1:
                    return sse_tool_call("call_1", "read_document", {"document_id": doc_id_holder["id"]})
                if calls == 2:
                    return httpx.Response(400, json={"error": {"message": "This model does not support image input."}})
                last_msg = body["messages"][-1]
                self.assertIsInstance(last_msg["content"], str)
                self.assertIn("does not support image input", last_msg["content"])
                return sse_text("A vision-capable model or Tesseract OCR is required to read this image.")

            h = Harness(router=router)
            router.add("POST", f"{FakeLLM.BASE}/chat/completions", chat_handler)
            self.addCleanup(h.close)
            ws = h.setup_workspace()
            h.api("PATCH", f"/api/w/{ws}", json={"cloud_vision": True})

            up = h.api("POST", f"/api/w/{ws}/documents", files=[("files", ("receipt.png", make_invoice_png()))])
            h.settle()
            doc_id_holder["id"] = up["added"][0]["id"]

            thread = h.api("POST", f"/api/w/{ws}/threads", json={"title": "Fallback"})
            h.api("POST", f"/api/w/{ws}/threads/{thread['id']}/messages", json={
                "text": "Read this receipt.",
                "attachments": [doc_id_holder["id"]],
            })
            data = h.wait_run(thread["id"])
            msgs = data["messages"]
            final = [m for m in msgs if m["role"] == "assistant" and m["content"]][-1]
            self.assertIn("vision-capable model", final["content"])


if __name__ == "__main__":
    unittest.main()
