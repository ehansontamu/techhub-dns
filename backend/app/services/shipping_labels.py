"""Prepare a 4 x 6 printable label without rasterizing or rescaling its contents."""

from threading import Lock

import pymupdf
from PIL import Image, ImageChops

from app.utils.exceptions import ValidationError

WIDTH, HEIGHT = 288, 432  # PDF points: 72 per inch.
MARGIN = 6  # Preserve additional whitespace around all visible content.
_PDF_LOCK = Lock()  # MuPDF must not run concurrently in a gthread web worker.


def printable_label_pdf(content: bytes) -> bytes:
    with _PDF_LOCK:
        return _prepare_label_pdf(content)


def _prepare_label_pdf(content: bytes) -> bytes:
    if len(content) > 8 * 1024 * 1024:
        raise ValidationError("Label PDF is too large to prepare automatically; review the carrier original")
    try:
        with pymupdf.open(stream=content, filetype="pdf") as source:
            if source.is_encrypted or len(source) != 1:
                raise ValidationError("Expected one unencrypted label page; review the carrier original")
            page = source[0]
            if page.rotation:
                page.remove_rotation()
            if page.first_annot is not None or page.first_widget is not None:
                source.bake(annots=True, widgets=True)
                page = source[0]
            width, height = page.rect.width, page.rect.height
            if min(width, height) <= 0 or max(width, height) > 1200:
                raise ValidationError("Unexpected label page size; review the carrier original")
            # Rendering is used only to locate blank margins. The output copies the
            # original PDF objects, retaining vector text and barcode edges at 1:1.
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csRGB, alpha=False)
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            difference = ImageChops.difference(image, Image.new("RGB", image.size, "white"))
            bounds = difference.convert("L").point(lambda value: 255 if value > 2 else 0).getbbox()
            if not bounds:
                raise ValidationError("Label PDF is blank; review the carrier original")
            if abs(width - WIDTH) < 0.1 and abs(height - HEIGHT) < 0.1:
                return content  # Already correct; retain its existing layout and quiet zones.
            if abs(width - HEIGHT) < 0.1 and abs(height - WIDTH) < 0.1:
                landscape, crop_width, crop_height = True, width, height
                left, top = 0, 0
            else:
                ink = pymupdf.Rect(*(value / 2 for value in bounds))
                if ink.width + 2 * MARGIN <= WIDTH and ink.height + 2 * MARGIN <= HEIGHT:
                    landscape = False
                elif ink.width + 2 * MARGIN <= HEIGHT and ink.height + 2 * MARGIN <= WIDTH:
                    landscape = True
                else:
                    raise ValidationError("Label content does not fit 4 x 6 without cutting or shrinking it; review the carrier original")
                crop_width = min(width, HEIGHT if landscape else WIDTH)
                crop_height = min(height, WIDTH if landscape else HEIGHT)
                left = max(0, min(width - crop_width, (ink.x0 + ink.x1 - crop_width) / 2))
                top = max(0, min(height - crop_height, (ink.y0 + ink.y1 - crop_height) / 2))
            clip = pymupdf.Rect(left, top, left + crop_width, top + crop_height)
            dest_width, dest_height = (crop_height, crop_width) if landscape else (crop_width, crop_height)
            destination = pymupdf.Rect((WIDTH - dest_width) / 2, (HEIGHT - dest_height) / 2,
                                      (WIDTH + dest_width) / 2, (HEIGHT + dest_height) / 2)
            with pymupdf.open() as output:
                target = output.new_page(width=WIDTH, height=HEIGHT)
                target.show_pdf_page(destination, source, 0, clip=clip, rotate=90 if landscape else 0)
                return output.tobytes(garbage=4, deflate=True)
    except ValidationError:
        raise
    except Exception as exc:
        # Never include PDF contents or carrier data in a user-facing error.
        raise ValidationError("The saved label could not be prepared as a PDF; review the carrier original") from exc
