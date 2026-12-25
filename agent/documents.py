"""Text and images from project files, given their bytes."""

import io
import zipfile

MAX_MEMBER_BYTES = 20_000_000
MAX_ARCHIVE_BYTES = 50_000_000  # unpacked, nested archives included
MAX_ARCHIVE_DEPTH = 3
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")


def extract_text(data, path, depth=0, budget=None):
  """Returns the text of a PDF, DOCX, XLSX, ZIP or plain-text file."""
  name = path.lower()
  if name.endswith(".pdf"):
    from pypdf import PdfReader
    return "\n".join(
        f"[page {i}]\n{page.extract_text() or ''}"
        for i, page in enumerate(PdfReader(io.BytesIO(data)).pages, 1))
  if name.endswith(".docx"):
    import docx
    document = docx.Document(io.BytesIO(data))
    lines = [p.text for p in document.paragraphs]
    for table in document.tables:
      lines += [" | ".join(c.text for c in row.cells) for row in table.rows]
    return "\n".join(lines)
  if name.endswith((".xlsx", ".xlsm")):
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
    lines = []
    for sheet in book.worksheets:
      lines.append(f"[sheet {sheet.title}]")
      for row in sheet.iter_rows():
        cells = [str(c.value) for c in row if c.value is not None]
        if cells:
          lines.append(" | ".join(cells))
    return "\n".join(lines)
  if name.endswith(".zip"):
    parts = []
    budget = [MAX_ARCHIVE_BYTES] if budget is None else budget
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
      for info in archive.infolist():
        if info.is_dir() or info.file_size > MAX_MEMBER_BYTES:
          continue
        parts.append(f"[file {info.filename}]")
        if info.filename.lower().endswith(IMAGE_TYPES):
          continue
        if info.file_size > budget[0] or depth >= MAX_ARCHIVE_DEPTH:
          parts.append("[not read: the archive is too large or nested too deep]")
          continue
        budget[0] -= info.file_size
        parts.append(extract_text(
            archive.read(info), info.filename, depth + 1, budget))
    return "\n".join(parts)
  if name.endswith(IMAGE_TYPES) or b"\x00" in data[:4096]:
    return ""
  return data.decode("utf-8", "replace")


def render(data, path, page=1, box=None, max_side=1600):
  """Returns PNG bytes of a PDF page or image, optionally zoomed to `box`.

  `box` is [left, top, right, bottom] as fractions from 0 to 1.
  """
  from PIL import Image
  if path.lower().endswith(".pdf"):
    import pypdfium2
    document = pypdfium2.PdfDocument(data)
    try:
      if not 1 <= page <= len(document):
        raise ValueError(f"page must be 1 to {len(document)}")
      sheet = document[page - 1]
      # A zoomed view is rendered larger so small callouts stay legible.
      scale = (max_side * (3 if box else 1)) / max(sheet.get_size())
      image = sheet.render(scale=min(scale, 8)).to_pil()
    finally:
      document.close()
  else:
    image = Image.open(io.BytesIO(data))
  if box:
    left, top, right, bottom = (min(max(float(v), 0), 1) for v in box)
    image = image.crop((int(left * image.width), int(top * image.height),
                        int(right * image.width), int(bottom * image.height)))
  image = image.convert("RGB")
  image.thumbnail((max_side, max_side))
  out = io.BytesIO()
  image.save(out, "PNG")
  return out.getvalue()
