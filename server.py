"""
MCP server for MX10 (and compatible) Bluetooth thermal label printers.

Run:  python server.py
Or configure in Claude Code's MCP settings.
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import textwrap

from mcp.server.fastmcp import FastMCP
from PIL import Image

from printer import ThermalPrinter, scan_printers, PAPER_WIDTH

mcp = FastMCP(
    "thermal-printer",
    instructions="Control an MX10 Bluetooth thermal label printer. Use discover_printers to find nearby printers, connect_printer to connect, then print_text/print_image_file/print_label to print.",
)

# Shared printer instance (persists across tool calls within a session)
_printer = ThermalPrinter()

# Optional pre-configured printer address (set via PRINTER_ADDRESS env var)
_default_address = os.environ.get("PRINTER_ADDRESS", "")


async def _ensure_connected() -> str | None:
    """Auto-connect to PRINTER_ADDRESS if set and not already connected.

    Returns None on success, or an error string if connection failed.
    """
    if _printer.connected:
        return None
    if not _default_address:
        return "Error: printer not connected. Use connect_printer first."
    try:
        await _printer.connect(_default_address)
        return None
    except Exception as exc:
        return f"Error: auto-connect to {_default_address} failed: {exc}"


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def discover_printers(timeout: int = 10) -> str:
    """Scan for nearby compatible Bluetooth thermal printers.

    Returns a list of discovered printers with name and address.
    Use the address to connect with `connect_printer`.

    Args:
        timeout: BLE scan duration in seconds (default 10)
    """
    results = await scan_printers(timeout=timeout)
    if not results:
        return "No compatible printers found. Make sure the printer is powered on."
    lines = [f"- {r['name']}  ({r['address']})" for r in results]
    return "Found printers:\n" + "\n".join(lines)


@mcp.tool()
async def connect_printer(address: str = "") -> str:
    """Connect to a thermal printer by its Bluetooth address.

    Args:
        address: Bluetooth address from discover_printers (e.g. AA:BB:CC:DD:EE:FF).
            If omitted, uses the PRINTER_ADDRESS environment variable.
    """
    addr = address or _default_address
    if not addr:
        return "Error: no address provided and PRINTER_ADDRESS not set."
    if _printer.connected:
        await _printer.disconnect()
    msg = await _printer.connect(addr)
    return msg


@mcp.tool()
async def disconnect_printer() -> str:
    """Disconnect from the currently connected printer."""
    if not _printer.connected:
        return "No printer connected."
    await _printer.disconnect()
    return "Disconnected."


@mcp.tool()
async def printer_status() -> str:
    """Check whether a printer is currently connected."""
    return "Connected" if _printer.connected else "Not connected"


@mcp.tool()
async def print_text(
    text: str,
    font_size: int = 24,
    align: str = "left",
    bold: bool = False,
    energy: int = 8000,
) -> str:
    """Print text on the thermal printer.

    Args:
        text: The text to print. Use \\n for newlines.
        font_size: Font size in pixels (default 24).
        align: Text alignment - "left", "center", or "right".
        bold: Use bold font weight.
        energy: Heat energy 1-65535 (higher = darker, default 8000).
    """
    err = await _ensure_connected()
    if err:
        return err
    await _printer.print_text(text, font_size=font_size, align=align, bold=bold, energy=energy)
    return f"Printed text ({len(text)} chars)."


@mcp.tool()
async def print_image_file(path: str, energy: int = 8000) -> str:
    """Print an image file (PNG, JPG, BMP, etc.) on the thermal printer.

    The image is automatically resized to fit the 384-pixel paper width.

    Args:
        path: Absolute path to the image file.
        energy: Heat energy 1-65535 (higher = darker, default 8000).
    """
    err = await _ensure_connected()
    if err:
        return err
    path = os.path.expanduser(path)
    if not os.path.isfile(path):
        return f"Error: file not found: {path}"
    await _printer.print_image_file(path, energy=energy)
    return f"Printed image: {os.path.basename(path)}"


@mcp.tool()
async def print_image_base64(data: str, energy: int = 8000) -> str:
    """Print an image from base64-encoded data.

    Useful when generating images on the fly (e.g. barcodes, QR codes).

    Args:
        data: Base64-encoded PNG/JPG image data.
        energy: Heat energy 1-65535 (higher = darker, default 8000).
    """
    err = await _ensure_connected()
    if err:
        return err
    raw = base64.b64decode(data)
    img = Image.open(io.BytesIO(raw))
    if img.mode in ("RGBA", "LA") or "transparency" in img.info:
        bg = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "RGBA":
            bg.paste(img, mask=img.split()[-1])
        else:
            bg.paste(img)
        img = bg
    await _printer.print_image(img, energy=energy)
    return "Printed base64 image."


@mcp.tool()
async def print_label(
    title: str,
    subtitle: str = "",
    barcode_text: str = "",
    extra_lines: list[str] | None = None,
    energy: int = 8000,
) -> str:
    """Print a formatted stock/product label.

    Generates a label image with title, optional subtitle, optional barcode
    text, and optional extra detail lines, then prints it.

    Args:
        title: Main label text (e.g. product name). Printed large and bold.
        subtitle: Secondary text (e.g. SKU or category). Printed medium.
        barcode_text: Text to render as a Code128 barcode. Requires the
            `python-barcode` package. Omit to skip the barcode.
        extra_lines: Additional lines printed small at the bottom (e.g. price, location).
        energy: Heat energy 1-65535 (higher = darker, default 8000).
    """
    err = await _ensure_connected()
    if err:
        return err

    from PIL import ImageDraw, ImageFont

    # Resolve fonts
    def _load_font(size):
        for p in [
            "/System/Library/Fonts/Helvetica.ttc",
            "/System/Library/Fonts/Monaco.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]:
            try:
                return ImageFont.truetype(p, size)
            except (OSError, IOError):
                continue
        return ImageFont.load_default()

    font_title = _load_font(32)
    font_sub = _load_font(22)
    font_small = _load_font(16)
    margin = 12

    # Build sections top-down, track total height
    sections: list[Image.Image] = []

    # Title
    tmp_draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    wrapped = textwrap.fill(title, width=PAPER_WIDTH // (font_title.size * 6 // 10) or 20)
    bbox = tmp_draw.textbbox((0, 0), wrapped, font=font_title)
    h = bbox[3] - bbox[1] + margin
    sec = Image.new("RGB", (PAPER_WIDTH, h + margin), "white")
    ImageDraw.Draw(sec).text((margin, margin // 2), wrapped, fill="black", font=font_title)
    sections.append(sec)

    # Subtitle
    if subtitle:
        bbox = tmp_draw.textbbox((0, 0), subtitle, font=font_sub)
        h = bbox[3] - bbox[1] + margin
        sec = Image.new("RGB", (PAPER_WIDTH, h), "white")
        ImageDraw.Draw(sec).text((margin, 0), subtitle, fill="black", font=font_sub)
        sections.append(sec)

    # Barcode
    if barcode_text:
        try:
            import barcode
            from barcode.writer import ImageWriter

            code128 = barcode.get("code128", barcode_text, writer=ImageWriter())
            buf = io.BytesIO()
            code128.write(buf, options={"module_width": 0.4, "module_height": 12, "quiet_zone": 2, "font_size": 10, "text_distance": 4})
            buf.seek(0)
            bc_img = Image.open(buf).convert("RGB")
            # Resize to fit paper width with some margin
            target_w = PAPER_WIDTH - 2 * margin
            ratio = target_w / bc_img.width
            bc_img = bc_img.resize((target_w, int(bc_img.height * ratio)))
            sec = Image.new("RGB", (PAPER_WIDTH, bc_img.height + margin), "white")
            sec.paste(bc_img, (margin, 0))
            sections.append(sec)
        except ImportError:
            # Fallback: print barcode text as plain text
            bbox = tmp_draw.textbbox((0, 0), barcode_text, font=font_small)
            h = bbox[3] - bbox[1] + margin
            sec = Image.new("RGB", (PAPER_WIDTH, h), "white")
            ImageDraw.Draw(sec).text((margin, 0), f"[{barcode_text}]", fill="black", font=font_small)
            sections.append(sec)

    # Extra lines
    if extra_lines:
        for line in extra_lines:
            bbox = tmp_draw.textbbox((0, 0), line, font=font_small)
            h = bbox[3] - bbox[1] + 6
            sec = Image.new("RGB", (PAPER_WIDTH, h), "white")
            ImageDraw.Draw(sec).text((margin, 0), line, fill="black", font=font_small)
            sections.append(sec)

    # Compose final image
    total_h = sum(s.height for s in sections) + margin
    label_img = Image.new("RGB", (PAPER_WIDTH, total_h), "white")
    y = 0
    for s in sections:
        label_img.paste(s, (0, y))
        y += s.height

    await _printer.print_image(label_img, energy=energy)
    return f"Printed label: {title}"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
