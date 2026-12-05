"""Print -> photograph -> extract, with the photograph simulated.

The example sheet is today's face drawn in the cells, so cutting it back out
must give parts that sit where today's face parts sit - and the blank sheet
must give none. The simulated photo is tilted, unevenly lit, slightly blurred
and noisy, and the page lies on a table, so the markers, the lighting model
and the speck filter all have to do their job.
"""

import numpy as np
import pymupdf
import pytest

from sheet import current_face, extract, layout, render


photo_pixels_per_mm = 9.0


def page_image(document: pymupdf.Document, page_index: int) -> np.ndarray:
    pixmap = document[page_index].get_pixmap(dpi=round(photo_pixels_per_mm * 25.4))
    rgb = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width, pixmap.n)

    return rgb[..., 2::-1].copy()


def photograph(page: np.ndarray, seed: int) -> np.ndarray:
    """The page on a wooden-ish table, seen from an angle under a lamp."""
    import cv2

    random = np.random.default_rng(seed)
    height, width = page.shape[:2]
    out_width, out_height = round(width * 1.3), round(height * 1.2)
    source = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    target = np.float32(
        [
            [out_width * 0.12, out_height * 0.06],
            [out_width * 0.86, out_height * 0.09],
            [out_width * 0.93, out_height * 0.95],
            [out_width * 0.06, out_height * 0.91],
        ]
    )
    homography = cv2.getPerspectiveTransform(source, target)
    table = np.full((out_height, out_width, 3), (60, 90, 130), dtype=np.uint8)
    photo = cv2.warpPerspective(page, homography, (out_width, out_height), dst=table, borderMode=cv2.BORDER_TRANSPARENT)

    grid_y, grid_x = np.mgrid[0:out_height, 0:out_width]
    light = 0.62 + 0.38 * (grid_x / out_width) * (0.6 + 0.4 * grid_y / out_height)
    warm = np.array([0.88, 0.97, 1.0])
    lit = photo.astype(np.float64) * light[..., None] * warm
    noisy = lit + random.normal(0, 3.0, lit.shape)

    return cv2.GaussianBlur(np.clip(noisy, 0, 255).astype(np.uint8), (3, 3), 0)


def extracted(example: bool) -> dict[str, tuple[extract.part, np.ndarray]]:
    document = render.render(example)

    return {
        found.key: (found, image)
        for page_index in range(len(layout.pages))
        for photo in [photograph(page_image(document, page_index), page_index)]
        for page_seen, homography in extract.detect_pages(photo).items()
        for found, image in extract.extract_page(photo, homography, page_seen)
    }


@pytest.fixture(scope="module")
def example_parts() -> dict[str, tuple[extract.part, np.ndarray]]:
    return extracted(True)


def test_every_page_is_found_by_its_markers() -> None:
    document = render.render(False)

    for page_index in range(len(layout.pages)):
        photo = photograph(page_image(document, page_index), page_index)
        assert list(extract.detect_pages(photo)) == [page_index]


def test_blank_sheet_gives_no_parts() -> None:
    assert extracted(False) == {}


def test_example_sheet_gives_every_part(example_parts) -> None:
    cell_keys = {placed.cell.key for placed in layout.placed_cells()}
    expected = (cell_keys - {"brows"}) | {"brows_left", "brows_right"}

    assert set(example_parts) == expected


def assert_box_near(box: layout.face_box, left: float, top: float, right: float, bottom: float) -> None:
    # The stroke's soft edge and the trim padding add up to ~1.5 units.
    tolerance = 2.5
    assert box.left == pytest.approx(left, abs=tolerance)
    assert box.top == pytest.approx(top, abs=tolerance)
    assert box.left + box.width == pytest.approx(right, abs=tolerance)
    assert box.top + box.height == pytest.approx(bottom, abs=tolerance)


def test_open_eyes_land_where_the_app_draws_them(example_parts) -> None:
    box = example_parts["eyes_open"][0].box
    left_eye, right_eye = current_face.eye_centers
    rx, ry = current_face.eye_rx, current_face.eye_ry_open

    assert_box_near(box, left_eye.x - rx, left_eye.y - ry, right_eye.x + rx, right_eye.y + ry)


def test_brows_are_split_into_their_own_halves(example_parts) -> None:
    half_stroke = current_face.brow_stroke_units / 2
    (left_start, left_end), (right_start, right_end) = current_face.brow_lines

    assert_box_near(
        example_parts["brows_left"][0].box,
        left_start.x - half_stroke,
        left_end.y - half_stroke,
        left_end.x + half_stroke,
        left_start.y + half_stroke,
    )
    assert_box_near(
        example_parts["brows_right"][0].box,
        right_start.x - half_stroke,
        right_start.y - half_stroke,
        right_end.x + half_stroke,
        right_end.y + half_stroke,
    )


def test_ink_keeps_its_colour_and_paper_turns_clear(example_parts) -> None:
    _, image = example_parts["eyes_open"]
    solid = image[..., 3] == 255
    ink_bgr = np.array(current_face.ink_rgb[::-1]) * 255

    assert (image[..., 3] == 0).any()
    # The photo's lamp is warm and uneven; the paper model divides both out.
    assert np.abs(image[solid][:, :3].mean(axis=0) - ink_bgr).max() < 25


def test_a_bowed_cell_border_is_not_taken_for_drawing() -> None:
    """The first real photos bent the printed border into the cut: one side on
    page 1, two sides joined at a corner (an L) on page 2."""
    import cv2

    rect = layout.mm_rect(10, 10, 80, 60)
    page = np.full((extract.page_pixels(100), extract.page_pixels(100), 3), 235, dtype=np.uint8)
    paper = np.full(page.shape, 235.0)
    right = extract.page_pixels(rect.right - 1)
    bottom = extract.page_pixels(rect.bottom - 1)
    cv2.line(page, (right, extract.page_pixels(rect.top)), (right, bottom), (90, 90, 90), 4)
    cv2.line(page, (extract.page_pixels(rect.left), bottom), (right, bottom), (90, 90, 90), 4)
    # A drawing that reaches the edge stays.
    cv2.circle(page, (extract.page_pixels(rect.left + 6), extract.page_pixels(40)), extract.page_pixels(8), (40, 40, 200), -1)

    _, alpha = extract.ink_layers(page, paper, rect, extract.edge_band(extract.crop_shape(rect)))
    band = extract.page_pixels(2)

    assert alpha[:, -band:].max() == 0
    assert alpha[-band:, :].max() == 0
    assert alpha[:, : extract.page_pixels(4)].max() == 1


def test_colored_in_eyes_keep_only_their_outline(example_parts) -> None:
    _, image = example_parts["eyes_open"]
    found = example_parts["eyes_open"][0].box
    center = current_face.eye_centers[0]
    x = round((center.x - found.left) * extract.pixels_per_unit)
    y = round((center.y - found.top) * extract.pixels_per_unit)

    assert image[y, x, 3] == 0
    assert (image[..., 3] == 255).any()


def faint_fill_page(tint_bgr: tuple[int, int, int]) -> tuple[np.ndarray, np.ndarray, layout.mm_rect]:
    """A pencil ring around a lightly colored-in inside, on a lightly noisy paper."""
    import cv2

    rect = layout.mm_rect(10, 10, 60, 50)
    random = np.random.default_rng(3)
    page = np.full((extract.page_pixels(80), extract.page_pixels(80), 3), 235.0)
    page += random.normal(0, 4, page.shape)
    center = (extract.page_pixels(40), extract.page_pixels(35))
    axes = (extract.page_pixels(15), extract.page_pixels(10))
    inside = np.zeros(page.shape[:2], np.uint8)
    cv2.ellipse(inside, center, axes, 0, 0, 360, 1, -1)
    page[inside == 1] = page[inside == 1] * np.array(tint_bgr) / 235
    cv2.ellipse(page, center, axes, 0, 0, 360, (70, 70, 70), 8)

    return np.clip(page, 0, 255).astype(np.uint8), np.full(page.shape, 235.0), rect


def test_a_lightly_colored_in_mouth_is_filled_with_its_tint() -> None:
    # Light pink pencil: green loses ~7%, red and blue ~5%, no pixel past the ink threshold.
    page, paper, rect = faint_fill_page((224, 218, 223))
    color, alpha = extract.ink_layers(page, paper, rect, np.zeros(extract.crop_shape(rect), dtype=bool))
    y, x = extract.page_pixels(35 - rect.top), extract.page_pixels(40 - rect.left)

    assert alpha[y, x] == pytest.approx(1, abs=0.01)
    # Pink: green is the channel it absorbs most, so it stays lowest.
    assert color[y, x, 1] < color[y, x, 0] and color[y, x, 1] < color[y, x, 2]


def test_an_empty_ring_stays_hollow() -> None:
    page, paper, rect = faint_fill_page((235, 235, 235))
    _, alpha = extract.ink_layers(page, paper, rect, np.zeros(extract.crop_shape(rect), dtype=bool))
    y, x = extract.page_pixels(35 - rect.top), extract.page_pixels(40 - rect.left)

    assert alpha[y, x] == 0


def test_a_patchily_colored_in_strawberry_is_filled_by_colour_group() -> None:
    """The first set's hairpin: a black outline open at the top where green
    leaves sit, the body hatched in light pink with paper showing through,
    dark brown seeds of nearly the body's hue."""
    import cv2

    rect = layout.mm_rect(10, 10, 60, 50)
    random = np.random.default_rng(5)
    page = np.full((extract.page_pixels(80), extract.page_pixels(80), 3), 235.0)
    center = (extract.page_pixels(40), extract.page_pixels(38))
    axes = (extract.page_pixels(9), extract.page_pixels(12))
    body = np.zeros(page.shape[:2], np.uint8)
    cv2.ellipse(body, center, axes, 0, 0, 360, 1, -1)
    hatched = (body == 1) & (random.random(body.shape) < 0.55)
    page[hatched] = (175, 140, 215)
    seed = (extract.page_pixels(37), extract.page_pixels(40))
    cv2.circle(page, seed, extract.page_pixels(1.2), (40, 75, 120), -1)
    # The outline runs round the bottom only; the leaves close the top.
    cv2.ellipse(page, center, axes, 0, -10, 190, (70, 70, 70), 7)
    leaves = np.array([[29, 37], [51, 37], [47, 24], [40, 30], [33, 24]]) * extract.pixels_per_mm
    cv2.fillPoly(page, [leaves.astype(np.int32)], (70, 190, 120))
    page = np.clip(page + random.normal(0, 3, page.shape), 0, 255).astype(np.uint8)

    color, alpha = extract.ink_layers(page, np.full(page.shape, 235.0), rect, np.zeros(extract.crop_shape(rect), dtype=bool))

    def at(x_mm: float, y_mm: float) -> np.ndarray:
        return color[extract.page_pixels(y_mm - rect.top), extract.page_pixels(x_mm - rect.left)]

    inside_body = (body == 1)[extract.page_pixels(rect.top) : extract.page_pixels(rect.bottom), extract.page_pixels(rect.left) : extract.page_pixels(rect.right)]
    body_alpha = alpha[cv2.erode(inside_body.astype(np.uint8), np.ones((15, 15), np.uint8)) == 1]
    pink, seed_color, leaf = at(44, 44), at(37, 40), at(40, 33)

    # Solid where the pencil left paper showing, and one colour throughout.
    assert body_alpha.min() > 0.99
    assert np.abs(at(36, 46) - pink).max() < 0.02
    # Pink-red body: red channel highest. Seeds darker than the body. Leaves green.
    assert pink[2] > pink[1] and pink[2] > pink[0]
    assert seed_color.max() < pink.max() - 0.2
    assert leaf[1] > leaf[2] and leaf[1] > leaf[0]


def test_a_shift_moves_only_the_parts_it_names() -> None:
    mouth = extract.part("mouth_a", "mouth_a.png", layout.face_box(180, 250, 40, 30))
    eyes = extract.part("eyes_open", "eyes_open.png", layout.face_box(150, 140, 100, 30))
    up = [extract.parse_shift("mouth_:0,-20")]

    assert extract.shifted(mouth, up).box == layout.face_box(180, 230, 40, 30)
    assert extract.shifted(eyes, up).box == eyes.box


def bgr_hue(color: np.ndarray) -> float:
    import cv2

    return float(cv2.cvtColor(color.reshape(1, 1, 3).astype(np.float32), cv2.COLOR_BGR2HSV)[0, 0, 0])


def test_black_ink_glows_in_the_face_ink_colour() -> None:
    black_and_grey = np.array([[[0.1, 0.1, 0.1], [0.45, 0.43, 0.44]]])

    assert np.allclose(extract.glow(black_and_grey), extract.glow_bgr, atol=1e-6)


def test_coloured_ink_keeps_its_hue_and_is_lifted() -> None:
    # Dark brown, deep red, navy: each must stay itself, only brighter.
    inks = np.array([[[0.12, 0.25, 0.42], [0.10, 0.10, 0.70], [0.45, 0.15, 0.10]]])
    glowing = extract.glow(inks)

    for before, after in zip(inks[0], glowing[0]):
        assert after.max() == pytest.approx(extract.glow_min_value, abs=1e-3)
        assert bgr_hue(after) == pytest.approx(bgr_hue(before), abs=1.0)


def test_the_base_is_the_face_without_its_parts(example_parts) -> None:
    """Page 1 of the example draws the whole face; the base keeps only the cheeks."""
    radius = current_face.cheek_radius
    left_cheek, right_cheek = current_face.cheek_centers

    assert_box_near(
        example_parts["base"][0].box,
        left_cheek.x - radius,
        left_cheek.y - radius,
        right_cheek.x + radius,
        right_cheek.y + radius,
    )


def test_a_version_1_sheet_is_not_read_as_this_one() -> None:
    assert layout.page_of_marker(3) is None
    assert layout.page_of_marker(layout.marker_id(0, 0)) == (0, 0)
    assert layout.page_of_marker(layout.marker_id(len(layout.pages), 0)) is None


def test_each_stroke_goes_whole_to_the_region_holding_most_of_it() -> None:
    """A head outline crosses the brow and mouth regions but is the base's; a
    mouth drawn a little past its dotted line is still all mouth."""
    import cv2

    cut = extract.face_cut()
    alpha = np.zeros(extract.crop_shape(cut))

    def at(point: layout.face_point) -> tuple[int, int]:
        x, y = layout.face_to_page(point)
        return extract.page_pixels(x) - extract.page_pixels(cut.left), extract.page_pixels(y) - extract.page_pixels(cut.top)

    def units(value: float) -> int:
        return round(value * extract.pixels_per_unit)

    cv2.ellipse(alpha, at(layout.face_point(200, 195)), (units(140), units(125)), 0, 0, 360, 1.0, units(4))
    mouth = layout.mouth_region.face_area
    # Wider than the mouth region by 10 units on each side.
    cv2.ellipse(alpha, at(layout.face_point(200, 268)), (units(mouth.width / 2 + 10), units(20)), 0, 0, 360, 1.0, -1)

    owners = extract.stroke_owners(alpha, cut)
    mouth_owner = layout.part_regions.index(layout.mouth_region) + 1

    # The outline where it runs through the brow region, and the bottom of it inside the mouth region.
    assert owners[at(layout.face_point(200, 70))[::-1]] == 0
    assert owners[at(layout.face_point(200, 318))[::-1]] == 0
    # The mouth's tips outside its region.
    assert owners[at(layout.face_point(mouth.left - 5, 268))[::-1]] == mouth_owner


def test_only_a_colourless_blob_is_hollowed_not_a_ring_or_a_pupil() -> None:
    import cv2

    size = extract.page_pixels(40)
    alpha = np.zeros((size, size))
    color = np.zeros((size, size, 3)) + extract.glow_bgr
    blob, ring, pupil = (100, 200), (300, 200), (200, 300)
    cv2.circle(alpha, blob, 60, 1.0, -1)
    cv2.circle(alpha, ring, 60, 1.0, 30)
    cv2.circle(alpha, pupil, 60, 1.0, -1)
    cv2.circle(color, pupil, 60, (0.9, 0.4, 0.1), -1)

    outlined = extract.outlined(alpha, color)

    assert outlined[blob[1], blob[0]] == 0
    assert outlined[blob[1], blob[0] - 58] > 0.9
    assert outlined[ring[1], ring[0] - 45] > 0.9
    assert outlined[pupil[1], pupil[0]] == 1
