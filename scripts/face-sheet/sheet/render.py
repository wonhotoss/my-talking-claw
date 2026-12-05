"""Print the sheets: blank.pdf for drawing, example.pdf with today's face filled in.

    uv run python -m sheet.render out/

Print at 100% (actual size) if the printer dialog offers it. Scaling to fit
does no harm - the extractor measures the page from its corner markers - but
the parts would then be drawn a little smaller than the regions promise.
"""

import sys
from pathlib import Path

import cv2
import pymupdf

from sheet import current_face, layout
from sheet.layout import face_point, mm_rect


points_per_mm = 72 / 25.4
border_rgb = (0.55, 0.55, 0.55)
hint_rgb = (0.45, 0.45, 0.45)
font = "sheet_font"
# Any Korean TrueType font will do; the first one found is embedded. The
# built-in CJK font of PyMuPDF spaces Hangul too widely to read comfortably.
font_candidates = (
    Path("C:/Windows/Fonts/malgunbd.ttf"),
    Path("C:/Windows/Fonts/malgun.ttf"),
    Path("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf"),
    Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf"),
    Path("/System/Library/Fonts/AppleSDGothicNeo.ttc"),
)


def font_file() -> Path:
    found = [candidate for candidate in font_candidates if candidate.exists()]

    if not found:
        raise FileNotFoundError(f"no Korean font; add one to font_candidates: {[str(path) for path in font_candidates]}")

    return found[0]


def pt(value_mm: float) -> float:
    return value_mm * points_per_mm


def pt_rect(rect: mm_rect) -> pymupdf.Rect:
    return pymupdf.Rect(pt(rect.left), pt(rect.top), pt(rect.right), pt(rect.bottom))


def draw_marker(target: pymupdf.Page, rect: mm_rect, marker: int) -> None:
    """Vector modules from the ArUco bit matrix: crisp at any printer resolution."""
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, layout.marker_dictionary))
    # One pixel per module: the 4x4 code plus its one-module black frame.
    modules = cv2.aruco.generateImageMarker(dictionary, marker, 6)
    module_mm = rect.width / modules.shape[0]
    shape = target.new_shape()

    for row, column in zip(*(modules == 0).nonzero()):
        shape.draw_rect(pt_rect(mm_rect(rect.left + column * module_mm, rect.top + row * module_mm, module_mm, module_mm)))

    # A hairline in the fill colour closes the seams between adjacent modules.
    shape.finish(color=(0, 0, 0), fill=(0, 0, 0), width=0.3)
    shape.commit()


def line(shape: pymupdf.Shape, start: tuple[float, float], end: tuple[float, float]) -> None:
    shape.draw_line(pymupdf.Point(pt(start[0]), pt(start[1])), pymupdf.Point(pt(end[0]), pt(end[1])))


def draw_face_frame(target: pymupdf.Page) -> None:
    """The face's border with centre ticks outside it: the base is cut inside the border."""
    rect = layout.frame_rect()
    center_x = rect.left + rect.width / 2
    center_y = rect.top + rect.height / 2
    tick = layout.tick_length_mm
    shape = target.new_shape()
    shape.draw_rect(pt_rect(rect))
    line(shape, (center_x, rect.top - tick), (center_x, rect.top))
    line(shape, (center_x, rect.bottom), (center_x, rect.bottom + tick))
    line(shape, (rect.left - tick, center_y), (rect.left, center_y))
    line(shape, (rect.right, center_y), (rect.right + tick, center_y))
    shape.finish(color=border_rgb, width=pt(0.4))
    shape.commit()


# The part regions inside the face: every one dotted faintly, so the child
# keeps each part where it goes on every page; the ones this page takes in
# longer, darker dashes. The extractor paints these lines out again.
untaken_guide = {"color": (0.72, 0.72, 0.72), "width": 0.3, "dashes_mm": (0.8, 1.8)}
taken_guide = {"color": (0.4, 0.4, 0.4), "width": 0.45, "dashes_mm": (3.0, 2.0)}


def draw_region_guides(target: pymupdf.Page, sheet_page: layout.page) -> None:
    taken = {taken_cell.region.name for taken_cell in sheet_page.cells}

    for where in layout.part_regions:
        style = taken_guide if where.name in taken else untaken_guide
        on, off = style["dashes_mm"]
        shape = target.new_shape()
        shape.draw_rect(pt_rect(layout.region_rect(where)))
        shape.finish(color=style["color"], width=pt(style["width"]), dashes=f"[{pt(on):.2f} {pt(off):.2f}] 0")
        shape.commit()


def to_point(point: face_point) -> pymupdf.Point:
    x, y = layout.face_to_page(point)

    return pymupdf.Point(pt(x), pt(y))


def units_to_pt(units: float) -> float:
    return pt(units * layout.mm_per_unit)


def draw_eyes(target: pymupdf.Page, ry: float) -> None:
    shape = target.new_shape()

    for center in current_face.eye_centers:
        corner_a = to_point(face_point(center.x - current_face.eye_rx, center.y - ry))
        corner_b = to_point(face_point(center.x + current_face.eye_rx, center.y + ry))
        shape.draw_oval(pymupdf.Rect(corner_a, corner_b))

    shape.finish(color=current_face.ink_rgb, fill=current_face.ink_rgb, width=0)
    shape.commit()


def draw_brows(target: pymupdf.Page) -> None:
    # closePath would turn each line into a closed subpath, which has no caps.
    shape = target.new_shape()

    for start, end in current_face.brow_lines:
        shape.draw_line(to_point(start), to_point(end))

    shape.finish(
        color=current_face.ink_rgb,
        width=units_to_pt(current_face.brow_stroke_units),
        lineCap=1,
        closePath=False,
    )
    shape.commit()


def draw_mouth(target: pymupdf.Page, shapes: current_face.face_shapes, shape_key: str) -> None:
    mouth = shapes.visemes[shape_key] if shape_key in shapes.visemes else shapes.moods[shape_key]
    shape = target.new_shape()

    for curve in current_face.mouth_curves(shapes, mouth):
        shape.draw_bezier(*(to_point(point) for point in curve))

    shape.finish(
        color=current_face.ink_rgb,
        fill=current_face.ink_rgb,
        width=units_to_pt(current_face.mouth_stroke_units),
        lineCap=1,
        lineJoin=1,
        closePath=True,
    )
    shape.commit()


def draw_cheeks(target: pymupdf.Page) -> None:
    shape = target.new_shape()

    for center in current_face.cheek_centers:
        shape.draw_circle(to_point(center), units_to_pt(current_face.cheek_radius))

    shape.finish(color=None, fill=current_face.cheek_rgb(), width=0)
    shape.commit()


eye_ry = {
    "eyes_open": current_face.eye_ry_open,
    "eyes_half": current_face.eye_ry_half,
    "eyes_closed": current_face.eye_ry_closed,
}


def draw_example(target: pymupdf.Page, sheet_page: layout.page, shapes: current_face.face_shapes) -> None:
    """Today's face as this page asks for it, whole."""
    draw_cheeks(target)
    draw_brows(target)
    draw_eyes(target, eye_ry[sheet_page.example_eyes])
    draw_mouth(target, shapes, sheet_page.example_mouth)


def render(example: bool) -> pymupdf.Document:
    document = pymupdf.open()
    font_path = font_file()
    shapes = current_face.load_face_shapes()
    marker_inner = layout.margin_mm + layout.marker_size_mm + 4
    text_width = layout.page_width_mm - 2 * marker_inner

    for page_index, sheet_page in enumerate(layout.pages):
        target = document.new_page(width=pt(layout.page_width_mm), height=pt(layout.page_height_mm))
        target.insert_font(fontname=font, fontfile=str(font_path))

        for corner, rect in enumerate(layout.marker_rects()):
            draw_marker(target, rect, layout.marker_id(page_index, corner))

        title = f"{sheet_page.title}  (예시: 지금 얼굴)" if example else sheet_page.title
        target.insert_textbox(
            pt_rect(mm_rect(marker_inner, layout.margin_mm, text_width, 9)), title, fontname=font, fontsize=16, align=1
        )
        target.insert_textbox(
            pt_rect(mm_rect(marker_inner, layout.margin_mm + 10, text_width, 16)),
            f"{sheet_page.description}\n가져가는 칸: {layout.taken_labels(sheet_page)}",
            fontname=font,
            fontsize=11,
            align=1,
        )

        footer = mm_rect(
            marker_inner,
            layout.page_height_mm - layout.margin_mm - layout.marker_size_mm + 2,
            text_width,
            12,
        )
        target.insert_textbox(
            pt_rect(footer),
            f"{layout.page_hint}\n{page_index + 1} / {len(layout.pages)}",
            fontname=font,
            fontsize=9,
            color=hint_rgb,
            align=1,
        )

        draw_face_frame(target)
        draw_region_guides(target, sheet_page)

        if example:
            draw_example(target, sheet_page, shapes)

    return document


def main(arguments: list[str]) -> None:
    if len(arguments) != 1:
        raise SystemExit("usage: python -m sheet.render <out_dir>")

    out_dir = Path(arguments[0])
    out_dir.mkdir(parents=True, exist_ok=True)

    for name, example in (("blank.pdf", False), ("example.pdf", True)):
        document = render(example)
        # Only the glyphs used, not the whole Korean font on every page (12 MB -> well under 1 MB).
        document.subset_fonts()
        document.save(out_dir / name, garbage=4, deflate=True)
        print(f"wrote {out_dir / name}")


if __name__ == "__main__":
    main(sys.argv[1:])
