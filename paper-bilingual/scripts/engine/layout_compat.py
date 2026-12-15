"""Keep an upstream overlap adjustment from collapsing a text paragraph."""

from copy import copy


def safe_typesetter(base, events):
    class SafeTypesetting(base):
        def render_page(self, page):
            self._original_boxes = {
                id(paragraph): copy(paragraph.box)
                for paragraph in page.pdf_paragraph
                if paragraph.box
            }
            return super().render_page(page)

        def render_paragraph(self, paragraph, page, fonts):
            old = self._original_boxes.get(id(paragraph))
            box = paragraph.box
            size = getattr(paragraph.pdf_style, "font_size", 0) or 0
            if (
                old
                and box
                and size > 0
                and old.y2 - old.y >= size
                and box.y2 - box.y < min(size * 0.8, (old.y2 - old.y) * 0.2)
            ):
                paragraph.box = copy(old)
                events.append(
                    {
                        "page": page.page_number + 1,
                        "reason": "restored source paragraph area after upstream overlap adjustment",
                        "original_height": old.y2 - old.y,
                        "collapsed_height": box.y2 - box.y,
                    }
                )
            return super().render_paragraph(paragraph, page, fonts)

    return SafeTypesetting
