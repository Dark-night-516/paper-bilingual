"""Narrow workaround for nameless TrueType subsets with a MacRoman charmap."""

from io import BytesIO


def nameless_macroman_boxes(data, encoding, differences):
    if encoding[0] != "MacRomanEncoding" or differences:
        return None
    import freetype

    face = freetype.Face(BytesIO(data))
    if face.get_format() != b"TrueType" or face.has_glyph_names:
        return None
    maps = [
        mapping for mapping in face.charmaps if mapping.encoding_name == "FT_ENCODING_APPLE_ROMAN"
    ]
    if not maps or not face.units_per_EM:
        return None
    face.set_charmap(maps[0])
    scale = 1000 / face.units_per_EM
    boxes = []
    for code in range(256):
        face.load_glyph(face.get_char_index(code), freetype.FT_LOAD_NO_SCALE)
        outline = face.glyph.outline
        if not outline.contours:
            boxes.append([0, 0, 0, 0])
            continue
        bounds = outline.get_bbox()
        boxes.append(
            [value * scale for value in (bounds.xMin, bounds.yMin, bounds.xMax, bounds.yMax)]
        )
    return boxes


def install_font_compatibility(events):
    from babeldoc.format.pdf.document_il.frontend import il_creater, il_creater_active

    originals = []
    for module in (il_creater, il_creater_active):
        original = module.parse_font_file

        def parse(doc, idx, encoding, differences, fallback=original):
            boxes = nameless_macroman_boxes(doc.xref_stream(idx), encoding, differences)
            if boxes is None:
                return fallback(doc, idx, encoding, differences)
            event = {
                "font_stream_xref": idx,
                "method": "embedded MacRoman cmap; glyph names unavailable",
            }
            if event not in events:
                events.append(event)
            return boxes

        originals.append((module, original))
        module.parse_font_file = parse

    def restore():
        for module, original in originals:
            module.parse_font_file = original

    return restore
