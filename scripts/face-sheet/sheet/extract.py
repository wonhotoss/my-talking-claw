"""Cut the drawn parts out of photos of the sheets.

    uv run python -m sheet.extract photo1.jpg photo2.jpg ... --out parts/ [--shift mouth_:0,-20]

Each photo may show any page (or several) in any order and at an angle; the
corner markers say which page it is and how to flatten it. A later photo of
the same page replaces the earlier one. Out come transparent PNGs, one per
drawn cell - the child's colours kept, black lines turned into the face's
glowing ink so they read on the dark screen - plus parts.json with where each one sits
on the face, and preview.png - the parts assembled into a few faces - to check
the result at a glance.
"""

import argparse
import json
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import cv2
import numpy as np

from sheet import current_face, layout
from sheet.layout import face_box, mm_rect, placed_cell


# Raster resolution of a flattened page. A phone photo of a full A4 page holds
# ~13 px/mm, so 10 loses little, and at 0.6 mm/unit it gives 6 px per face
# unit - ~4x what the kiosk draws (1.6 px/unit).
pixels_per_mm = 10.0
pixels_per_unit = pixels_per_mm * layout.mm_per_unit

# How far from white a pixel must be to count as ink: 1 - its darkest channel
# after the lighting is divided out. Below the low edge it is paper (and its
# grain, and the camera's noise); above the high edge, solid ink.
ink_low = 0.10
ink_high = 0.30
# A drawn cell needs at least this much solid ink; less is an empty cell with
# some speckle.
min_ink_mm2 = 12.0
# Ink blobs smaller than this are dust, not drawing.
min_blob_mm2 = 0.8
# Printed lines inside a cut (see printed_mask): a phone lens and a sheet not
# quite flat bend a long printed border into the cut by a millimetre or two
# (2026-11-29, the first real photos), so the band along the cut's edge is
# this wide. Ink with at least this share of itself on print is print.
border_band_mm = 2.5
printed_share = 0.9
# The printed lines are under 0.5 mm (5 px) wide; a child's marker or pencil
# stroke is wider. Within the print bands, ink no thicker than this (px) is print.
print_thin_px = 7
# Paper samples for the lighting model: a grid over the parts of the page
# where nothing is printed and nothing should be drawn.
paper_sample_step_mm = 4.0
paper_sample_window_px = 9
# See paper_model: refits, how much darker (0..255) than the fit a sample is
# dropped as drawing, and how many must remain.
paper_fit_passes = 3
paper_reject_darker = 25
paper_min_samples = 30
# Keep clear of printed things (borders, ticks, labels, markers) by this much.
paper_clearance_mm = 5.0

# The face lives on a dark screen (styles.css .face_root), where a child's
# black marker would vanish. So colourless ink - black, grey, pencil - becomes
# the face's own glowing ink, and coloured ink keeps its hue but is lifted to
# at least this brightness. Chroma (max - min channel) below the low edge is
# fully colourless; the blend fades out by the high edge.
glow_bgr = np.array(current_face.ink_rgb[::-1])
glow_chroma_low = 0.08
glow_chroma_high = 0.25
glow_min_value = 0.85

# Colour inside a closed outline - a child coloring in a shape drawn in black
# or grey. Colored pencil goes on patchy: part of it clears the ink threshold
# and part does not, so pixel by pixel the inside comes out mottled with holes
# (2026-11-29, the strawberry hairpin of the first set), or - when it is very
# light - not at all (the mouths: ~0.04-0.09 against paper noise up to
# ~0.07). Over the whole enclosed area either is plain, so each enclosed area
# is judged as one:
#   - at least fill_min_coverage of it covered in coloured ink: the ink's hues
#     are grouped (a strawberry: pink body, green leaves, orange seeds), each
#     group becomes one solid colour, and every pixel of the area takes the
#     colour of the group of the coloured ink nearest to it.
#   - else, tinted at least fill_min_strength more than the cell's bare paper:
#     filled solid with that tint, strengthened.
#   - else it stays hollow.
# Only colourless ink encloses: a shape drawn in colour has no outline to
# fill inside. Smaller holes than the minimum are the gaps of a scribble.
fill_min_hole_mm2 = 30.0
# Larger areas are not colored-in shapes but the inside of the head outline
# of a whole-face page (sheet version 2, ~190 cm2): filling that would merge
# the whole face into one stroke. The biggest mouth is ~12 cm2.
fill_max_area_mm2 = 2500.0
# A pupil inside an eye outline covers ~20-30% of it and is a detail, not
# coloring-in; the first set's patchily colored strawberry was well over half.
fill_min_coverage = 0.4
fill_min_strength = 0.03
# Chroma (of the ink as seen, before glow) from which ink counts as coloured.
fill_coloured_chroma = 0.12
# Hue groups: peaks of the ink's hue histogram at least this far apart
# (degrees), each holding at least this share of the area's coloured ink. The
# strawberry's peaks: leaves ~70, seeds ~20, body ~310.
fill_peak_spacing = 30.0
fill_min_group_share = 0.08
# Within a hue group, ink this much darker (HSV value, of the ink as seen)
# than the group's median is a detail of its own - the strawberry's
# orange-brown seeds share their hue with its reddish pencil, but not its
# lightness. A detail group needs at least this much ink.
fill_detail_darker = 0.2
fill_min_detail_mm2 = 1.0
# How the groups' solid colours are chosen: the ink's own hue, at least this
# saturated (colored pencil is pale; pale reads washed out on the dark
# screen), at glow brightness - except detail groups, which stay this much
# darker so seeds still show on the body they were drawn on.
fill_min_saturation = 0.45
fill_detail_value = 0.55
# Coloured ink as faint as this still says which colour the area around it
# is, though it is too faint to count toward coverage.
fill_guide_alpha = 0.12
# Specks of one group inside another smaller than about this (px) are pencil
# grain, not drawing; a majority filter of this size removes them.
fill_speckle_px = 9
# Strength of the strengthened faint tint: its most absorbed channel drops by this.
fill_saturation = 0.55
# A pencil outline rarely closes perfectly; gaps up to this are bridged.
fill_gap_close_px = 7

# Cells whose solid shapes keep only their outline, the inside left to the
# dark screen (user, 2026-11-29: a solidly colored-in eye read as a glowing
# blob). Outline thickness on paper.
outline_prefixes = ("eyes_",)
outline_width_mm = 1.5
# How close to the glow ink a pixel's colour is to count as the colourless
# fill (glow turns black and grey ink into exactly glow_bgr).
outline_glow_tolerance = 0.08
# What is left after the outline must be at least this thick to be hollowed
# (a ring drawn with a thick marker is not a filled blob).
outline_min_inside_mm = 2.0


@dataclass(frozen=True)
class part:
    key: str
    file: str
    # Where the image lands on the face, in face units: the image is
    # stretched to exactly this box.
    box: face_box


def read_image(path: Path) -> np.ndarray:
    # cv2.imread cannot open non-ASCII paths on Windows.
    image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)

    if image is None:
        raise ValueError(f"{path}: not an image")

    return image


def write_png(path: Path, image: np.ndarray) -> None:
    ok, encoded = cv2.imencode(".png", image)

    if not ok:
        raise ValueError(f"{path}: PNG encoding failed")

    encoded.tofile(str(path))


def detect_pages(image: np.ndarray) -> dict[int, np.ndarray]:
    """Page index -> homography from photo pixels to flattened page pixels."""
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, layout.marker_dictionary))
    detector = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters())
    corners, ids, _ = detector.detectMarkers(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))

    if ids is None:
        return {}

    found: dict[int, list[tuple[int, np.ndarray]]] = {}

    for marker, quad in zip(ids.flatten().tolist(), corners):
        on_sheet = layout.page_of_marker(marker)

        if on_sheet is not None:
            found.setdefault(on_sheet[0], []).append((on_sheet[1], quad.reshape(4, 2)))

    rects = layout.marker_rects()

    def page_quad(corner: int) -> np.ndarray:
        rect = rects[corner]

        return np.array(
            [
                (rect.left, rect.top),
                (rect.right, rect.top),
                (rect.right, rect.bottom),
                (rect.left, rect.bottom),
            ],
            dtype=np.float32,
        ) * pixels_per_mm

    # Three markers are the minimum that pins the page's whole area; two
    # adjacent ones would leave the far side to extrapolation.
    return {
        page_index: cv2.findHomography(
            np.concatenate([quad for _, quad in markers]).astype(np.float32),
            np.concatenate([page_quad(corner) for corner, _ in markers]),
            cv2.RANSAC,
            3.0,
        )[0]
        for page_index, markers in found.items()
        if len({corner for corner, _ in markers}) >= 3
    }


def page_pixels(value_mm: float) -> int:
    return round(value_mm * pixels_per_mm)


def flatten(image: np.ndarray, homography: np.ndarray) -> np.ndarray:
    size = (page_pixels(layout.page_width_mm), page_pixels(layout.page_height_mm))

    return cv2.warpPerspective(image, homography, size, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def grown(rect: mm_rect, by: float) -> mm_rect:
    return mm_rect(rect.left - by, rect.top - by, rect.width + 2 * by, rect.height + 2 * by)


def outline_rects(rect: mm_rect, band: float) -> list[mm_rect]:
    """The four sides of rect's outline, each a band this wide either side of the line."""
    return [
        mm_rect(rect.left - band, rect.top - band, rect.width + 2 * band, 2 * band),
        mm_rect(rect.left - band, rect.bottom - band, rect.width + 2 * band, 2 * band),
        mm_rect(rect.left - band, rect.top - band, 2 * band, rect.height + 2 * band),
        mm_rect(rect.right - band, rect.top - band, 2 * band, rect.height + 2 * band),
    ]


def printed_rects() -> list[mm_rect]:
    """Everything the renderer prints on a page (the same on every page)."""
    return [
        mm_rect(0, 0, layout.page_width_mm, layout.header_bottom_mm),
        mm_rect(0, layout.footer_top_mm, layout.page_width_mm, layout.page_height_mm - layout.footer_top_mm),
        *layout.marker_rects(),
        # The frame's ticks stand outside it, within this band.
        *outline_rects(layout.frame_rect(), layout.tick_length_mm),
        *[side for where in layout.part_regions for side in outline_rects(layout.region_rect(where), layout.guide_band_mm)],
    ]


def paper_samples() -> list[tuple[float, float]]:
    """Grid points, in mm, where nothing is printed: the margins and the face itself.

    Inside the face a child may have drawn anywhere; paper_model drops those
    samples by colour.
    """
    blocked = [grown(rect, paper_clearance_mm) for rect in printed_rects()]
    edge = layout.margin_mm / 2
    xs = np.arange(edge, layout.page_width_mm - edge, paper_sample_step_mm)
    ys = np.arange(edge, layout.page_height_mm - edge, paper_sample_step_mm)

    return [
        (float(x), float(y))
        for x in xs
        for y in ys
        if not any(rect.left <= x <= rect.right and rect.top <= y <= rect.bottom for rect in blocked)
    ]


def paper_model(page: np.ndarray) -> np.ndarray:
    """The paper's colour under this photo's lighting, everywhere on the page.

    A quadratic surface per channel: a phone photo's light falls off smoothly,
    and the surface then extends under the drawing, where no paper colour can
    be read directly from a fully coloured-in area. The samples cover the
    whole face as well as the margins, since a page that is one big face
    leaves little margin; each refit drops the samples darker than the last
    fit - whatever the child drew there.
    """
    samples = paper_samples()
    blurred = cv2.medianBlur(page, paper_sample_window_px)
    points = np.array(samples) * pixels_per_mm
    colors = np.array([blurred[round(y), round(x)] for x, y in points], dtype=np.float64)

    def terms(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        u = x / page.shape[1]
        v = y / page.shape[0]

        return np.stack([np.ones_like(u), u, v, u * u, u * v, v * v], axis=-1)

    design = terms(points[:, 0], points[:, 1])
    kept = np.ones(len(samples), dtype=bool)

    for _ in range(paper_fit_passes):
        fit = np.linalg.lstsq(design[kept], colors[kept], rcond=None)[0]
        kept = (colors >= design @ fit - paper_reject_darker).all(axis=1)

    if kept.sum() < paper_min_samples:
        raise ValueError(f"only {kept.sum()} paper samples left; is the page in the photo, and lit?")

    grid_y, grid_x = np.mgrid[0 : page.shape[0], 0 : page.shape[1]].astype(np.float64)

    return np.clip(terms(grid_x, grid_y) @ fit, 1, 255)


def is_base(placed: placed_cell) -> bool:
    return placed.cell.region == layout.face_region


def face_cut() -> mm_rect:
    """Where every page is cut: the whole face, inside the frame's printed border."""
    return grown(layout.frame_rect(), -layout.cut_inset_mm)


def crop_shape(rect: mm_rect) -> tuple[int, int]:
    return (
        page_pixels(rect.bottom) - page_pixels(rect.top),
        page_pixels(rect.right) - page_pixels(rect.left),
    )


def printed_mask(cut: mm_rect) -> np.ndarray:
    """Where printed lines can show inside the cut: the frame's border, bowed in
    along the cut's edge, and the dotted region lines with room for the lens."""
    band_px = page_pixels(layout.guide_band_mm)
    mask = np.zeros(crop_shape(cut), dtype=np.uint8)

    for where in layout.part_regions:
        left, top, right, bottom = pixel_bounds(layout.region_rect(where), cut)
        cv2.rectangle(mask, (left, top), (right, bottom), 1, 2 * band_px)

    return (mask == 1) | edge_band(mask.shape)


def ink_layers(
    page: np.ndarray,
    paper: np.ndarray,
    rect: mm_rect,
    printed: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """(colour 0..1 as BGR, alpha 0..1) inside a cut, the paper removed.

    printed: where printed lines can show (printed_mask). Ink lying almost
    wholly there is the print, not drawing, and is dropped - a dash of a region
    line, a bowed-in piece of the frame - while a stroke that crosses or runs
    along a line keeps all of itself.
    """
    rows = slice(page_pixels(rect.top), page_pixels(rect.bottom))
    columns = slice(page_pixels(rect.left), page_pixels(rect.right))
    seen = np.clip(page[rows, columns].astype(np.float64) / paper[rows, columns], 0, 1)
    strength = 1 - seen.min(axis=2)
    alpha = np.clip((strength - ink_low) / (ink_high - ink_low), 0, 1)

    solid = (alpha > 0.5).astype(np.uint8)
    # A dash of a printed line touching a stroke would join it; on print,
    # only ink thicker than the print counts.
    thin = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (print_thin_px, print_thin_px))
    solid = np.where(printed, cv2.morphologyEx(solid, cv2.MORPH_OPEN, thin), solid).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    min_blob_px = min_blob_mm2 * pixels_per_mm**2
    on_print = np.bincount(labels[printed], minlength=count)
    kept_labels = np.array(
        [False]
        + [
            stats[label, cv2.CC_STAT_AREA] >= min_blob_px
            and on_print[label] < printed_share * stats[label, cv2.CC_STAT_AREA]
            for label in range(1, count)
        ],
        dtype=bool,
    )
    kept = cv2.dilate(kept_labels[labels].astype(np.uint8), np.ones((5, 5), np.uint8))
    alpha = alpha * kept

    # The camera saw ink over white, partly: seen = alpha * ink + (1 - alpha).
    # Undo that so soft edges keep the ink's own colour instead of fading to
    # white - which would draw a pale halo on any background but paper.
    safe_alpha = np.maximum(alpha, 1e-3)[..., None]
    color = np.clip((seen - (1 - alpha[..., None])) / safe_alpha, 0, 1)

    return fill_enclosed(seen, color, glow(color), alpha)


def chroma_of(color: np.ndarray) -> np.ndarray:
    return color.max(axis=-1) - color.min(axis=-1)


def hue_of(color: np.ndarray) -> np.ndarray:
    """Hue in degrees of BGR 0..1 colours, any leading shape."""
    flat = color.reshape(-1, 1, 3).astype(np.float32)

    return cv2.cvtColor(flat, cv2.COLOR_BGR2HSV)[:, 0, 0].reshape(color.shape[:-1]).astype(np.float64)


def hue_distance(hue: np.ndarray, to: float) -> np.ndarray:
    difference = np.abs(hue - to) % 360

    return np.minimum(difference, 360 - difference)


def hue_peaks(hue: np.ndarray) -> list[float]:
    """Peaks of a circular hue histogram (10-degree bins, smoothed over neighbours), strongest first."""
    counts, _ = np.histogram(hue, bins=36, range=(0, 360))
    smoothed = (counts + np.roll(counts, 1) + np.roll(counts, -1)).astype(float)
    centres = np.arange(36) * 10.0 + 5
    peaks: list[float] = []

    while smoothed.max() >= fill_min_group_share * hue.size:
        peak = float(centres[np.argmax(smoothed)])
        peaks.append(peak)
        smoothed[hue_distance(centres, peak) <= fill_peak_spacing] = 0

    return peaks


def fill_enclosed(
    seen: np.ndarray,
    ink: np.ndarray,
    color: np.ndarray,
    alpha: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Fill each area a colourless line bounds, as the child colored it in (see fill_min_coverage).

    The areas are the drawing with everything its ink encloses, cut apart by
    the colourless lines. That is wider than "inside a closed black outline":
    a strawberry whose top edge is its green leaves is still one area.
    ink is the ink's own colour as seen, color the same after glow.
    """
    solid = (alpha > 0.5).astype(np.uint8)
    outline = solid & (chroma_of(ink) < fill_coloured_chroma)
    bridge = np.ones((fill_gap_close_px, fill_gap_close_px), np.uint8)
    drawn = filled_in(cv2.morphologyEx(solid, cv2.MORPH_CLOSE, bridge))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(drawn & (1 - outline), connectivity=4)
    strength = 1 - seen.min(axis=2)
    paper_strength = float(np.median(strength[drawn == 0]))
    coloured = (alpha > 0.3) & (chroma_of(ink) >= fill_coloured_chroma)
    guides = (alpha > fill_guide_alpha) & (chroma_of(ink) >= fill_coloured_chroma)
    # The ink's own hue: glow's blend toward mint would add a false hue to
    # every weakly coloured pixel.
    hue = hue_of(ink)
    value = ink.max(axis=2)
    nearest = nearest_pixel(guides)
    # The rim of an area is soft pencil edge; judge a faint tint from inside.
    interiors = cv2.erode(drawn & (1 - outline), np.ones((9, 9), np.uint8)) == 1

    for label in range(1, count):
        if not (fill_min_hole_mm2 <= stats[label, cv2.CC_STAT_AREA] / pixels_per_mm**2 <= fill_max_area_mm2):
            continue

        region = labels == label
        colored_in = region & coloured

        if colored_in.sum() >= fill_min_coverage * region.sum():
            peaks = hue_peaks(hue[colored_in])
            group = np.argmin(np.stack([hue_distance(hue, peak) for peak in peaks]), axis=0).astype(np.uint8)
            group = with_dark_details(group, value, colored_in, region & guides)
            fills = np.array(
                [
                    solid_color(
                        np.median(ink[colored_in & (group == index)], axis=0),
                        glow_min_value if index < len(peaks) else fill_detail_value,
                    )
                    for index in range(group.max() + 1)
                ]
            )
            # Each pixel follows the coloured ink nearest to it, so the gaps
            # between pencil strokes take the colour of the strokes around them.
            followed = cv2.medianBlur(group[nearest], fill_speckle_px)
            target = fills[followed]
            keep = np.zeros(region.shape, dtype=bool)
        else:
            # Only what looks like paper says how the paper was tinted; ink
            # drawn inside is not the tint.
            interior = region & interiors & (alpha < 0.05)

            if not interior.any():
                continue

            absorbed = 1 - seen[interior].mean(axis=0)

            if absorbed.max() - paper_strength < fill_min_strength:
                continue

            target = np.broadcast_to(tint_of(absorbed), color.shape)
            # Strong ink inside a lightly colored area is a detail drawn on it.
            keep = alpha > 0.5

        # The area's edge is softened, but never laid over the outline.
        cover = cv2.GaussianBlur(region.astype(np.float64), (5, 5), 0) * ~keep * (1 - outline)
        color = color * (1 - cover[..., None]) + target * cover[..., None]
        alpha = np.maximum(alpha, cover)

    return color, alpha


def with_dark_details(group: np.ndarray, value: np.ndarray, colored_in: np.ndarray, guides: np.ndarray) -> np.ndarray:
    """Split each hue group's much darker ink off as a group of its own (see fill_detail_darker)."""
    count = int(group.max()) + 1
    min_px = fill_min_detail_mm2 * pixels_per_mm**2
    split = group.copy()

    for index in range(count):
        members = colored_in & (group == index)
        darker = guides & (group == index) & (value < np.median(value[members]) - fill_detail_darker)

        if (darker & colored_in).sum() >= min_px:
            split[darker] = split.max() + 1

    return split


def filled_in(mask: np.ndarray) -> np.ndarray:
    """mask with every hole in it filled."""
    # A one-pixel frame of paper, so the flood reaches everything outside.
    outside = cv2.copyMakeBorder(mask, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    cv2.floodFill(outside, None, (0, 0), 1)

    return (mask | (outside[1:-1, 1:-1] == 0)).astype(np.uint8)


def nearest_pixel(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For every pixel, the (rows, columns) index of the nearest True pixel of mask."""
    if not mask.any():
        return np.zeros(mask.shape, dtype=int), np.zeros(mask.shape, dtype=int)

    # Labels number the zero pixels of the source in raster order, from 1.
    _, labels = cv2.distanceTransformWithLabels(
        (~mask).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL
    )
    points = np.argwhere(mask)
    chosen = points[labels - 1]

    return chosen[..., 0], chosen[..., 1]


def solid_color(color: np.ndarray, value: float) -> np.ndarray:
    """One fill colour from colored-pencil ink: its hue, saturation at least fill_min_saturation, at value."""
    hsv = cv2.cvtColor(color.reshape(1, 1, 3).astype(np.float32), cv2.COLOR_BGR2HSV)
    hsv[..., 1] = np.maximum(hsv[..., 1], fill_min_saturation)
    hsv[..., 2] = value

    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR).reshape(3).astype(np.float64)


def tint_of(absorbed: np.ndarray) -> np.ndarray:
    """A faint average colour (as what each channel lost), made into a solid one that glows."""
    spread = absorbed.max() - absorbed.min()

    if spread < 0.01:
        return glow_bgr

    strengthened = 1 - (absorbed - absorbed.min()) / spread * fill_saturation
    hsv = cv2.cvtColor(strengthened.reshape(1, 1, 3).astype(np.float32), cv2.COLOR_BGR2HSV)
    hsv[..., 2] = glow_min_value

    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR).reshape(3).astype(np.float64)


def edge_band(shape: tuple[int, ...]) -> np.ndarray:
    """True within border_band_mm of the cut's edge, where a printed border bowed in by the lens shows."""
    band_px = round(border_band_mm * pixels_per_mm)
    band = np.ones(shape, dtype=bool)
    band[band_px:-band_px, band_px:-band_px] = False

    return band


def glow(color: np.ndarray) -> np.ndarray:
    """Ink seen on paper -> ink that reads on the dark screen (BGR, 0..1)."""
    chroma = color.max(axis=2) - color.min(axis=2)
    colourless = np.clip((glow_chroma_high - chroma) / (glow_chroma_high - glow_chroma_low), 0, 1)[..., None]
    hsv = cv2.cvtColor(color.astype(np.float32), cv2.COLOR_BGR2HSV)
    hsv[..., 2] = np.maximum(hsv[..., 2], glow_min_value)
    lifted = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR).astype(np.float64)

    return colourless * glow_bgr + (1 - colourless) * lifted


def trimmed_part(key: str, color: np.ndarray, alpha: np.ndarray, area: face_box) -> tuple[part, np.ndarray] | None:
    """Crop to the ink, as a part whose box is where that crop sits on the face."""
    if (alpha > 0.5).sum() < min_ink_mm2 * pixels_per_mm**2:
        return None

    ys, xs = np.nonzero(alpha > 0)
    top, bottom = max(ys.min() - 2, 0), min(ys.max() + 3, alpha.shape[0])
    left, right = max(xs.min() - 2, 0), min(xs.max() + 3, alpha.shape[1])
    bgra = np.dstack([color[top:bottom, left:right], alpha[top:bottom, left:right]])

    return (
        part(
            key=key,
            file=f"{key}.png",
            box=face_box(
                left=area.left + left / pixels_per_unit,
                top=area.top + top / pixels_per_unit,
                width=(right - left) / pixels_per_unit,
                height=(bottom - top) / pixels_per_unit,
            ),
        ),
        np.round(bgra * 255).astype(np.uint8),
    )


def stroke_owners(alpha: np.ndarray, cut: mm_rect) -> np.ndarray:
    """For every pixel of the cut, whose it is: 0 the base, i + 1 the part_regions[i].

    A stroke - connected ink - goes whole to the region holding most of it.
    So the head outline, which passes through the brow and mouth regions, stays
    in the base in one piece, and a mouth drawn a little past its dotted line
    is still all mouth. Soft edges go with the stroke they border.
    """
    solid = (alpha > 0.5).astype(np.uint8)
    count, labels = cv2.connectedComponents(solid, connectivity=8)
    regions = np.zeros(solid.shape, dtype=np.uint8)

    for index, where in enumerate(layout.part_regions):
        left, top, right, bottom = pixel_bounds(layout.region_rect(where), cut)
        regions[top:bottom, left:right] = index + 1

    held = solid == 1
    counts = np.stack(
        [np.bincount(labels[held & (regions == index)], minlength=count) for index in range(len(layout.part_regions) + 1)]
    )
    owner_of_label = np.argmax(counts, axis=0).astype(np.uint8)

    return owner_of_label[labels[nearest_pixel(held)]]


def outlined(alpha: np.ndarray, color: np.ndarray) -> np.ndarray:
    """Only the outer band of each colourless solid shape; its inside becomes transparent.

    A solidly black-filled eye glows as a blob (outline_prefixes); a coloured
    pupil drawn in it is not part of that fill and stays.
    """
    width_px = round(outline_width_mm * pixels_per_mm)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * width_px + 1, 2 * width_px + 1))
    colourless = np.abs(color - glow_bgr).max(axis=2) < outline_glow_tolerance
    inside = cv2.erode(((alpha > 0.5) & colourless).astype(np.uint8), kernel)
    # A thick drawn ring erodes to a thin centreline; only a real blob has an
    # inside to hollow.
    blob_px = round(outline_min_inside_mm * pixels_per_mm)
    inside = cv2.morphologyEx(inside, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (blob_px, blob_px)))
    soft_inside = cv2.GaussianBlur(inside.astype(np.float64), (5, 5), 0)

    return alpha * (1 - soft_inside)


def extract_cell(
    color: np.ndarray,
    alpha: np.ndarray,
    owners: np.ndarray,
    cut: mm_rect,
    placed: placed_cell,
) -> list[tuple[part, np.ndarray]]:
    owner = 0 if is_base(placed) else layout.part_regions.index(placed.cell.region) + 1
    mine = alpha * (owners == owner)
    taken = outlined(mine, color) if placed.cell.key.startswith(outline_prefixes) else mine
    # Where the cut sits on the face, in units.
    face_area = layout.face_region.face_area
    area = face_box(
        face_area.left + (cut.left - layout.frame_rect().left) / layout.mm_per_unit,
        face_area.top + (cut.top - layout.frame_rect().top) / layout.mm_per_unit,
        cut.width / layout.mm_per_unit,
        cut.height / layout.mm_per_unit,
    )

    if not placed.cell.split:
        pieces = [(placed.cell.key, color, taken, area)]
    else:
        # Split on the face's centre line.
        middle = page_pixels(layout.face_to_page(layout.face_point(placed.cell.region.anchor.x, 0))[0]) - page_pixels(cut.left)
        half_units = middle / pixels_per_unit
        pieces = [
            (f"{placed.cell.key}_left", color[:, :middle], taken[:, :middle], area),
            (
                f"{placed.cell.key}_right",
                color[:, middle:],
                taken[:, middle:],
                face_box(area.left + half_units, area.top, area.width - half_units, area.height),
            ),
        ]

    return [result for result in (trimmed_part(*piece) for piece in pieces) if result is not None]


def pixel_bounds(rect: mm_rect, within: mm_rect) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of rect in the pixels of a crop of within, clipped to it."""
    width = page_pixels(within.right) - page_pixels(within.left)
    height = page_pixels(within.bottom) - page_pixels(within.top)

    return (
        min(max(page_pixels(rect.left) - page_pixels(within.left), 0), width),
        min(max(page_pixels(rect.top) - page_pixels(within.top), 0), height),
        min(max(page_pixels(rect.right) - page_pixels(within.left), 0), width),
        min(max(page_pixels(rect.bottom) - page_pixels(within.top), 0), height),
    )


def extract_page(image: np.ndarray, homography: np.ndarray, page_index: int) -> list[tuple[part, np.ndarray]]:
    """The whole face is read once; each part the page takes is the strokes its region owns."""
    page = flatten(image, homography)
    cut = face_cut()
    color, alpha = ink_layers(page, paper_model(page), cut, printed_mask(cut))
    owners = stroke_owners(alpha, cut)

    return [
        result
        for placed in layout.placed_cells()
        if placed.page_index == page_index
        for result in extract_cell(color, alpha, owners, cut, placed)
    ]


def extract_photos(photos: list[Path]) -> dict[int, list[tuple[part, np.ndarray]]]:
    """Page index -> its parts. A page photographed twice keeps the later photo."""
    pages: dict[int, list[tuple[part, np.ndarray]]] = {}

    for photo in photos:
        image = read_image(photo)
        homographies = detect_pages(image)

        if not homographies:
            raise ValueError(f"{photo}: no sheet page found - are at least three corner markers in the picture?")

        for page_index, homography in sorted(homographies.items()):
            if page_index in pages:
                print(f"{photo}: page {page_index + 1} again, replacing the earlier photo")

            pages[page_index] = extract_page(image, homography, page_index)
            print(f"{photo}: page {page_index + 1}, {len(pages[page_index])} parts")

    return pages


def place_part(canvas: np.ndarray, image: np.ndarray, box: face_box, origin: tuple[float, float], scale: float) -> None:
    """Alpha-composite a part onto a BGR float canvas at scale px per face unit."""
    left = round((box.left - origin[0]) * scale)
    top = round((box.top - origin[1]) * scale)
    size = (max(round(box.width * scale), 1), max(round(box.height * scale), 1))
    resized = cv2.resize(image, size, interpolation=cv2.INTER_AREA).astype(np.float64) / 255
    rows = slice(max(top, 0), min(top + size[1], canvas.shape[0]))
    columns = slice(max(left, 0), min(left + size[0], canvas.shape[1]))
    piece = resized[rows.start - top : rows.stop - top, columns.start - left : columns.stop - left]
    alpha = piece[..., 3:4]
    canvas[rows, columns] = piece[..., :3] * alpha + canvas[rows, columns] * (1 - alpha)


# A few moments of the face, each a list of parts to stack, back to front.
preview_faces = (
    ("가만히", ("base", "brows_left", "brows_right", "eyes_open", "mouth_idle")),
    ("깜빡", ("base", "brows_left", "brows_right", "eyes_closed", "mouth_idle")),
    ("아~", ("base", "brows_left", "brows_right", "eyes_open", "mouth_a")),
    ("오~", ("base", "brows_left", "brows_right", "eyes_open", "mouth_ou")),
    ("생각", ("base", "brows_left", "brows_right", "eyes_half", "mouth_thinking")),
)
# The face's cropped viewBox (face_view.tsx), a little wider.
preview_origin = (50.0, 58.0)
preview_size_units = (300, 270)
preview_scale = 1.6
# The face screen's background, styles.css .face_root (#10171c).
preview_background_bgr = (0x1C / 255, 0x17 / 255, 0x10 / 255)


def preview(parts: dict[str, tuple[part, np.ndarray]]) -> np.ndarray:
    """The faces side by side on the screen's background. Missing parts are skipped."""
    width = round(preview_size_units[0] * preview_scale)
    height = round(preview_size_units[1] * preview_scale)

    def face(keys: tuple[str, ...]) -> np.ndarray:
        canvas = np.ones((height, width, 3)) * np.array(preview_background_bgr)

        for key in (key for key in keys if key in parts):
            found, image = parts[key]
            place_part(canvas, image, found.box, preview_origin, preview_scale)

        return canvas

    tiles = [face(keys) for _, keys in preview_faces]
    gap = np.ones((height, 8, 3))

    return np.round(np.hstack([piece for tile in tiles for piece in (tile, gap)][:-1]) * 255).astype(np.uint8)


@dataclass(frozen=True)
class shift:
    """Move every part whose key starts with prefix, in face units.

    A child draws each part in its own cell, so how the parts sit together is
    only seen afterwards - the first set had its mouth low (2026-11-29). The
    shift goes into parts.json with the parts, so the set stays reproducible.
    """

    prefix: str
    dx: float
    dy: float


def parse_shift(text: str) -> shift:
    """'mouth_:0,-20' -> shift('mouth_', 0, -20)."""
    prefix, _, offset = text.partition(":")
    dx, dy = (float(value) for value in offset.split(","))

    return shift(prefix, dx, dy)


def shifted(found: part, shifts: list[shift]) -> part:
    dx = sum(move.dx for move in shifts if found.key.startswith(move.prefix))
    dy = sum(move.dy for move in shifts if found.key.startswith(move.prefix))
    box = found.box

    return replace(found, box=face_box(box.left + dx, box.top + dy, box.width, box.height))


def write_parts(
    pages: dict[int, list[tuple[part, np.ndarray]]],
    shifts: list[shift],
    out_dir: Path,
) -> dict[str, tuple[part, np.ndarray]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = {found.key: (shifted(found, shifts), image) for results in pages.values() for found, image in results}
    unmatched = [move.prefix for move in shifts if not any(key.startswith(move.prefix) for key in parts)]

    if unmatched:
        raise ValueError(f"--shift matches no part: {', '.join(unmatched)}")

    for found, image in parts.values():
        write_png(out_dir / found.file, image)

    manifest = {
        "pixels_per_unit": pixels_per_unit,
        "shifts": [asdict(move) for move in shifts],
        "parts": {key: asdict(found) for key, (found, _) in sorted(parts.items())},
    }
    (out_dir / "parts.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    write_png(out_dir / "preview.png", preview(parts))

    return parts


def missing_required(parts: dict[str, tuple[part, np.ndarray]]) -> list[str]:
    return [
        placed.cell.key
        for placed in layout.placed_cells()
        if not placed.cell.optional and placed.cell.key not in parts
    ]


def main(arguments: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="python -m sheet.extract")
    parser.add_argument("photos", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--shift",
        action="append",
        default=[],
        type=parse_shift,
        metavar="PREFIX:DX,DY",
        help="move parts whose key starts with PREFIX, in face units (y down); e.g. mouth_:0,-20. Repeatable.",
    )
    options = parser.parse_args(arguments)
    parts = write_parts(extract_photos(options.photos), options.shift, options.out)
    print(f"wrote {len(parts)} parts to {options.out}: {', '.join(sorted(parts))}")

    missing = missing_required(parts)

    if missing:
        print(f"not drawn yet (or not photographed): {', '.join(missing)}")


if __name__ == "__main__":
    main(sys.argv[1:])
