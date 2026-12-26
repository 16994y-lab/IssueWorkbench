"""Editable, source-relative annotations shared by the viewport and PNG export."""

from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from functools import lru_cache
import math
import os
from pathlib import Path
import tkinter as tk
from tkinter import colorchooser, ttk

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps, ImageTk

from i18n import get_language, tr
from theme import action_button, palette as T, set_action_images


RED = '#e34d42'
FONTS = {
    '微软雅黑': ('msyh.ttc', 'msyhbd.ttc'),
    '宋体': ('simsun.ttc', 'simsun.ttc'),
    '黑体': ('simhei.ttf', 'simhei.ttf'),
}
ZOOMS = (0.75, 1.0, 1.5, 2.0, 3.0, 4.0)
TOOLS = (
    ('select', '选择'), ('rect', '矩形'), ('ellipse', '椭圆'), ('line', '直线'),
    ('arrow', '箭头'), ('pen', '画笔'), ('highlight', '高亮'), ('mosaic', '马赛克 / 实心遮挡'),
    ('text', '文字'), ('number', '编号'), ('erase', '橡皮'),
)
HANDLE_CURSORS = {
    'n': 'sb_v_double_arrow', 's': 'sb_v_double_arrow',
    'e': 'sb_h_double_arrow', 'w': 'sb_h_double_arrow',
    'nw': 'size_nw_se', 'se': 'size_nw_se',
    'ne': 'size_ne_sw', 'sw': 'size_ne_sw',
}


def _tool_icon(tool, color, size):
    """Rasterize a small original toolbar glyph at the current display scale."""
    rate = max(3, math.ceil(size / 8))
    icon = Image.new('RGBA', (24 * rate, 24 * rate))
    draw = ImageDraw.Draw(icon)
    ink = ImageColor.getrgb(color) + (255,)

    def lines(points, width=1.8):
        draw.line([(round(x * rate), round(y * rate)) for x, y in points], fill=ink,
                  width=round(width * rate), joint='curve')

    def ellipse(box, fill=False):
        draw.ellipse([round(v * rate) for v in box], outline=ink, fill=ink if fill else None,
                     width=round(1.7 * rate))

    def rect(box, fill=False):
        draw.rectangle([round(v * rate) for v in box], outline=ink, fill=ink if fill else None,
                       width=round(1.7 * rate))

    def shape(points):
        draw.polygon([(round(x * rate), round(y * rate)) for x, y in points], fill=ink)

    if tool == 'select':
        shape([(5, 3), (19.6, 13.5), (13.7, 14.2), (11.6, 20.9)])
    elif tool == 'rect':
        rect((4, 5, 20, 19))
    elif tool == 'ellipse':
        ellipse((3.8, 5, 20.2, 19))
    elif tool == 'line':
        lines([(5, 18.5), (19, 5.5)])
        ellipse((3.25, 17, 6, 19.7), True)
        ellipse((17.8, 4, 20.6, 6.8), True)
    elif tool == 'arrow':
        lines([(4.2, 19.7), (16.4, 7.5)], 2.1)
        shape([(12, 4.4), (20.2, 3.7), (19.5, 12)])
    elif tool == 'pen':
        lines([(4.5, 20.1), (5.5, 14.8), (16.7, 3.6), (20.9, 7.8), (9.7, 19), (4.5, 20.1)], 2)
        lines([(14, 6), (18, 10)])
        shape([(4.5, 20.1), (5.5, 14.8), (9.7, 19)])
    elif tool == 'highlight':
        lines([(7.6, 11.8), (15.9, 3.5), (21, 8.6), (12.7, 16.9), (7.6, 11.8)], 2)
        shape([(7.6, 11.8), (12.7, 16.9), (9.3, 18), (5.3, 14)])
        lines([(3.7, 20.4), (15.2, 20.4)], 2.2)
    elif tool == 'mosaic':
        for column, row in ((0, 0), (2, 0), (1, 1), (0, 2), (2, 2)):
            x, y = 4.2 + column * 5.5, 4.2 + row * 5.5
            rect((x, y, x + 4.8, y + 4.8), True)
        rect((3.4, 3.4, 20.8, 20.8))
    elif tool == 'text':
        lines([(4.9, 5.3), (19.1, 5.3)], 2.4)
        lines([(5.5, 5.3), (5.5, 8.6)], 1.7)
        lines([(18.5, 5.3), (18.5, 8.6)], 1.7)
        lines([(12, 5.3), (12, 19)], 2.5)
        lines([(8.6, 19), (15.4, 19)], 2.1)
    elif tool == 'number':
        ellipse((3.5, 3.5, 20.5, 20.5))
        lines([(9.5, 9.7), (12.2, 7.8), (12.2, 16)])
        lines([(10.2, 16), (14.1, 16)], 1.6)
    elif tool == 'erase':
        lines([(4.8, 14.9), (14.9, 4.8), (20.2, 10.1), (10.1, 20.2), (4.8, 14.9)], 1.9)
        shape([(8.8, 10.9), (14.9, 4.8), (20.2, 10.1), (14.1, 16.2)])
        lines([(10.1, 20), (20, 20)])
    elif tool == 'shape-outline':
        ellipse((7, 7, 17, 17), True)
    elif tool == 'shape-filled':
        rect((4.5, 4.5, 19.5, 19.5))
        lines([(5.5, 11), (11, 5.5)], 1.45)
        lines([(5.5, 17), (17, 5.5)], 1.45)
        lines([(9.5, 19), (19, 9.5)], 1.45)
        lines([(15.5, 19), (19, 15.5)], 1.45)
    elif tool in ('font-bold', 'font-italic', 'font-outline'):
        if tool == 'font-bold':
            lines([(6.4, 4.6), (6.4, 19.4)], 2.7)
            lines([(6.4, 5), (14.3, 5), (17, 7.2), (17, 9.1), (14.7, 11.6), (6.4, 11.6)], 2.4)
            lines([(14.7, 11.6), (18, 14), (18, 16.8), (15.4, 19), (6.4, 19)], 2.4)
        elif tool == 'font-italic':
            lines([(10.5, 5), (18.8, 5)], 2.4)
            lines([(5.5, 19), (13.8, 19)], 2.4)
            lines([(14.8, 5), (9.8, 19)], 2.5)
        else:
            lines([(4.5, 18.8), (11.4, 4.8), (12.6, 4.8), (19.5, 18.8), (16.8, 18.8),
                   (15.2, 15.5), (8.8, 15.5), (7.3, 18.8), (4.5, 18.8)], 1.55)
            lines([(10.1, 12.6), (12, 8.6), (13.9, 12.6), (10.1, 12.6)], 1.1)
    elif tool in ('undo', 'redo'):
        shape([(9.5, 4), (3.5, 9.6), (9.5, 15.2)])
        lines([(7.6, 9.6), (15.1, 9.6), (18.4, 10.8), (20, 13.2),
               (20, 16), (18.2, 18.3), (15.1, 19.4), (11, 19.4)], 2.1)
        if tool == 'redo':
            icon = ImageOps.mirror(icon)
    return icon.resize((size, size), Image.Resampling.LANCZOS)


def _color_swatch(color, size, selected=False, *, current=False):
    rate = 4
    badge = Image.new('RGBA', (size * rate, size * rate))
    draw = ImageDraw.Draw(badge)
    edge = size * rate - 1
    if selected or current:
        draw.rectangle((0, 0, edge, edge), outline=T.FOCUS, width=2 * rate if selected else rate)
    pad = 3 * rate if selected or current else rate
    border = T.BORDER
    draw.rectangle((pad, pad, edge - pad, edge - pad), fill=color, outline=border, width=rate)
    if current:
        # A folded corner marks the swatch as a color-picker button.
        end = edge - pad
        folded = max(5, round(size * .23)) * rate
        draw.polygon(((end - folded, end), (end, end - folded), (end, end)), fill=T.PAPER)
        draw.line(((end - folded, end), (end, end - folded)), fill=T.FOCUS, width=rate)
    return badge.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def annotation_font(family, size, bold=False):
    regular, heavy = FONTS.get(family, FONTS['微软雅黑'])
    fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
    for candidate in (fonts / (heavy if bold else regular), fonts / 'msyh.ttc'):
        try:
            return ImageFont.truetype(str(candidate), size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _read_image(source):
    with Image.open(source) as opened:
        ImageOps.exif_transpose(opened, in_place=True)
        if opened.mode == 'RGB' and 'transparency' not in opened.info:
            # Do not propagate EXIF thumbnails or other source metadata to marked PNGs.
            base = opened.copy()
            base.info.clear()
            return base
        with closing(opened.convert('RGBA')) as image:
            base = Image.new('RGB', image.size, 'white')
            base.paste(image, mask=image.getchannel('A'))
            return base


def _source_revision(path):
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size, info.st_ino


def _xy(point):
    return (point['x'], point['y']) if isinstance(point, dict) else point


def _bounds(mark):
    x, y = mark.get('x', 0), mark.get('y', 0)
    kind = mark.get('type')
    if kind in ('pen', 'highlight'):
        points = [_xy(point) for point in mark.get('points', [])]
        if not points:
            return (0, 0, 0, 0)
        xs, ys = zip(*points)
        return min(xs), min(ys), max(xs), max(ys)
    if kind in ('line', 'arrow'):
        return min(x, mark['x2']), min(y, mark['y2']), max(x, mark['x2']), max(y, mark['y2'])
    return x, y, x + mark.get('w', 0), y + mark.get('h', 0)


def _draw_text(image, mark, position, scale):
    value = mark.get('text', '')
    pos_x, pos_y = position
    if not value or pos_x >= image.width or pos_y >= image.height:
        return
    size = max(8, round(mark.get('size', 0.047) * scale))
    family = mark.get('font', '微软雅黑')
    bold = mark.get('bold', False)
    font = annotation_font(family, size, bold)
    spacing = round(size * 0.25)
    edge = max(1, round(size * 0.10)) if mark.get('outline', True) else 0
    weight = max(1, round(size * 0.045)) if bold and family != '微软雅黑' else 0
    measure = ImageDraw.Draw(image)
    left, top, right, bottom = measure.multiline_textbbox((0, 0), value, font=font,
                                                          spacing=spacing, stroke_width=edge + weight)
    text_width, text_height = max(1, right - left), max(1, bottom - top)
    ink = ImageColor.getrgb(mark.get('color', RED))
    edge_color = (20, 32, 29) if sum(ink) > 630 else (255, 255, 255)
    # A long first line followed by many breaks can have a bounding box much
    # larger than the whole HD export. Limit the temporary tile to visible ink.
    lean = .24 if mark.get('italic') else 0
    extra = math.ceil(text_height * lean)
    x0, y0 = max(0, -pos_x), max(0, -pos_y)
    x1, y1 = min(text_width + extra, image.width - pos_x), min(text_height, image.height - pos_y)
    if x0 >= x1 or y0 >= y1:
        return
    # Include the interpolation footprint when shearing italic glyphs.
    start = max(0, math.floor(x0 + lean * y0 - extra) - 2) if lean else x0
    end = min(text_width, math.ceil(x1 + lean * y1 - extra) + 2) if lean else x1
    if start >= end:
        return
    # FreeType rasterizes each complete line before Pillow clips it. Discard
    # unseen long suffixes with two glyph heights of overhang to spare.
    if text_width > end + 2 * size:
        lines = []
        for line in value.split('\n'):
            lo, hi = 0, len(line)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if font.getlength(line[:mid]) <= end + 2 * size:
                    lo = mid
                else:
                    hi = mid - 1
            lines.append(line[:lo + 1])
        value = '\n'.join(lines)
    position = pos_x + x0, pos_y + y0
    with closing(Image.new('RGBA', (end - start, y1 - y0))) as tile:
        draw = ImageDraw.Draw(tile)
        origin = -left - start, -top - y0
        if edge:
            draw.multiline_text(origin, value, font=font, spacing=spacing,
                                fill=ink + (255,), stroke_width=edge + weight, stroke_fill=edge_color + (240,))
        draw.multiline_text(origin, value, font=font, spacing=spacing,
                            fill=ink + (255,), stroke_width=weight, stroke_fill=ink + (255,))
        if lean:
            shift = x0 + lean * y0 - extra - start
            with closing(tile.transform((x1 - x0, y1 - y0), Image.Transform.AFFINE,
                                        (1, lean, shift, 0, 1, 0), Image.Resampling.BICUBIC)) as italic:
                image.paste(italic, position, italic)
        else:
            image.paste(tile, position, tile)


def solid_masks(marks):
    """A solid mask is a stricter mosaic. Existing release guards must recognize it."""
    return [m for m in marks or () if m.get('type') == 'mosaic' and m.get('solid')]


def paint_solid(image, masks):
    """Replace the actual pixels, including alpha. The rectangle's end is exclusive."""
    width, height = image.size
    ink = (0, 0, 0, 255) if image.mode == 'RGBA' else (0, 0, 0)
    for mark in masks:
        x, y, r, b = _bounds(mark)
        if x >= r or y >= b:
            continue
        left, top = max(0, math.floor(x * width)), max(0, math.floor(y * height))
        right, bottom = min(width, math.ceil(r * width)), min(height, math.ceil(b * height))
        if left < right and top < bottom:
            image.paste(ink, (left, top, right, bottom))


def _draw_marks(base, marks, *, in_place=False):
    image = base if in_place else base.copy()
    width, height = image.size
    scale = min(width, height)
    masks = solid_masks(marks)
    # Pixelation can otherwise mix a secret into neighbouring, unmasked blocks.
    paint_solid(image, masks)
    for mark in marks:
        kind = mark.get('type')
        if kind == 'mosaic' and mark.get('solid'):
            continue
        color = ImageColor.getrgb(mark.get('color', RED))
        stroke = max(1, round(mark.get('stroke', 0.006) * scale))
        draw = ImageDraw.Draw(image, 'RGBA')
        position = (round(mark.get('x', 0) * width), round(mark.get('y', 0) * height))
        if kind in ('rect', 'ellipse', 'mosaic'):
            x1, y1, x2, y2 = _bounds(mark)
            if kind == 'mosaic':
                # Round outwards so neither recropping nor scaling can drop an edge pixel.
                left, top = max(0, math.floor(x1 * width)), max(0, math.floor(y1 * height))
                right, bottom = min(width, math.ceil(x2 * width)), min(height, math.ceil(y2 * height))
                if left >= right or top >= bottom:
                    continue
                # Group layout projections may leave a mark far outside the current viewport.
                block = max(3, math.ceil(mark.get('block', 0.026) * scale))
                size = right - left, bottom - top
                cells = tuple(max(1, math.ceil(edge / block)) for edge in size)
                with closing(image.resize(cells, Image.Resampling.BOX, box=(left, top, right, bottom))) as small:
                    with closing(small.resize(size, Image.Resampling.NEAREST)) as blurred:
                        image.paste(blurred, (left, top))
                continue
            box = (round(x1 * width), round(y1 * height), round(x2 * width), round(y2 * height))
            if box[0] == box[2] or box[1] == box[3]:
                continue
            shape = draw.rectangle if kind == 'rect' else draw.ellipse
            fill = color + (55,) if mark.get('fill') else None
            shape(box, fill=fill, outline=color + (255,), width=stroke)
        elif kind in ('line', 'arrow'):
            end = (round(mark['x2'] * width), round(mark['y2'] * height))
            draw.line((position, end), fill=color + (255,), width=stroke)
            distance = math.hypot(end[0] - position[0], end[1] - position[1])
            if kind == 'arrow' and distance > 0:
                angle = math.atan2(end[1] - position[1], end[0] - position[0])
                length = min(distance * 0.6, max(8, stroke * 3.4))
                sides = [(end[0] - length * math.cos(angle + side * 0.48),
                          end[1] - length * math.sin(angle + side * 0.48)) for side in (-1, 1)]
                draw.polygon([end, *sides], fill=color + (255,))
        elif kind in ('pen', 'highlight'):
            points = [(round(x * width), round(y * height)) for x, y in map(_xy, mark.get('points', []))]
            if not points:
                continue
            # A single mask keeps highlighter ink at uniform opacity even where it overlaps itself.
            opacity = 92 if kind == 'highlight' else 255
            mask = Image.new('L', image.size)
            ink = ImageDraw.Draw(mask)
            if len(points) > 1:
                ink.line(points, fill=opacity, width=stroke, joint='curve')
            radius = (stroke - 1) / 2
            for x, y in (points[0], points[-1]):
                ink.ellipse((x - radius, y - radius, x + radius, y + radius), fill=opacity)
            image.paste(color, (0, 0, width, height), mask)
        elif kind == 'number':
            radius = max(6, round(mark.get('radius', 0.029) * scale))
            x, y = position
            draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                         fill=color + (255,), outline=(255, 255, 255, 255), width=max(1, round(radius * 0.11)))
            font = annotation_font('微软雅黑', max(9, round(radius * 1.2)), True)
            number = str(mark.get('number', 1))
            if len(number) > 2:
                font = annotation_font('微软雅黑', max(7, round(radius * 0.9)), True)
            draw.text(position, number, fill=(255, 255, 255, 255), font=font, anchor='mm')
        elif kind == 'text':
            _draw_text(image, mark, position, scale)
    paint_solid(image, masks)
    return image


def flatten(source, marks, output):
    """Write the marked PNG with the source's natural size and EXIF orientation."""
    with closing(_read_image(source)) as image:
        _draw_marks(image, marks, in_place=True)
        image.save(output, format='PNG')
    return output


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def _segment_distance(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    magnitude = dx * dx + dy * dy
    part = _clamp(((px - x1) * dx + (py - y1) * dy) / magnitude) if magnitude else 0
    return math.hypot(px - x1 - part * dx, py - y1 - part * dy)


class _OptionSlider(tk.Canvas):
    """Single-line native control with a pictured scale, numeric value and keyboard input."""

    def __init__(self, parent, variable, minimum, maximum, *, width, scale, kind, color=None):
        super().__init__(parent, width=round(width * scale), height=round(28 * scale), bg=T.PAPER,
                         highlightthickness=1, highlightcolor=T.FOCUS, highlightbackground=T.BORDER,
                         bd=0, takefocus=True, cursor='hand2')
        self.variable = variable
        self.minimum, self.maximum = minimum, maximum
        self.kind, self.color, self.scale = kind, color or T.FOCUS, scale
        self._watch = variable.trace_add('write', self._redraw)
        self.bind('<Configure>', self._redraw)
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<B1-Motion>', self._slide)
        jump = max(1, round((maximum - minimum) / 8))
        for key, offset in (('Left', -1), ('Down', -1), ('Right', 1), ('Up', 1),
                            ('Prior', jump), ('Next', -jump)):
            self.bind(f'<{key}>', lambda _event, delta=offset: self._set(self.value() + delta))
        self.bind('<Home>', lambda _event: self._set(minimum))
        self.bind('<End>', lambda _event: self._set(maximum))

    def value(self):
        try:
            return _clamp(int(self.variable.get()), self.minimum, self.maximum)
        except ValueError:
            return self.minimum

    def set_color(self, color):
        self.color = color
        self._redraw()

    def _set(self, value):
        self.variable.set(str(_clamp(round(value), self.minimum, self.maximum)))
        return 'break'

    def _ends(self):
        width = max(self.winfo_width(), 1)
        lead = round((18 if self.kind == 'font' else 9) * self.scale)
        return lead, max(lead + 1, width - round(30 * self.scale))

    def _press(self, event):
        self.focus_set()
        return self._slide(event)

    def _slide(self, event):
        left, right = self._ends()
        position = _clamp((event.x - left) / (right - left))
        return self._set(self.minimum + position * (self.maximum - self.minimum))

    def _redraw(self, *_event):
        height, width = self.winfo_height(), self.winfo_width()
        if width <= 2 or height <= 2:
            return
        self.delete('all')
        left, right = self._ends()
        middle = height // 2
        radius = max(5, round(5.5 * self.scale))
        value = self.value()
        fraction = (value - self.minimum) / (self.maximum - self.minimum)
        x = left + (right - left) * fraction
        if self.kind == 'stroke':
            depth = round(7.5 * self.scale)
            self.create_polygon(left, middle - 1, right, middle - depth, right, middle + depth,
                                left, middle + 1, fill=self.color, outline=T.MUTED)
        elif self.kind == 'mosaic':
            self.create_line(left, middle, right, middle, width=2, fill=T.BORDER)
            for number in range(5):
                midpoint = left + (right - left) * number / 4
                cell = round((1.5 + number) * self.scale)
                self.create_rectangle(midpoint - cell, middle - cell, midpoint + cell, middle + cell,
                                      fill=T.FOCUS if number % 2 else T.GRID, outline='')
        else:
            self.create_text(round(9 * self.scale), middle, text='A', fill=T.MUTED,
                             font=('Microsoft YaHei UI', 9, 'bold'))
            self.create_line(left, middle, right, middle, width=max(2, round(2 * self.scale)), fill=T.BORDER)
            self.create_line(left, middle, x, middle, width=max(2, round(2 * self.scale)), fill=T.FOCUS)
        self.create_oval(x - radius, middle - radius, x + radius, middle + radius,
                         fill=T.PAPER, outline=T.INK, width=max(2, round(1.3 * self.scale)), tags=('slider-thumb',))
        tip = max(1, round(2 * self.scale))
        self.create_oval(x - tip, middle - tip, x + tip, middle + tip, fill=T.FOCUS, outline='')
        self.create_text(width - round(12 * self.scale), middle, text=str(value), fill=T.INK,
                         font=('Microsoft YaHei UI', 9, 'bold'), tags=('slider-value',))

    def destroy(self):
        self.variable.trace_remove('write', self._watch)
        super().destroy()


class AnnotationCanvas(tk.Frame):
    def __init__(self, parent, on_change=None, on_reference=None, *, allocate_number=None, toolbar_parent=None):
        super().__init__(parent, bg=T.PAPER, borderwidth=0)
        self.on_change = on_change
        self.on_reference = on_reference
        self.allocate_number = allocate_number
        self.source_path = None
        self.timeline_key = None
        self.source = self.base = self.photo = None
        self.marks, self.past, self.future = [], [], []
        self.timelines = OrderedDict()
        self.gesture = self.selected = self.reference = None
        self.repaint_job = self.reference_job = None
        self.editable = False
        self.compact = False
        self.toolbar_parent = toolbar_parent if toolbar_parent is not None else self
        self.toolbar_host = None
        self.tool = 'rect'
        self.color = RED
        self.zoom = 1
        self.origin = (0, 0)
        self.draw_size = (1, 1)
        self.fit_scale = 1.0
        self.empty_text = '右键粘贴截图或添加文件'
        self._tooltip = self._tooltip_job = None
        self._build()
        self._update_tools()
        self._request_repaint()

    def _button(self, parent, text, command, *, foreground=None):
        return action_button(parent, text=tr(text), command=command, foreground=foreground,
                             font=('Microsoft YaHei UI', 9), pady=4, padx=5)

    def _icon_button(self, parent, key, text, command, *, size=None, hit_size=None):
        size = size if size is not None else self.icon_size
        for state, color in (('normal', T.INK), ('selected', T.FOCUS), ('disabled', T.DISABLED)):
            self.tool_icons[key, state] = ImageTk.PhotoImage(_tool_icon(key, color, size), master=self)
        button = self._button(parent, text, command)
        hit_size = hit_size if hit_size is not None else self.preferred_tool_hit
        button.configure(compound='none', width=hit_size, height=hit_size)
        self._set_icon_state(button, key, 'normal')
        self._add_tooltip(button, text)
        return button

    def _add_tooltip(self, button, text):
        button.bind('<Enter>', lambda _event: self._schedule_tooltip(button, text), add='+')
        for gesture in ('<Leave>', '<ButtonPress>', '<Unmap>', '<Destroy>'):
            button.bind(gesture, self._hide_tooltip, add='+')

    def _schedule_tooltip(self, button, text):
        self._hide_tooltip()
        self._tooltip_job = self.after(470, lambda: self._show_tooltip(button, text))

    def _show_tooltip(self, button, text):
        self._tooltip_job = None
        if not self._tools_visible() or not button.winfo_ismapped():
            return
        tip = tk.Toplevel(button)
        tip.withdraw()
        tip.overrideredirect(True)
        tip.attributes('-topmost', True)
        tk.Label(tip, text=tr(text), bg=T.HEADER, fg=T.HEADER_INK, padx=8, pady=4,
                 font=('Microsoft YaHei UI', 9)).pack()
        tip.update_idletasks()
        left = button.winfo_rootx()
        top = button.winfo_rooty() + button.winfo_height() + 3
        tip.geometry(f'{left:+d}{top:+d}')
        tip.deiconify()
        self._tooltip = tip

    def _hide_tooltip(self, _event=None):
        if self._tooltip_job is not None:
            self.after_cancel(self._tooltip_job)
            self._tooltip_job = None
        if self._tooltip is not None:
            self._tooltip.destroy()
            self._tooltip = None

    def _build(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.ui_scale = max(1.0, self.winfo_fpixels('1i') / 96)
        self.icon_size = max(21, round(21 * self.ui_scale))
        self.preferred_tool_hit = max(34, round(28 * self.ui_scale))
        self._toolbar_hit_width = self.preferred_tool_hit
        self.tool_icons = {}
        first = self.toolbar = tk.Frame(self.toolbar_parent, bg=T.PAPER, padx=6, pady=4)
        self.tool_buttons = {}
        for key, title in TOOLS:
            button = self._icon_button(first, key, title, lambda tool=key: self._choose_tool(tool))
            button.pack(side='left', padx=(0, 1))
            self.tool_buttons[key] = button
        self.redo_button = self._icon_button(first, 'redo', '重做（Ctrl+Y）', self.redo)
        self.redo_button.pack(side='right')
        self.undo_button = self._icon_button(first, 'undo', '撤销（Ctrl+Z）', self.undo)
        self.undo_button.pack(side='right')
        self.toolbar.bind('<Configure>', self._layout_toolbar, add='+')

        second = self.options_bar = tk.Frame(self.toolbar_parent, bg=T.SOFT, padx=6, pady=4,
                                             highlightbackground=T.BORDER, highlightthickness=1)
        self.zoom_actions = tk.Frame(second, bg=T.SOFT)
        self.zoom_in = self._button(self.zoom_actions, '＋', lambda: self._step_zoom(1))
        self.zoom_in.pack(side='right')
        self.zoom_label = self._button(self.zoom_actions, '适应', lambda: self._set_zoom(1))
        self.zoom_label.pack(side='right')
        self.zoom_out = self._button(self.zoom_actions, '−', lambda: self._step_zoom(-1))
        self.zoom_out.pack(side='right')
        tk.Frame(second, bg=T.SOFT, width=1, height=round(32 * self.ui_scale)).pack(side='left')
        self.option_slot = tk.Frame(second, bg=T.SOFT)
        self.option_slot.pack(side='left', fill='x', expand=True)
        self._build_options()
        self.options_bar.bind('<Configure>', self._layout_options, add='+')
        self.standard.bind('<Configure>', self._layout_options, add='+')
        self._mount_toolbar_rows()

        viewport = tk.Frame(self, bg=T.BG)
        viewport.grid(row=2, column=0, sticky='nsew')
        viewport.columnconfigure(0, weight=1)
        viewport.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(viewport, bg=T.BG, bd=0, highlightthickness=0,
                                width=160, height=100, takefocus=True, xscrollincrement=1, yscrollincrement=1)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.horizontal = ttk.Scrollbar(viewport, orient='horizontal', command=self.canvas.xview)
        self.vertical = ttk.Scrollbar(viewport, orient='vertical', command=self.canvas.yview)
        self.horizontal.grid(row=1, column=0, sticky='ew')
        self.vertical.grid(row=0, column=1, sticky='ns')
        self.canvas.configure(xscrollcommand=self.horizontal.set, yscrollcommand=self.vertical.set)
        self.canvas.bind('<Configure>', lambda _event: self._request_repaint())
        self.canvas.bind('<ButtonPress-1>', self._start)
        self.canvas.bind('<B1-Motion>', self._drag)
        self.canvas.bind('<ButtonRelease-1>', self._finish)
        self.canvas.bind('<Double-Button-1>', self._double_click)
        self.canvas.bind('<Motion>', self._hover_canvas)
        self.canvas.bind('<ButtonPress-2>', lambda event: self.canvas.scan_mark(event.x, event.y))
        self.canvas.bind('<B2-Motion>', lambda event: self.canvas.scan_dragto(event.x, event.y, gain=1))
        self.canvas.bind('<MouseWheel>', self._wheel)
        self.canvas.bind('<Control-z>', lambda _event: self._shortcut(self.undo))
        self.canvas.bind('<Control-y>', lambda _event: self._shortcut(self.redo))
        self.canvas.bind('<Control-Shift-Z>', lambda _event: self._shortcut(self.redo))
        self.canvas.bind('<Delete>', self._delete_selection)
        self.canvas.bind('<Escape>', self._cancel_gesture)

    def _build_options(self):
        self.standard = tk.Frame(self.option_slot, bg=T.SOFT)
        self.text_options = tk.Frame(self.option_slot, bg=T.SOFT)
        self.mosaic_options = tk.Frame(self.option_slot, bg=T.SOFT)
        self.option_layout = None
        self.option_controls = ()
        self.width_value = tk.StringVar(self, '3')
        self.block_value = tk.StringVar(self, '14')
        self.font_names = {tr(family): family for family in FONTS}
        self.font_value = tk.StringVar(self, tr('微软雅黑'))
        self.size_value = tk.StringVar(self, '22')
        self.filled = tk.BooleanVar(self, False)
        self.bold = tk.BooleanVar(self, False)
        self.italic = tk.BooleanVar(self, False)
        self.outlined = tk.BooleanVar(self, True)
        self.width_entry = _OptionSlider(self.standard, self.width_value, 1, 32, width=102,
                                         scale=self.ui_scale, kind='stroke', color=self.color)
        self.width_entry.pack(side='left', padx=(0, 5))
        self._add_tooltip(self.width_entry, '线宽（可用方向键调节）')
        self.stroke_modes = tk.Frame(self.standard, bg=T.SOFT)
        self.stroke_buttons = {}
        self.stroke_keys = {False: 'shape-outline', True: 'shape-filled'}
        chip_size = round(19 * self.ui_scale)
        mode_hit = max(28, round(27 * self.ui_scale))
        for filled, text in ((False, '描边形状'), (True, '填充形状')):
            button = self._icon_button(self.stroke_modes, self.stroke_keys[filled], text,
                                       lambda choice=filled: self._set_fill(choice), size=chip_size, hit_size=mode_hit)
            button.pack(side='left', padx=(0, 2))
            self.stroke_buttons[filled] = button
        self._set_fill(False)
        self.solid = tk.BooleanVar(self, False)
        self.mask_buttons = {}
        for mode, label in ((False, '像素块'), (True, '实心遮挡')):
            choice = tk.Radiobutton(self.mosaic_options, text=tr(label), variable=self.solid,
                                    value=mode, command=self._mask_options,
                                    font=('Microsoft YaHei UI', 9, 'bold'), fg=T.INK, bg=T.SOFT,
                                    selectcolor=T.SELECTED, activebackground=T.SELECTED_HOVER,
                                    activeforeground=T.INK, highlightthickness=0, relief='flat',
                                    offrelief='flat', borderwidth=0, padx=7, pady=4,
                                    indicatoron=False, cursor='hand2')
            choice.pack(side='left', padx=(0, 3))
            self.mask_buttons[mode] = choice
        self._add_tooltip(self.mask_buttons[True], '新画的区域将被纯黑色覆盖，原件保留在工作区。')
        self.solid_hint = tk.Label(self.mosaic_options, text=tr('纯黑 · 不透明'), bg=T.SOFT, fg=T.MUTED,
                                   font=('Microsoft YaHei UI', 9))
        self.block_entry = _OptionSlider(self.mosaic_options, self.block_value, 4, 64, width=123,
                                         scale=self.ui_scale, kind='mosaic')
        self._mask_options()
        self._add_tooltip(self.block_entry, '马赛克像素块大小（可用方向键调节）')
        self.font_entry = ttk.Combobox(self.text_options, values=list(self.font_names), textvariable=self.font_value,
                                       width=14 if get_language() == 'en' else 6, state='readonly',
                                       font=('Microsoft YaHei UI', 9))
        self.font_entry.pack(side='left', padx=(0, 4), ipady=2)
        self._add_tooltip(self.font_entry, '字体')
        self.size_entry = _OptionSlider(self.text_options, self.size_value, 8, 128, width=83,
                                        scale=self.ui_scale, kind='font')
        self.size_entry.pack(side='left', padx=(0, 4))
        self._add_tooltip(self.size_entry, '字号（可用方向键调节）')
        self.text_style = {}
        style_hit = max(23, round(23 * self.ui_scale))
        for key, label, variable in (('font-bold', '文字加粗', self.bold), ('font-italic', '文字斜体', self.italic),
                                     ('font-outline', '文字描边', self.outlined)):
            button = self._icon_button(self.text_options, key, label,
                                       lambda option=variable: option.set(not option.get()),
                                       size=chip_size, hit_size=style_hit)
            button.pack(side='left', padx=(0, 1))
            self.text_style[key] = (button, variable)
            variable.trace_add('write', self._update_text_style)
        self._update_text_style()

        self.palette = tk.Frame(self.option_slot, bg=T.SOFT)
        self.swatches = {}
        self.color_icons = {}
        self.swatch_size = round(14 * self.ui_scale)
        self.current_chip_size = round(32 * self.ui_scale)
        self._current_chip_color = self.color
        self._current_chip_photo = ImageTk.PhotoImage(_color_swatch(self.color, self.current_chip_size, current=True),
                                                      master=self)
        self.custom_color = self._button(self.palette, '当前颜色，打开自定义颜色', self._more_colors)
        self.custom_color.configure(bg=T.SOFT, image=self._current_chip_photo, compound='none', width=self.current_chip_size,
                                    height=self.current_chip_size)
        self.custom_color.pack(side='left', padx=(0, 4))
        self._add_tooltip(self.custom_color, '当前颜色，点击选取自定义颜色')
        square_grid = tk.Frame(self.palette, bg=T.SOFT)
        square_grid.pack(side='left')
        colors = ((RED, '珊瑚红'), ('#ec8618', '橙色'), ('#d48612', '琥珀黄'), ('#25865d', '绿色'),
                  ('#3f62dc', '蓝色'), ('#9d52af', '紫色'), ('#39a9bd', '湖蓝'), ('#24332f', '墨黑'),
                  ('#73837a', '灰色'), ('#ffffff', '白色'))
        for index, (color, name) in enumerate(colors):
            for selected in (False, True):
                icon = _color_swatch(color, self.swatch_size, selected)
                self.color_icons[color, selected] = ImageTk.PhotoImage(icon, master=self)
            button = self._button(square_grid, name, lambda choice=color: self._select_color(choice))
            hit_size = self.swatch_size + max(1, round(2 * self.ui_scale))
            button.configure(bg=T.SOFT, image=self.color_icons[color, False], compound='none',
                             width=hit_size, height=hit_size)
            row, column = divmod(index, 5)
            button.grid(row=row, column=column)
            self.swatches[color] = button
            self._add_tooltip(button, name)

    def _layout_toolbar(self, event):
        tools = (*self.tool_buttons.values(), self.undo_button, self.redo_button)
        room = event.width - 12 - len(self.tool_buttons)
        target = min(self.preferred_tool_hit, max(self.icon_size, room // len(tools)))
        if target == self._toolbar_hit_width:
            return
        self._toolbar_hit_width = target
        for tool in tools:
            tool.configure(width=target)

    def _layout_options(self, _event=None):
        visible = self.option_controls
        available = self.options_bar.winfo_width() - 20
        if not self.compact:
            available -= self.zoom_actions.winfo_reqwidth()
        requested = sum(control.winfo_reqwidth() + 6 for control in visible)
        stacked = not self.compact and len(visible) > 1 and available > 0 and requested > available
        layout = (visible, stacked)
        if layout == self.option_layout:
            return
        self.option_layout = layout
        for pane in (self.standard, self.text_options, self.mosaic_options, self.palette):
            pane.pack_forget()
        for index, control in enumerate(visible):
            if stacked:
                control.pack(side='top', anchor='w', pady=(2 if index else 0, 0))
            else:
                control.pack(side='left', padx=(0, 5))

    def _mask_options(self):
        self.block_entry.pack_forget()
        self.solid_hint.pack_forget()
        active = self.solid.get()
        for mode, button in self.mask_buttons.items():
            button.configure(fg=T.FOCUS if mode == active else T.INK)
        (self.solid_hint if active else self.block_entry).pack(side='left', padx=(3, 0))

    def _set_fill(self, filled):
        self.filled.set(filled)
        for is_fill, button in self.stroke_buttons.items():
            active = is_fill == filled
            key = self.stroke_keys[is_fill]
            self._set_icon_state(button, key, 'selected' if active else 'normal')

    def _update_text_style(self, *_change):
        for key, (button, variable) in self.text_style.items():
            active = variable.get()
            self._set_icon_state(button, key, 'selected' if active else 'normal')

    def _set_icon_state(self, button, key, icon_state):
        set_action_images(button, self.tool_icons[key, icon_state], self.tool_icons[key, 'selected'])

    def _label(self, parent, label):
        tk.Label(parent, text=tr(label), bg=T.SOFT, fg=T.MUTED,
                 font=('Microsoft YaHei UI', 9)).pack(side='left', padx=(1, 5))

    def _choose_tool(self, name):
        self.tool = name
        self.selected = None
        self._update_tools()
        self._request_repaint()

    def _select_color(self, value):
        self.color = value
        for color, swatch in self.swatches.items():
            swatch.configure(image=self.color_icons[color, color == value])
        if self._current_chip_color != value:
            icon = _color_swatch(value, self.current_chip_size, current=True)
            self._current_chip_photo = ImageTk.PhotoImage(icon, master=self)
            self.custom_color.configure(image=self._current_chip_photo)
            self.width_entry.set_color(value)
            self._current_chip_color = value

    def _more_colors(self):
        _, chosen = colorchooser.askcolor(self.color, parent=self.winfo_toplevel(), title=tr('选择标注颜色'))
        if chosen:
            self._select_color(chosen)

    def _update_tools(self):
        available = self.source is not None and self.editable
        for name, button in self.tool_buttons.items():
            active = available and name == self.tool
            icon_state = 'selected' if active else 'normal' if available else 'disabled'
            button.configure(state='normal' if available else 'disabled')
            self._set_icon_state(button, name, icon_state)
        for name, button, history in (('undo', self.undo_button, self.past), ('redo', self.redo_button, self.future)):
            state = 'normal' if available and history else 'disabled'
            button.configure(state=state)
            self._set_icon_state(button, name, state)
        for control in (self.zoom_in, self.zoom_out, self.zoom_label):
            control.configure(state='normal' if self.source is not None else 'disabled')
        self.canvas.configure(cursor='crosshair' if available and self.tool != 'select' else 'arrow')
        self.stroke_modes.pack_forget()
        controls = []
        if available:
            if self.tool in ('rect', 'ellipse'):
                self.stroke_modes.pack(side='left', padx=(0, 3))
            if self.tool == 'mosaic':
                controls.append(self.mosaic_options)
            elif self.tool == 'text':
                controls.append(self.text_options)
            elif self.tool not in ('select', 'erase', 'number'):
                controls.append(self.standard)
            if self.tool not in ('mosaic', 'select', 'erase'):
                controls.append(self.palette)
        self.option_controls = tuple(controls)
        self._layout_options()
        self._select_color(self.color)

    def _tools_visible(self):
        return not self.compact or self.toolbar_host is not None

    def _mount_toolbar_rows(self):
        if self.compact:
            self.zoom_actions.pack_forget()
        elif self.zoom_actions.winfo_manager() != 'pack':
            self.zoom_actions.pack(side='right', before=self.option_slot, padx=(4, 0))
        for index, row in enumerate((self.toolbar, self.options_bar)):
            manager = row.winfo_manager()
            if manager == 'grid':
                row.grid_forget()
            elif manager == 'pack':
                row.pack_forget()
            if not self.compact:
                row.grid(in_=self, row=index, column=0, sticky='ew')
                row.lift()
            elif self.toolbar_host is not None:
                row.pack(in_=self.toolbar_host, side='top', fill='x')
                row.lift()
        self._layout_options()

    def set_compact(self, active, toolbar_host=None):
        """Move the tools to a shared compact host, or hide them if no host is provided."""
        active = bool(active)
        host = toolbar_host if active else None
        if active == self.compact and host is self.toolbar_host:
            return
        self.compact = active
        self.toolbar_host = host
        self._hide_tooltip()
        self._mount_toolbar_rows()
        for widget in (self.horizontal, self.vertical):
            if active:
                widget.grid_remove()
            else:
                widget.grid()
        self._request_repaint()

    def destroy(self):
        self._hide_tooltip()
        if self.toolbar_parent is not self:
            for row in (self.toolbar, self.options_bar):
                if row.winfo_exists():
                    row.destroy()
        for job in (self.repaint_job, self.reference_job):
            if job is not None:
                self.after_cancel(job)
        for image in (self.source, self.base):
            if image is not None:
                image.close()
        super().destroy()

    def forget_history(self, issue_id):
        """Forget the issue's attachment and group histories on explicit discard."""
        def belongs(key):
            return key and isinstance(key[1], tuple) and key[1] and key[1][0] == issue_id

        for key in list(self.timelines):
            if belongs(key):
                del self.timelines[key]
        if belongs(self.timeline_key):
            self.past, self.future = [], []
            self.marks = deepcopy(self.marks)  # Invalidate pending text edits.
            self.gesture = self.selected = self.reference = None
            self._update_tools()
            self._request_repaint()

    def load(self, path, marks=None, editable=True, *, history_key=None):
        """Load an attachment. Loading the same unchanged attachment retains undo history."""
        next_path = os.fspath(path) if path else None
        next_key = (next_path, history_key, _source_revision(next_path)) if next_path else None
        next_marks = deepcopy(marks or [])
        if next_key == self.timeline_key and next_marks == self.marks:
            if self.gesture:
                self.gesture = None
                self._request_repaint()
            self.editable = editable
            self._update_tools()
            return
        source = self.source
        if next_path != self.source_path or (next_key and next_key[-1] != self.timeline_key[-1]):
            source = _read_image(next_path) if next_path else None
            if self.source is not None:
                self.source.close()
        if self.timeline_key and (self.past or self.future):
            self.timelines[self.timeline_key] = (self.marks, self.past, self.future)
            self.timelines.move_to_end(self.timeline_key)
            if len(self.timelines) > 16:
                self.timelines.popitem(last=False)
        previous = self.timelines.pop(next_key, None)
        self.source_path, self.source = next_path, source
        self.timeline_key = next_key
        self.base = self.photo = None
        self.marks, self.past, self.future = next_marks, [], []
        if previous and previous[0] == next_marks:
            self.past, self.future = previous[1:]
        self.gesture = self.selected = self.reference = None
        self.editable = editable
        self.zoom = 1
        self.zoom_label.configure(text=tr('适应'))
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self._update_tools()
        self._request_repaint()

    def set_empty_text(self, text):
        self.empty_text = text
        if self.source is None:
            self._request_repaint()

    def get_marks(self):
        return deepcopy(self.marks)

    def _commit(self, marks):
        if not self.editable or marks == self.marks:
            return
        self.past.append(self.marks)
        self.past = self.past[-80:]
        self.future.clear()
        self.marks = marks
        self._changed()

    def _changed(self):
        self._update_tools()
        self._request_repaint()
        if self.on_change:
            self.on_change(self.get_marks())

    def undo(self):
        if self.editable and self.past:
            self.gesture = self.selected = None
            self.future.append(self.marks)
            self.marks = self.past.pop()
            self._changed()

    def redo(self):
        if self.editable and self.future:
            self.gesture = self.selected = None
            self.past.append(self.marks)
            self.marks = self.future.pop()
            self._changed()

    def _shortcut(self, action):
        action()
        return 'break'

    def _delete_selection(self, _event):
        if self.editable and self.selected is not None:
            self.gesture = None
            index, self.selected = self.selected, None
            self._commit([mark for i, mark in enumerate(self.marks) if i != index])
        return 'break'

    def _cancel_gesture(self, _event):
        self.gesture = self.selected = None
        self._request_repaint()

    def _set_zoom(self, scale):
        if self.source is None or scale == self.zoom:
            return
        self.zoom = scale
        self.zoom_label.configure(text=tr('适应') if scale == 1 else f'{scale:.0%}')
        if scale <= 1:
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)
        self._request_repaint()

    def _step_zoom(self, direction):
        index = ZOOMS.index(self.zoom)
        self._set_zoom(ZOOMS[_clamp(index + direction, 0, len(ZOOMS) - 1)])

    def _wheel(self, event):
        if not event.delta:
            return 'break'
        direction = 1 if event.delta > 0 else -1
        if event.state & 0x0004:
            self._step_zoom(direction)
        elif event.state & 0x0001:
            self.canvas.xview_scroll(-direction * 56, 'units')
        else:
            self.canvas.yview_scroll(-direction * 56, 'units')
        return 'break'

    def _request_repaint(self):
        if self.repaint_job is None:
            self.repaint_job = self.after_idle(self._repaint)

    def _repaint(self):
        self.repaint_job = None
        canvas = self.canvas
        view_width, view_height = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
        canvas.delete('all')
        if self.source is None:
            canvas.configure(scrollregion=(0, 0, view_width, view_height))
            canvas.create_text(view_width / 2, view_height / 2, text=tr(self.empty_text), fill=T.MUTED,
                               width=max(1, view_width - 30), justify='center', font=('Microsoft YaHei UI', 11))
            return

        width, height = self.source.size
        self.fit_scale = min(max(1, view_width - 26) / width, max(1, view_height - 24) / height, 2.0)
        scale = min(self.fit_scale * self.zoom, 4600 / max(width, height))
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        self.draw_size = size
        if self.base is None or self.base.size != size:
            self.base = self.source.resize(size, Image.Resampling.LANCZOS)
        self.origin = (max(12, (view_width - size[0]) // 2), max(11, (view_height - size[1]) // 2))
        x, y = self.origin
        canvas.configure(scrollregion=(0, 0, max(x + size[0] + 12, view_width), max(y + size[1] + 11, view_height)))
        marks = self.marks
        draft = self.gesture and self.gesture.get('draft')
        if self.gesture and self.gesture['kind'] == 'erase':
            marks = [mark for i, mark in enumerate(marks) if i not in self.gesture['indices']]
        elif draft and self.gesture['kind'] in ('select', 'resize'):
            marks = [draft if i == self.selected else mark for i, mark in enumerate(marks)]
        elif draft:
            marks = [*marks, draft]
        rendered = _draw_marks(self.base, marks)
        self.photo = ImageTk.PhotoImage(rendered, master=canvas)
        canvas.create_rectangle(x - 1, y - 1, x + size[0], y + size[1], outline=T.BORDER, fill=T.PAPER)
        canvas.create_image(x, y, anchor='nw', image=self.photo)
        if self.selected is not None and self.selected < len(marks):
            self._outline(marks[self.selected], T.FOCUS, handles=self.tool == 'select' and self.editable and self._tools_visible())
        if self.reference is not None:
            for mark in marks:
                if mark.get('type') == 'number' and mark.get('number') == self.reference:
                    self._outline(mark, T.FOCUS)
                    break

    def _selection_bounds(self, mark):
        width, height = self.draw_size
        kind = mark.get('type')
        if kind == 'number':
            radius = max(6, mark.get('radius', 0.029) * min(width, height))
            x, y = mark['x'], mark['y']
            return tuple(map(_clamp, (x - radius / width, y - radius / height,
                                     x + radius / width, y + radius / height)))
        left, top, right, bottom = _bounds(mark)
        if kind in ('pen', 'highlight'):
            margin = max(3, mark.get('stroke', 0.006) * min(width, height) / 2 + 2)
            return tuple(map(_clamp, (left - margin / width, top - margin / height,
                                      right + margin / width, bottom + margin / height)))
        return left, top, right, bottom

    def _handles(self, mark):
        kind = mark['type']
        if kind in ('line', 'arrow'):
            return {'start': (mark['x'], mark['y']), 'end': (mark['x2'], mark['y2'])}
        left, top, right, bottom = self._selection_bounds(mark)
        handles = {'nw': (left, top), 'ne': (right, top), 'se': (right, bottom), 'sw': (left, bottom)}
        if kind in ('rect', 'ellipse', 'mosaic'):
            center_x, center_y = (left + right) / 2, (top + bottom) / 2
            handles.update(n=(center_x, top), e=(right, center_y), s=(center_x, bottom), w=(left, center_y))
        return handles

    def _outline(self, mark, color, handles=False):
        width, height = self.draw_size
        ox, oy = self.origin
        if mark.get('type') == 'number' and not handles:
            radius = max(6, mark.get('radius', 0.029) * min(width, height)) + 5
            x, y = ox + mark['x'] * width, oy + mark['y'] * height
            box = (x - radius, y - radius, x + radius, y + radius)
            self.canvas.create_oval(*box, outline=T.BG, width=4)
            self.canvas.create_oval(*box, outline=color, width=2)
        else:
            left, top, right, bottom = self._selection_bounds(mark)
            if mark['type'] not in ('line', 'arrow') or not handles:
                box = (ox + left * width, oy + top * height, ox + right * width, oy + bottom * height)
                self.canvas.create_rectangle(*box, outline=T.BG, width=3, dash=(4, 2))
                self.canvas.create_rectangle(*box, outline=color, width=1, dash=(4, 2), tags=('selection-outline',))
        if handles:
            radius = max(4, round(self.icon_size / 5))
            for key, (px, py) in self._handles(mark).items():
                x, y = ox + px * width, oy + py * height
                self.canvas.create_rectangle(x - radius, y - radius, x + radius, y + radius,
                                             fill=T.PAPER, outline=color, width=2, tags=('resize-handle', f'handle-{key}'))

    def _hit_handle(self, point):
        if self.selected is None or not self._tools_visible():
            return None
        if self.selected >= len(self.marks):
            return None
        width, height = self.draw_size
        radius = max(7, round(self.icon_size / 3))
        candidates = self._handles(self.marks[self.selected])
        if not candidates:
            return None
        x, y = point
        distances = {handle: math.hypot((hx - x) * width, (hy - y) * height)
                     for handle, (hx, hy) in candidates.items()}
        nearest = min(distances, key=distances.get)
        return nearest if distances[nearest] <= radius else None

    def highlight_reference(self, number):
        """Highlight and reveal a numbered badge in the current attachment."""
        for mark in self.marks:
            if mark.get('type') == 'number' and mark.get('number') == number:
                self.reference = number
                if self.reference_job is not None:
                    self.after_cancel(self.reference_job)
                self.reference_job = self.after(1800, self._clear_reference)
                self._reveal(mark['x'], mark['y'])
                self._request_repaint()
                return True
        return False

    def _clear_reference(self):
        self.reference_job = self.reference = None
        self._request_repaint()

    def _reveal(self, x, y):
        width, height = self.draw_size
        ox, oy = self.origin
        view_width, view_height = self.canvas.winfo_width(), self.canvas.winfo_height()
        px, py = ox + width * x, oy + height * y
        view_x, view_y = self.canvas.canvasx(0), self.canvas.canvasy(0)
        if not view_x + 20 <= px <= view_x + view_width - 20:
            self.canvas.xview_moveto(max(0, px - view_width / 2) / max(1, ox + width + 12))
        if not view_y + 20 <= py <= view_y + view_height - 20:
            self.canvas.yview_moveto(max(0, py - view_height / 2) / max(1, oy + height + 11))

    def _point(self, event, outside=False):
        x, y = self.origin
        width, height = self.draw_size
        px = (self.canvas.canvasx(event.x) - x) / width
        py = (self.canvas.canvasy(event.y) - y) / height
        if outside or (0 <= px <= 1 and 0 <= py <= 1):
            return (_clamp(px), _clamp(py))
        return None

    def _hit(self, point, numbers_only=False, extra=0, interiors=False):
        width, height = self.draw_size
        scale = min(width, height)
        px, py = point[0] * width, point[1] * height
        for index in range(len(self.marks) - 1, -1, -1):
            mark = self.marks[index]
            kind = mark['type']
            tolerance = 6 + extra + mark.get('stroke', 0.006) * scale / 2
            if numbers_only and kind != 'number':
                continue
            if kind == 'number':
                distance = math.hypot(px - mark['x'] * width, py - mark['y'] * height)
                if distance <= max(6, mark.get('radius', 0.029) * scale) + extra + 3:
                    return index
                continue
            if kind in ('line', 'arrow', 'pen', 'highlight'):
                points = mark.get('points', []) if kind in ('pen', 'highlight') else [(mark['x'], mark['y']), (mark['x2'], mark['y2'])]
                points = [(x * width, y * height) for x, y in map(_xy, points)]
                segments = zip(points, points[1:] or points)
                if any(_segment_distance(px, py, *a, *b) <= tolerance for a, b in segments):
                    return index
                continue
            x1, y1, x2, y2 = _bounds(mark)
            left, top, right, bottom = x1 * width, y1 * height, x2 * width, y2 * height
            if not (left - tolerance <= px <= right + tolerance and top - tolerance <= py <= bottom + tolerance):
                continue
            if kind in ('text', 'mosaic') or mark.get('fill') or (interiors and kind == 'rect'):
                return index
            if kind == 'ellipse':
                rx, ry = max(1, (right - left) / 2), max(1, (bottom - top) / 2)
                dx, dy = (px - left - rx) / rx, (py - top - ry) / ry
                distance = math.hypot(dx, dy)
                if (interiors and distance <= 1) or abs(distance - 1) * min(rx, ry) <= tolerance:
                    return index
            elif min(abs(px - left), abs(px - right), abs(py - top), abs(py - bottom)) <= tolerance:
                return index
        return None

    def _number_reference(self, mark):
        number = mark.get('number')
        if number is not None:
            self.highlight_reference(number)
            if self.on_reference:
                self.on_reference(number)

    def _start(self, event):
        self.canvas.focus_set()
        if self.source is None or self.gesture:
            return
        point = self._point(event)
        if point is None:
            return
        if not self.editable:
            hit = self._hit(point, numbers_only=True)
            if hit is not None:
                self._number_reference(self.marks[hit])
            return
        if self.tool == 'number':
            hit = self._hit(point, numbers_only=True)
            if hit is not None:
                self._number_reference(self.marks[hit])
                return
            if self.allocate_number is not None:
                number = self.allocate_number()
            else:
                number = 1 + max((mark.get('number', 0) for mark in self.marks), default=0)
            mark = {'type': 'number', 'x': point[0], 'y': point[1], 'number': number,
                    'radius': self._normalized(12), 'color': self.color}
            self._commit([*self.marks, mark])
            return
        if self.tool == 'text':
            self._insert_text(event, point)
            return
        self.gesture = {'kind': self.tool, 'start': point, 'latest': point}
        if self.tool == 'select':
            handle = self._hit_handle(point)
            if handle:
                position = self._handles(self.marks[self.selected])[handle]
                self.gesture.update(kind='resize', handle=handle, position=position)
                return
            self.selected = self._hit(point, interiors=True)
            if self.selected is None:
                self.gesture['kind'] = 'pan'
                self.canvas.scan_mark(event.x, event.y)
        elif self.tool == 'erase':
            hit = self._hit(point, extra=4)
            self.gesture['indices'] = set() if hit is None else {hit}
        elif self.tool in ('pen', 'highlight'):
            self.gesture['points'] = [point]
        self._request_repaint()

    def _double_click(self, event):
        if self.tool != 'select' or not self.editable or self.source is None:
            return self._start(event)
        point = self._point(event)
        index = self._hit(point, interiors=True) if point is not None else None
        if index is None or self.marks[index]['type'] != 'text':
            return self._start(event)
        self.gesture = None
        self.selected = index
        self._insert_text(event, point, index=index)
        return 'break'

    def _hover_canvas(self, event):
        if not self.editable or self.tool != 'select' or self.source is None or self.gesture:
            return
        point = self._point(event)
        handle = self._hit_handle(point) if point is not None else None
        if handle:
            cursor = HANDLE_CURSORS.get(handle, 'crosshair')
        else:
            hit = self._hit(point, interiors=True) if point is not None else None
            cursor = 'fleur' if hit is not None else 'arrow'
        try:
            self.canvas.configure(cursor=cursor)
        except tk.TclError:
            self.canvas.configure(cursor='crosshair')

    def _normalized(self, value):
        return value / max(1, min(self.source.size) * self.fit_scale)

    @staticmethod
    def _value(variable, default, low, high):
        try:
            value = int(variable.get())
        except ValueError:
            value = default
        return _clamp(value, low, high)

    def _draft(self, gesture, point):
        start, tool = gesture['start'], gesture['kind']
        x, y = point
        width = self._value(self.width_value, 3, 1, 32)
        mark = {'type': tool, 'color': self.color, 'stroke': self._normalized(width)}
        if tool in ('rect', 'ellipse', 'mosaic'):
            mark.update(x=min(x, start[0]), y=min(y, start[1]), w=abs(x - start[0]), h=abs(y - start[1]))
            if tool == 'mosaic':
                mark['block'] = self._normalized(self._value(self.block_value, 14, 4, 64))
                if self.solid.get():
                    mark.update(solid=True, color='#000000')
            else:
                mark['fill'] = self.filled.get()
        elif tool in ('line', 'arrow'):
            mark.update(x=start[0], y=start[1], x2=x, y2=y)
        elif tool in ('pen', 'highlight'):
            points = gesture['points']
            if point != points[-1]:
                points.append(point)
            mark['points'] = [list(point) for point in points]
            if tool == 'highlight':
                mark['stroke'] = self._normalized(max(9, width * 4))
        return mark

    def _drag(self, event):
        gesture = self.gesture
        if gesture is None:
            return
        point = self._point(event, outside=True)
        start = gesture['start']
        kind = gesture['kind']
        if kind == 'pan':
            self.canvas.scan_dragto(event.x, event.y, gain=1)
            return
        if kind == 'erase':
            latest = gesture['latest']
            width, height = self.draw_size
            distance = math.hypot((point[0] - latest[0]) * width, (point[1] - latest[1]) * height)
            count = max(1, math.ceil(distance / 7))
            for index in range(1, count + 1):
                middle = tuple(a + (b - a) * index / count for a, b in zip(latest, point))
                hit = self._hit(middle, extra=4)
                if hit is not None:
                    gesture['indices'].add(hit)
        elif kind == 'select':
            gesture['draft'] = self._move_mark(self.marks[self.selected], point[0] - start[0], point[1] - start[1])
        elif kind == 'resize':
            fixed = gesture['position']
            position = (_clamp(fixed[0] + point[0] - start[0]), _clamp(fixed[1] + point[1] - start[1]))
            gesture['draft'] = self._resize_mark(self.marks[self.selected], gesture['handle'], position)
        else:
            gesture['draft'] = self._draft(gesture, point)
        gesture['latest'] = point
        self._request_repaint()

    @staticmethod
    def _move_mark(mark, dx, dy):
        moved = deepcopy(mark)
        moved.pop('group_anchor', None)
        x1, y1, x2, y2 = _bounds(mark)
        dx, dy = _clamp(dx, -x1, 1 - x2), _clamp(dy, -y1, 1 - y2)
        if 'points' in moved:
            moved['points'] = [[x + dx, y + dy] for x, y in map(_xy, moved['points'])]
        else:
            moved['x'] += dx
            moved['y'] += dy
            if 'x2' in moved:
                moved['x2'] += dx
                moved['y2'] += dy
        return moved

    def _resize_mark(self, mark, handle, point):
        resized = deepcopy(mark)
        resized.pop('group_anchor', None)
        x, y = point
        kind = mark['type']
        if kind in ('line', 'arrow'):
            if handle == 'start':
                resized.update(x=x, y=y)
            else:
                resized.update(x2=x, y2=y)
            return resized
        if kind in ('rect', 'ellipse', 'mosaic'):
            left, top, right, bottom = _bounds(mark)
            width, height = self.draw_size
            if 'w' in handle:
                left = max(0, min(x, right - 3 / width))
            elif 'e' in handle:
                right = min(1, max(x, left + 3 / width))
            if 'n' in handle:
                top = max(0, min(y, bottom - 3 / height))
            elif 's' in handle:
                bottom = min(1, max(y, top + 3 / height))
            resized.update(x=left, y=top, w=right - left, h=bottom - top)
            return resized

        handles = self._handles(mark)
        opposite = {'nw': 'se', 'ne': 'sw', 'sw': 'ne', 'se': 'nw'}
        anchor_x, anchor_y = handles[opposite[handle]]
        old_x, old_y = handles[handle]
        width, height = self.draw_size
        dx, dy = (old_x - anchor_x) * width, (old_y - anchor_y) * height
        projection = ((x - anchor_x) * width * dx + (y - anchor_y) * height * dy) / max(1, dx**2 + dy**2)
        limits = [8.0]
        for origin, old in ((anchor_x, old_x), (anchor_y, old_y)):
            delta = old - origin
            if delta > 0:
                limits.append((1 - origin) / delta)
            elif delta < 0:
                limits.append(-origin / delta)
        factor = _clamp(projection, 0.15, max(0.15, min(limits)))

        def scale(px, py):
            return [anchor_x + (px - anchor_x) * factor, anchor_y + (py - anchor_y) * factor]

        if kind in ('pen', 'highlight'):
            resized['points'] = [scale(px, py) for px, py in map(_xy, mark['points'])]
            resized['stroke'] = mark.get('stroke', 0.006) * factor
        else:
            resized['x'], resized['y'] = scale(mark['x'], mark['y'])
            if kind == 'number':
                resized['radius'] = mark.get('radius', 0.029) * factor
            elif kind == 'text':
                resized['size'] = mark.get('size', 0.047) * factor
                resized['w'] *= factor
                resized['h'] *= factor
        return resized

    def _finish(self, event):
        gesture = self.gesture
        if gesture is None:
            return
        self._drag(event)
        self.gesture = None
        kind, point, start = gesture['kind'], gesture['latest'], gesture['start']
        width, height = self.draw_size
        distance = math.hypot((point[0] - start[0]) * width, (point[1] - start[1]) * height)
        draft = gesture.get('draft')
        if kind == 'erase':
            self._commit([mark for index, mark in enumerate(self.marks) if index not in gesture['indices']])
        elif kind in ('select', 'resize') and self.selected is not None:
            if distance >= 3 and draft:
                if draft['type'] not in ('line', 'arrow') or math.hypot(
                        (draft['x2'] - draft['x']) * width, (draft['y2'] - draft['y']) * height) >= 3:
                    self._commit([draft if index == self.selected else mark for index, mark in enumerate(self.marks)])
            elif kind == 'select' and self.marks[self.selected]['type'] == 'number':
                self._number_reference(self.marks[self.selected])
        elif kind != 'pan' and draft:
            if kind in ('pen', 'highlight') or distance >= 4:
                if kind not in ('rect', 'ellipse', 'mosaic') or (draft['w'] * width >= 3 and draft['h'] * height >= 3):
                    self._commit([*self.marks, draft])
        self._request_repaint()

    def _text_mark(self, value, point, original):
        if original:
            mark = dict(original, text=value)
            x, y = mark['x'], mark['y']
        else:
            size = self._normalized(self._value(self.size_value, 22, 8, 128))
            family = self.font_names.get(self.font_value.get(), '微软雅黑')
            mark = {'type': 'text', 'text': value, 'color': self.color, 'font': family, 'size': size,
                    'bold': self.bold.get(), 'italic': self.italic.get(), 'outline': self.outlined.get()}
            x, y = point
        source_width, source_height = self.source.size
        fit_width = source_width * self.fit_scale
        fit_height = source_height * self.fit_scale
        font_size = max(8, round(mark.get('size', 0.047) * min(fit_width, fit_height)))
        font = annotation_font(mark.get('font', '微软雅黑'), font_size, mark.get('bold', False))
        measure = ImageDraw.Draw(Image.new('RGB', (1, 1)))
        left, top, right, bottom = measure.multiline_textbbox((0, 0), value, font=font,
                                                               spacing=round(font_size * 0.25))
        margin = round(font_size * 0.25) if mark.get('outline', True) else 3
        label_height = bottom - top + margin
        label_width = right - left + margin
        if mark.get('italic'):
            label_width += round(label_height * 0.24)
        text_width = min(1, label_width / max(1, fit_width))
        text_height = min(1, label_height / max(1, fit_height))
        mark.update(w=text_width, h=text_height, x=min(x, 1 - text_width), y=min(y, 1 - text_height))
        return mark

    def _insert_text(self, event, point, *, index=None):
        original_key, original_marks = self.timeline_key, self.marks
        original = self.marks[index] if index is not None else None
        dialog = tk.Toplevel(self)
        dialog.withdraw()
        dialog.title(tr('编辑图上文字' if original else '添加图上文字'))
        dialog.transient(self.winfo_toplevel())
        dialog.configure(bg=T.PAPER, padx=14, pady=12)
        dialog.resizable(False, False)
        editor = tk.Text(dialog, width=31, height=4, wrap='word', undo=True, font=('Microsoft YaHei UI', 11),
                         fg=T.INK, bg=T.SOFT, insertbackground=T.INK,
                         selectbackground=T.SELECTED, selectforeground=T.INK,
                         relief='solid', bd=1, padx=6, pady=6)
        editor.pack(fill='both', expand=True)
        if original:
            editor.insert('1.0', original.get('text', ''))
            editor.mark_set('insert', 'end-1c')
            editor.edit_reset()
        actions = tk.Frame(dialog, bg=T.PAPER)
        actions.pack(fill='x', pady=(8, 0))

        def confirm(_event=None):
            if not self.editable or original_key != self.timeline_key or self.marks is not original_marks:
                dialog.destroy()
                return 'break'
            value = editor.get('1.0', 'end-1c').strip()[:500]
            if value and (not original or value != original.get('text')):
                mark = self._text_mark(value, point, original)
                if index is None:
                    self._commit([*self.marks, mark])
                else:
                    self._commit([mark if i == index else old for i, old in enumerate(self.marks)])
            dialog.destroy()
            self.canvas.focus_set()
            return 'break'

        accept = self._button(actions, '更新文字' if original else '添加文字', confirm, foreground=T.FOCUS)
        accept.pack(side='right')
        self._button(actions, '取消', dialog.destroy).pack(side='right', padx=5)
        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        editor.bind('<Control-Return>', confirm)
        dialog.update_idletasks()
        right = dialog.winfo_screenwidth() - dialog.winfo_reqwidth() - 12
        bottom = dialog.winfo_screenheight() - dialog.winfo_reqheight() - 42
        x, y = max(0, min(right, event.x_root + 8)), max(0, min(bottom, event.y_root + 8))
        dialog.geometry(f'+{x}+{y}')
        dialog.deiconify()
        dialog.grab_set()
        editor.focus_set()
