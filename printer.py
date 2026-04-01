"""
Thermal printer core module for MX10 and compatible Cat-protocol printers.
Adapted from thermy (https://github.com/mazoqui/thermy)
"""

from __future__ import annotations

import asyncio

from bleak import BleakClient, BleakScanner
from PIL import Image, ImageDraw, ImageFont


# CRC8 lookup table from cat-protocol
CRC8_TABLE = [
    0x00, 0x07, 0x0e, 0x09, 0x1c, 0x1b, 0x12, 0x15, 0x38, 0x3f, 0x36, 0x31,
    0x24, 0x23, 0x2a, 0x2d, 0x70, 0x77, 0x7e, 0x79, 0x6c, 0x6b, 0x62, 0x65,
    0x48, 0x4f, 0x46, 0x41, 0x54, 0x53, 0x5a, 0x5d, 0xe0, 0xe7, 0xee, 0xe9,
    0xfc, 0xfb, 0xf2, 0xf5, 0xd8, 0xdf, 0xd6, 0xd1, 0xc4, 0xc3, 0xca, 0xcd,
    0x90, 0x97, 0x9e, 0x99, 0x8c, 0x8b, 0x82, 0x85, 0xa8, 0xaf, 0xa6, 0xa1,
    0xb4, 0xb3, 0xba, 0xbd, 0xc7, 0xc0, 0xc9, 0xce, 0xdb, 0xdc, 0xd5, 0xd2,
    0xff, 0xf8, 0xf1, 0xf6, 0xe3, 0xe4, 0xed, 0xea, 0xb7, 0xb0, 0xb9, 0xbe,
    0xab, 0xac, 0xa5, 0xa2, 0x8f, 0x88, 0x81, 0x86, 0x93, 0x94, 0x9d, 0x9a,
    0x27, 0x20, 0x29, 0x2e, 0x3b, 0x3c, 0x35, 0x32, 0x1f, 0x18, 0x11, 0x16,
    0x03, 0x04, 0x0d, 0x0a, 0x57, 0x50, 0x59, 0x5e, 0x4b, 0x4c, 0x45, 0x42,
    0x6f, 0x68, 0x61, 0x66, 0x73, 0x74, 0x7d, 0x7a, 0x89, 0x8e, 0x87, 0x80,
    0x95, 0x92, 0x9b, 0x9c, 0xb1, 0xb6, 0xbf, 0xb8, 0xad, 0xaa, 0xa3, 0xa4,
    0xf9, 0xfe, 0xf7, 0xf0, 0xe5, 0xe2, 0xeb, 0xec, 0xc1, 0xc6, 0xcf, 0xc8,
    0xdd, 0xda, 0xd3, 0xd4, 0x69, 0x6e, 0x67, 0x60, 0x75, 0x72, 0x7b, 0x7c,
    0x51, 0x56, 0x5f, 0x58, 0x4d, 0x4a, 0x43, 0x44, 0x19, 0x1e, 0x17, 0x10,
    0x05, 0x02, 0x0b, 0x0c, 0x21, 0x26, 0x2f, 0x28, 0x3d, 0x3a, 0x33, 0x34,
    0x4e, 0x49, 0x40, 0x47, 0x52, 0x55, 0x5c, 0x5b, 0x76, 0x71, 0x78, 0x7f,
    0x6a, 0x6d, 0x64, 0x63, 0x3e, 0x39, 0x30, 0x37, 0x22, 0x25, 0x2c, 0x2b,
    0x06, 0x01, 0x08, 0x0f, 0x1a, 0x1d, 0x14, 0x13, 0xae, 0xa9, 0xa0, 0xa7,
    0xb2, 0xb5, 0xbc, 0xbb, 0x96, 0x91, 0x98, 0x9f, 0x8a, 0x8d, 0x84, 0x83,
    0xde, 0xd9, 0xd0, 0xd7, 0xc2, 0xc5, 0xcc, 0xcb, 0xe6, 0xe1, 0xe8, 0xef,
    0xfa, 0xfd, 0xf4, 0xf3,
]

PAPER_WIDTH = 384  # pixels (48 bytes per row)

SUPPORTED_PREFIXES = [
    "XW00", "JX00", "M01", "PR0", "GB0", "LY0", "LY10",
    "AI01", "GT01", "MX10", "MX05", "MX06", "MX07", "MX08", "MX09",
]

WRITE_UUIDS = [
    "0000ae01-0000-1000-8000-00805f9b34fb",
    "0000ff02-0000-1000-8000-00805f9b34fb",
    "0000ab01-0000-1000-8000-00805f9b34fb",
]

# Cat-protocol commands
CMD_GET_STATE = 0xA3
CMD_GET_INFO = 0xA8
CMD_UPDATE = 0xA9
CMD_SET_DPI = 0xA4
CMD_LATTICE = 0xA6
CMD_FEED = 0xA1
CMD_SPEED = 0xBD
CMD_ENERGY = 0xAF
CMD_BITMAP = 0xA2
CMD_APPLY_ENERGY = 0xBE
CMD_PREPARE_CAM = 0xBC


def crc8(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = CRC8_TABLE[(crc ^ b) & 0xFF]
    return crc & 0xFF


def make_command(cmd: int, payload: bytes) -> bytes:
    plen = len(payload)
    return bytes([0x51, 0x78, cmd, 0x00, plen & 0xFF, plen >> 8]) + payload + bytes([crc8(payload), 0xFF])


def int_bytes(value: int, length: int = 1) -> bytes:
    result = []
    for _ in range(length):
        result.append(value & 0xFF)
        value >>= 8
    return bytes(result)


# ---------------------------------------------------------------------------
# BLE scanning
# ---------------------------------------------------------------------------

async def scan_printers(timeout: int = 10) -> list[dict]:
    devices = await BleakScanner.discover(timeout=timeout)
    results = []
    for d in devices:
        if d.name and any(d.name.startswith(p) for p in SUPPORTED_PREFIXES):
            results.append({"name": d.name, "address": d.address})
    return results


# ---------------------------------------------------------------------------
# Printer connection & printing
# ---------------------------------------------------------------------------

class ThermalPrinter:
    def __init__(self):
        self._client: BleakClient | None = None
        self._write_char = None
        self._mtu = 200
        self._buf = bytearray(self._mtu)
        self._buf_len = 0

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def connect(self, address: str, timeout: float = 10) -> str:
        self._client = BleakClient(address, timeout=timeout)
        await self._client.connect()
        if not self._client.is_connected:
            raise ConnectionError(f"Failed to connect to {address}")
        await self._find_write_char()
        return f"Connected to {address}"

    async def disconnect(self):
        if self._client and self._client.is_connected:
            await self._client.disconnect()
        self._client = None
        self._write_char = None

    async def _find_write_char(self):
        for service in self._client.services:
            for char in service.characteristics:
                if char.uuid.lower() in WRITE_UUIDS:
                    try:
                        test = make_command(CMD_GET_INFO, int_bytes(0))
                        await self._client.write_gatt_char(char, test)
                        self._write_char = char
                        return
                    except Exception:
                        continue
        # Fallback: first writable characteristic
        for service in self._client.services:
            for char in service.characteristics:
                if "write" in char.properties or "write-without-response" in char.properties:
                    self._write_char = char
                    return
        raise RuntimeError("No writable BLE characteristic found")

    # -- low-level send with buffering --

    async def _flush(self):
        if self._buf_len == 0:
            return
        await self._client.write_gatt_char(self._write_char, bytes(self._buf[: self._buf_len]))
        self._buf_len = 0
        await asyncio.sleep(0.02)

    async def _send(self, data: bytes):
        if self._buf_len + len(data) > self._mtu:
            await self._flush()
        self._buf[self._buf_len : self._buf_len + len(data)] = data
        self._buf_len += len(data)

    # -- printer commands --

    async def _prepare(self, speed: int = 35, energy: int = 8000):
        await self._flush()
        await self._send(make_command(CMD_GET_STATE, int_bytes(0)))
        # prepare_camera
        await self._send(bytes([0x51, 0x78, CMD_PREPARE_CAM, 0x00, 0x01, 0x02, 0x01, 0x2D, 0xFF]))
        await self._send(make_command(CMD_SET_DPI, int_bytes(50)))
        await self._send(make_command(CMD_SPEED, int_bytes(speed)))
        await self._send(make_command(CMD_ENERGY, int_bytes(energy, 2)))
        await self._send(make_command(CMD_APPLY_ENERGY, int_bytes(1)))
        await self._send(make_command(CMD_UPDATE, int_bytes(0)))
        # start lattice
        lattice_start = bytes([0xAA, 0x55, 0x17, 0x38, 0x44, 0x5F, 0x5F, 0x5F, 0x44, 0x38, 0x2C])
        await self._send(make_command(CMD_LATTICE, lattice_start))
        await self._flush()

    async def _finish(self, feed: int = 50):
        await self._flush()
        lattice_end = bytes([0xAA, 0x55, 0x17, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x17])
        await self._send(make_command(CMD_LATTICE, lattice_end))
        await self._send(make_command(CMD_SPEED, int_bytes(8)))
        await self._send(make_command(CMD_FEED, int_bytes(feed, 2)))
        await self._send(make_command(CMD_GET_STATE, int_bytes(0)))
        await self._flush()

    # -- image helpers --

    @staticmethod
    def _image_to_rows(img: Image.Image) -> list[bytes]:
        """Convert a Pillow image to 1-bit rows suitable for the printer."""
        # Ensure correct width
        if img.width != PAPER_WIDTH:
            ratio = PAPER_WIDTH / img.width
            img = img.resize((PAPER_WIDTH, int(img.height * ratio)))

        # Convert to 1-bit (dithered by Pillow)
        bw = img.convert("1")
        pixels = bw.load()
        rows = []
        for y in range(bw.height):
            row = bytearray(PAPER_WIDTH // 8)
            for x in range(PAPER_WIDTH):
                if pixels[x, y] == 0:  # black pixel
                    row[x // 8] |= 1 << (x % 8)
            rows.append(bytes(row))
        return rows

    @staticmethod
    def render_text(
        text: str,
        font_size: int = 24,
        align: str = "left",
        bold: bool = False,
    ) -> Image.Image:
        """Render text string to a Pillow image at PAPER_WIDTH."""
        # Try macOS fonts first, then common Linux paths, then default
        font = None
        candidates = [
            "/System/Library/Fonts/Helvetica.ttc",
            "/System/Library/Fonts/SFNSMono.ttf",
            "/System/Library/Fonts/Monaco.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold:
            candidates = [
                "/System/Library/Fonts/Helvetica.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ] + candidates
        for path in candidates:
            try:
                font = ImageFont.truetype(path, font_size)
                break
            except (OSError, IOError):
                continue
        if font is None:
            font = ImageFont.load_default()

        margin = 10
        lines = text.split("\n")

        # Measure lines
        tmp = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        line_sizes = []
        for line in lines:
            bbox = tmp.textbbox((0, 0), line or " ", font=font)
            line_sizes.append((bbox[2] - bbox[0], bbox[3] - bbox[1]))

        line_spacing = max(font_size // 4, 4)
        total_h = sum(h for _, h in line_sizes) + (len(lines) - 1) * line_spacing + 2 * margin

        img = Image.new("RGB", (PAPER_WIDTH, total_h), "white")
        draw = ImageDraw.Draw(img)

        y = margin
        for i, line in enumerate(lines):
            w, h = line_sizes[i]
            if align == "center":
                x = (PAPER_WIDTH - w) // 2
            elif align == "right":
                x = PAPER_WIDTH - margin - w
            else:
                x = margin
            draw.text((x, y), line, fill="black", font=font)
            y += h + line_spacing

        return img

    # -- public print methods --

    async def print_image(self, img: Image.Image, speed: int = 35, energy: int = 8000, feed: int = 50):
        if not self.connected:
            raise RuntimeError("Printer not connected")
        rows = self._image_to_rows(img)
        await self._prepare(speed, energy)
        for row in rows:
            await self._send(make_command(CMD_BITMAP, row))
        await self._finish(feed)

    async def print_text(
        self,
        text: str,
        font_size: int = 24,
        align: str = "left",
        bold: bool = False,
        speed: int = 35,
        energy: int = 8000,
    ):
        img = self.render_text(text, font_size, align, bold)
        await self.print_image(img, speed, energy)

    async def print_image_file(self, path: str, speed: int = 35, energy: int = 8000):
        img = Image.open(path)
        # Flatten transparency
        if img.mode in ("RGBA", "LA") or "transparency" in img.info:
            bg = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "RGBA":
                bg.paste(img, mask=img.split()[-1])
            else:
                bg.paste(img)
            img = bg
        await self.print_image(img, speed, energy)
