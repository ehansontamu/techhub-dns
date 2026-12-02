"""Use synthetic PDFs and barcodes, without any FedEx request or printer."""
from io import BytesIO
import base64

import pymupdf
import pytest
from reportlab.pdfgen.canvas import Canvas
from reportlab.graphics.barcode.code128 import Code128

from test_shipments import db, service, plan
from app.services.shipping_labels import printable_label_pdf
from app.utils.exceptions import ValidationError


def label_page(size=(288, 432), offset=(0, 0), rotate=False):
    buffer = BytesIO()
    canvas = Canvas(buffer, pagesize=size)
    canvas.translate(*offset)
    if rotate:
        canvas.rotate(90)
    canvas.setFont("Helvetica", 12)
    canvas.drawString(18, 390, "EXAMPLE RECEIVER")
    canvas.drawString(18, 372, "100 Example Street")
    canvas.drawString(18, 354, "Houston TX 77001")
    Code128("EXAMPLE123456", barHeight=60, barWidth=1).drawOn(canvas, 18, 36)
    canvas.save()
    return buffer.getvalue()


def check_label(result):
    with pymupdf.open(stream=result, filetype="pdf") as pdf:
        assert len(pdf) == 1
        page = pdf[0]
        assert page.rect.width == 288 and page.rect.height == 432
        assert "EXAMPLE RECEIVER" in page.get_text()
        spans = [span for block in page.get_text("dict")["blocks"] if "lines" in block for line in block["lines"] for span in line["spans"]]
        assert all(abs(span["size"] - 12) < 0.01 for span in spans)
        assert page.get_drawings()  # Barcode remains vector drawing objects.


def test_already_correct_label_is_preserved_byte_for_byte():
    original = label_page()
    result = printable_label_pdf(original)
    assert result == original
    check_label(result)


@pytest.mark.parametrize("offset", [(0, 0), (162, 180), (324, 360)])
def test_trims_letter_page_margins_without_scaling_or_losing_label_text(offset):
    check_label(printable_label_pdf(label_page((612, 792), offset)))


def test_landscape_6_by_4_rotates_to_4_by_6_without_scaling():
    check_label(printable_label_pdf(label_page((432, 288), (432, 0), rotate=True)))


def test_malformed_blank_multipage_or_content_too_large_is_not_blindly_cropped():
    buffer = BytesIO()
    canvas = Canvas(buffer, pagesize=(612, 792))
    canvas.drawString(10, 770, "TOP OF FULL PAGE")
    canvas.drawString(10, 10, "BOTTOM MUST NOT BE LOST")
    canvas.save()
    with pytest.raises(ValidationError, match="without cutting or shrinking"):
        printable_label_pdf(buffer.getvalue())
    for content in [b"%PDF-not-real", b"not a pdf"]:
        with pytest.raises(ValidationError):
            printable_label_pdf(content)
    for pages in [1, 2]:
        buffer = BytesIO(); canvas = Canvas(buffer, pagesize=(288, 432))
        for _ in range(pages):
            canvas.showPage()
        canvas.save()
        with pytest.raises(ValidationError):
            printable_label_pdf(buffer.getvalue())


def test_downloads_and_agent_label_path_use_printable_version_but_original_is_retained(db):
    svc = service(db)
    shipment = svc.save_draft("order-1", plan(), "staff")
    shipment = svc.quote_rates("order-1", shipment.revision, "staff")
    shipment = svc.create("order-1", shipment.revision, "staff")
    original = label_page((612, 792), (162, 180))
    shipment.packages = [{**shipment.packages[0], "encoded_label": base64.b64encode(original).decode()}]
    db.commit()
    check_label(svc.label(shipment.id, 0))
    assert svc.label(shipment.id, 0, original=True) == original
    assert base64.b64decode(shipment.packages[0]["encoded_label"]) == original
    assert svc.carrier.create_shipment.call_count == 1


def test_page_rotation_metadata_does_not_hide_or_clip_label_contents():
    with pymupdf.open(stream=label_page(), filetype="pdf") as source:
        source[0].set_rotation(90)
        original = source.tobytes()
    check_label(printable_label_pdf(original))


def test_missing_renderer_does_not_block_original_download(db):
    import builtins
    from unittest.mock import patch
    svc = service(db)
    shipment = svc.save_draft("order-1", plan(), "staff")
    shipment = svc.quote_rates("order-1", shipment.revision, "staff")
    shipment = svc.create("order-1", shipment.revision, "staff")
    importer = builtins.__import__
    def without_renderer(name, *args, **kwargs):
        if name == "app.services.shipping_labels":
            raise ImportError("Renderer not installed")
        return importer(name, *args, **kwargs)
    with patch("builtins.__import__", side_effect=without_renderer):
        assert svc.label(shipment.id, 0, original=True).startswith(b"%PDF-")
        with pytest.raises(ValidationError, match="Install the updated backend requirements"):
            svc.label(shipment.id, 0)


def test_concurrent_label_downloads_return_consistent_vector_pages():
    from concurrent.futures import ThreadPoolExecutor
    original = label_page((612, 792), (162, 180))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(printable_label_pdf, [original] * 8))
    for result in results:
        check_label(result)
