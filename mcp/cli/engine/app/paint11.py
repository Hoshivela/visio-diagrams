"""Private Windows prototype. Measure real OS font bytes and perform a non-lossy RGBA round trip."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from struct import unpack_from

SAMPLES = ("统一身份认证管理服务", "设备交接", "CPU 85%｜告警 A-07")
HEADINGS = ("常规  /  400", "粗体  /  700")
PX = 43


def _check(ok, code):
    if not ok:
        raise RuntimeError(code)


def _glyphs(data, weight, text):
    """Read TTC face 0. Prefer the Windows Unicode full repertoire, then BMP."""
    def u16(offset):
        return unpack_from(">H", data, offset)[0]

    def u32(offset):
        return unpack_from(">I", data, offset)[0]

    _check(data[:4] == b"ttcf" and u32(8) >= 1, "FONT_TTC_INVALID")
    face = u32(12)
    tables = {}
    for i in range(u16(face + 4)):
        key, _, at, length = unpack_from(">4sIII", data, face + 12 + i * 16)
        _check(at + length <= len(data), "FONT_TABLE_TRUNCATED")
        tables[key] = at
    _check(u16(tables[b"OS/2"] + 4) == weight, "FONT_WEIGHT_MISMATCH")
    count = u16(tables[b"maxp"] + 4)
    cmap = tables[b"cmap"]
    supported = {}
    for i in range(u16(cmap + 2)):
        platform, encoding, rel = unpack_from(">HHI", data, cmap + 4 + i * 8)
        supported[platform, encoding, u16(cmap + rel)] = cmap + rel
    key = next((k for k in ((3, 10, 12), (3, 1, 4), (0, 4, 12), (0, 3, 4)) if k in supported), None)
    _check(key, "FONT_UNICODE_CMAP_UNAVAILABLE")
    base = supported[key]

    def glyph(cp):
        if key[2] == 12:
            for i in range(u32(base + 12)):
                first, last, gid = unpack_from(">III", data, base + 16 + i * 12)
                if first <= cp <= last:
                    return gid + cp - first
        else:
            n = u16(base + 6) // 2
            for i in range(n):
                end = base + 14 + i * 2
                start = end + 2 * n + 2
                first = u16(start)
                if first <= cp <= u16(end):
                    delta = u16(start + 2 * n)
                    r = start + 4 * n
                    off = u16(r)
                    if not off:
                        return (cp + delta) & 65535
                    gid = u16(r + off + 2 * (cp - first))
                    return (gid + delta) & 65535 if gid else 0
        return 0

    glyphs = {}
    for cp in sorted(set(map(ord, text))):
        gid = glyph(cp)
        _check(0 < gid < count, f"FONT_GLYPH_MISSING U+{cp:04X}")
        glyphs[f"U+{cp:04X}"] = gid
    return {"platform": key[0], "encoding": key[1], "format": key[2],
            "num_glyphs": count, "glyphs": glyphs}


def measure(directory, bad_font=False):
    """Write a new sample.png inside the caller's new output directory."""
    import PIL
    from PIL import Image, ImageDraw, ImageFont, features

    _check(PIL.__version__ == "12.2.0", "PIL_VERSION")
    ft = features.version("freetype2")
    _check(ft, "FREETYPE_UNAVAILABLE")
    root = Path(os.environ["SystemRoot"]).resolve() / "Fonts"
    _check(root.is_absolute(), "FONT_ROOT")
    image = Image.new("RGBA", (1320, 468), (221, 235, 241, 168))
    draw = ImageDraw.Draw(image)
    faces = {}
    for col, (kind, weight, filename) in enumerate((("regular", 400, "msyh.ttc"),
                                                     ("bold", 700, "msyhbd.ttc"))):
        if bad_font:
            filename = "__I11_nonexistent_test_face__.ttc"
        path = root / filename
        _check(path.is_file() and path.resolve().parent == root, "FONT_MISSING " + filename)
        data = path.read_bytes()
        charset = "".join(SAMPLES) + HEADINGS[col]
        cmap = _glyphs(data, weight, charset)
        font = ImageFont.truetype(BytesIO(data), PX, index=0, layout_engine=ImageFont.Layout.BASIC)
        title = ImageFont.truetype(BytesIO(data), 28, index=0, layout_engine=ImageFont.Layout.BASIC)
        family, style = font.getname()
        _check(family == "Microsoft YaHei" and style.lower() == kind, "FONT_IDENTITY")
        # A cmap entry is required even for a blank space. For non-spaces check
        # that the selected FreeType face actually produces a glyph mask too.
        ink = {}
        for char in sorted(set(charset)):
            if not char.isspace():
                mask = font.getmask(char, mode="L")
                box = mask.getbbox()
                _check(box, f"FONT_NO_INK U+{ord(char):04X}")
                ink[f"U+{ord(char):04X}"] = list(box)
        x = 18 + col * 650
        draw.rounded_rectangle((x, 18, x+633, 450), 18, fill="#ffffff")
        draw.rounded_rectangle((x+28, 46, x+35, 76), 3, fill="#007968")
        draw.text((x+52, 60), HEADINGS[col], font=title, anchor="lm", fill="#00695e")
        metrics = []
        for row, line in enumerate(SAMPLES):
            y = 109 + row * 110
            draw.line((x+30, y, x+603, y), fill="#dbe4e8", width=2)
            left, top, right, bottom = font.getbbox(line, anchor="ls")
            advance = font.getlength(line)
            origin = (x+31, y+69)
            rendered = draw.textbbox(origin, line, anchor="ls", font=font)
            _check(x < rendered[0] < rendered[2] < x+633 and y < rendered[1] < rendered[3] < y+110,
                   "FONT_INK_OUTSIDE_CELL")
            draw.text(origin, line, font=font, anchor="ls", fill="#15354a")
            metrics.append({"text": line, "bbox_px": [left, top, right, bottom],
                            "advance_px": advance, "baseline_px": list(origin),
                            "rendered_bbox_px": list(rendered)})
        faces[kind] = dict(file=filename, source="Windows/Fonts/" + filename,
                           family=family, style=style, weight=weight, index=0,
                           bytes=len(data), sha256=sha256(data).hexdigest(),
                           size_px=PX, anchor="ls", measurements=metrics, ink_px=ink,
                           coverage="PASS", sample_codepoints=len(set("".join(SAMPLES))),
                           **cmap)
        del font, title, data
    _check(faces["regular"]["sha256"] != faces["bold"]["sha256"], "FONT_NOT_DISTINCT")
    _check(any(lo != hi for lo, hi in image.getextrema()[:3]), "RGBA_EMPTY")
    # The translucent margin exercises the fourth channel as well as RGB.
    _check(image.getextrema()[3] == (168, 255), "RGBA_ALPHA")
    src = image.tobytes()
    path = Path(directory) / "sample.png"
    with path.open("xb") as f:
        image.save(f, format="PNG")
    encoded = path.read_bytes()
    with Image.open(BytesIO(encoded), formats=["PNG"]) as decoded:
        _check(decoded.size == image.size and decoded.mode == "RGBA" and
               decoded.getbands() == image.getbands(), "PNG_CHANNELS_OR_SIZE")
        dst = decoded.tobytes()
        _check(dst == src, "PNG_PIXEL_MISMATCH")
        png = dict(file=path.name, size=list(decoded.size), mode=decoded.mode,
                   channels=list(decoded.getbands()), bytes=len(encoded),
                   sha256=sha256(encoded).hexdigest(), pixel_sha256=sha256(src).hexdigest(),
                   decoded_sha256=sha256(dst).hexdigest(), nonempty=True, equal=True)
    return dict(status="PASS", samples=list(SAMPLES), faces=faces, pillow=PIL.__version__,
                freetype=ft, png=png)
