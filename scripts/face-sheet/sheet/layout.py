"""The drawing sheet, defined once: pages, regions, markers, and where each sits.

Every page is one whole face (2026-12-05, sheet version 2): the child draws
the full face each time, so the balance of eyes, mouth and cheeks is in view
while drawing, and the regions of the parts are dotted inside it. Each page
says which face to draw ("'아~' 하는 얼굴") and takes one or more parts from
it; the rest of that face is there only for the child's eye.

The renderer prints from this and the extractor cuts from this, so a region
can never be printed in one place and looked for in another. Everything on
paper is in millimetres; everything about the face is in the face's own
0..400 units (frontend/src/face_view.tsx), at one scale throughout.
"""

from dataclasses import dataclass


page_width_mm = 210.0
page_height_mm = 297.0
margin_mm = 10.0

# One face unit on paper. 0.6 makes the face 18 x 16 cm - a whole A4 page for
# one face, roomy for a child's marker - and keeps sheet version 1's sizes.
mm_per_unit = 0.6

# Four ArUco markers per page, one in each corner. Their ids say which page a
# photo shows, so pages can be photographed in any order, and their corners
# give the perspective correction. Sheet version 2 numbers them from
# first_marker_id, so a photo of a version-1 sheet (cells, ids 0..15) finds no
# page instead of being cut by the wrong layout.
marker_size_mm = 14.0
marker_dictionary = "DICT_4X4_50"
markers_per_page = 4
first_marker_id = 16

header_bottom_mm = 38.0
footer_top_mm = page_height_mm - margin_mm - marker_size_mm - 4.0
tick_length_mm = 3.0
# The face frame's border is a printed line: the base is cut this far inside it.
cut_inset_mm = 1.5
# The dotted region lines inside the face are printed under the drawing; the
# extractor paints over this band around each, wide enough for a phone
# lens's bend (a millimetre or two on the first real photos).
guide_band_mm = 1.5


@dataclass(frozen=True)
class face_point:
    x: float
    y: float


@dataclass(frozen=True)
class face_box:
    """A rectangle in face units."""

    left: float
    top: float
    width: float
    height: float


@dataclass(frozen=True)
class mm_rect:
    left: float
    top: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.left + self.width

    @property
    def bottom(self) -> float:
        return self.top + self.height


@dataclass(frozen=True)
class region:
    """An area of the face, in face units: where one kind of part is drawn."""

    name: str
    # The word the page heading uses for it ("가져가는 칸: 입").
    label: str
    anchor: face_point
    width_units: float
    height_units: float

    @property
    def face_area(self) -> face_box:
        return face_box(
            left=self.anchor.x - self.width_units / 2,
            top=self.anchor.y - self.height_units / 2,
            width=self.width_units,
            height=self.height_units,
        )


# The whole face: the cropped viewBox of face_view.tsx (60 68 280 250) with
# room around it. The part regions follow face_view.tsx's geometry (brows
# ~113, eyes 168, mouth face_shapes.ts 268) and do not overlap, so every
# stroke belongs to one region.
face_region = region("face", "바탕", face_point(200, 193), 300.0, 270.0)
brows_region = region("brows", "눈썹", face_point(200, 108), 220.0, 40.0)
eyes_region = region("eyes", "눈", face_point(200, 168), 200.0, 80.0)
mouth_region = region("mouth", "입", face_point(200, 268), 130.0, 100.0)
part_regions = (brows_region, eyes_region, mouth_region)


@dataclass(frozen=True)
class cell:
    """One part taken from one page: its key, and the region it is cut from."""

    key: str
    region: region
    optional: bool
    # Cut into a left and a right part at the centre line - for a pair drawn
    # together whose halves move on their own (the brows).
    split: bool

    @property
    def face_area(self) -> face_box:
        return self.region.face_area


@dataclass(frozen=True)
class page:
    title: str
    description: str
    # The face the example sheet draws here: an eye state, and a mouth as a
    # viseme kind or a mood of frontend/src/face_shapes.ts.
    example_eyes: str
    example_mouth: str
    cells: tuple[cell, ...]


@dataclass(frozen=True)
class placed_cell:
    cell: cell
    page_index: int


def part(key: str, where: region, optional: bool) -> cell:
    return cell(key, where, optional=optional, split=False)


pages: tuple[page, ...] = (
    page(
        title="1. 가만히 있는 얼굴",
        description="웃는 입, 뜬 눈. 볼·점·머리핀처럼 늘 그대로인 것도 이 장에 그려요.",
        example_eyes="eyes_open",
        example_mouth="idle",
        cells=(
            # The face's strokes that no part region holds (extract.stroke_owners).
            cell("base", face_region, optional=True, split=False),
            part("eyes_open", eyes_region, optional=False),
            part("mouth_idle", mouth_region, optional=False),
            cell("brows", brows_region, optional=True, split=True),
        ),
    ),
    page(
        title="2. 귀 기울여 들을 때",
        description="무슨 말인지 잘 들어 보는 얼굴.",
        example_eyes="eyes_open",
        example_mouth="listening",
        cells=(part("mouth_listening", mouth_region, optional=False),),
    ),
    page(
        title="3. 곰곰이 생각할 때",
        description="눈을 반쯤 감고 생각하는 얼굴.",
        example_eyes="eyes_half",
        example_mouth="thinking",
        cells=(
            part("mouth_thinking", mouth_region, optional=False),
            part("eyes_half", eyes_region, optional=True),
        ),
    ),
    page(
        title="4. '아~' 하는 얼굴",
        description="거울 보고 '아~' 소리 내 보면서.",
        example_eyes="eyes_open",
        example_mouth="a",
        cells=(part("mouth_a", mouth_region, optional=False),),
    ),
    page(
        title="5. '이~' 하는 얼굴",
        description="거울 보고 '이~' 소리 내 보면서.",
        example_eyes="eyes_open",
        example_mouth="e",
        cells=(part("mouth_ei", mouth_region, optional=False),),
    ),
    page(
        title="6. '오~' 하는 얼굴",
        description="거울 보고 '오~' 소리 내 보면서.",
        example_eyes="eyes_open",
        example_mouth="o",
        cells=(part("mouth_ou", mouth_region, optional=False),),
    ),
    page(
        title="7. 눈 감고 '음~'",
        description="눈을 꼭 감고, 입도 꼭 다문 얼굴.",
        example_eyes="eyes_closed",
        example_mouth="m",
        cells=(
            part("mouth_m", mouth_region, optional=False),
            part("eyes_closed", eyes_region, optional=False),
        ),
    ),
    page(
        title="8. 말하다 잠깐 쉴 때",
        description="입을 살짝 벌린 얼굴.",
        example_eyes="eyes_open",
        example_mouth="n",
        cells=(part("mouth_nx", mouth_region, optional=False),),
    ),
)

page_hint = "얼굴 전체를 그려요. 진한 점선 칸을 가져가요. 굵은 사인펜으로, 칸 밖은 잘려요."


def taken_labels(sheet_page: page) -> str:
    """What the page takes, in the words of its heading: '바탕, 눈, 입, 눈썹'."""
    return ", ".join(taken.region.label for taken in sheet_page.cells)


def frame_rect() -> mm_rect:
    """The face, the same on every page: centred, below the header."""
    width = face_region.width_units * mm_per_unit
    height = face_region.height_units * mm_per_unit
    top = header_bottom_mm + (footer_top_mm - header_bottom_mm - height) / 2

    return mm_rect((page_width_mm - width) / 2, top, width, height)


def face_to_page(point: face_point) -> tuple[float, float]:
    """A face-unit point, in page millimetres."""
    frame = frame_rect()
    area = face_region.face_area

    return (
        frame.left + (point.x - area.left) * mm_per_unit,
        frame.top + (point.y - area.top) * mm_per_unit,
    )


def region_rect(where: region) -> mm_rect:
    area = where.face_area
    left, top = face_to_page(face_point(area.left, area.top))

    return mm_rect(left, top, area.width * mm_per_unit, area.height * mm_per_unit)


def placed_cells() -> list[placed_cell]:
    return [
        placed_cell(cell=taken, page_index=page_index)
        for page_index, sheet_page in enumerate(pages)
        for taken in sheet_page.cells
    ]


def marker_rects() -> list[mm_rect]:
    """Corner markers in id order within a page: top-left, top-right, bottom-right, bottom-left."""
    near = margin_mm
    far_x = page_width_mm - margin_mm - marker_size_mm
    far_y = page_height_mm - margin_mm - marker_size_mm

    return [
        mm_rect(near, near, marker_size_mm, marker_size_mm),
        mm_rect(far_x, near, marker_size_mm, marker_size_mm),
        mm_rect(far_x, far_y, marker_size_mm, marker_size_mm),
        mm_rect(near, far_y, marker_size_mm, marker_size_mm),
    ]


def marker_id(page_index: int, corner: int) -> int:
    return first_marker_id + page_index * markers_per_page + corner


def page_of_marker(marker: int) -> tuple[int, int] | None:
    """(page index, corner) of a marker id, or None for one not on this sheet."""
    page_index, corner = divmod(marker - first_marker_id, markers_per_page)

    return (page_index, corner) if marker >= first_marker_id and page_index < len(pages) else None
