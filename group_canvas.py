"""Persistent screenshot arrangements and a zoomable flowchart canvas."""

from collections import OrderedDict
from contextlib import closing
from copy import deepcopy
from functools import partial
import math
from tkinter import simpledialog, ttk
import tkinter as tk
from uuid import uuid4

from PIL import Image, ImageDraw, ImageTk

from annotation import (_draw_marks, _read_image, _source_revision, _tool_icon, annotation_font,
                        paint_solid, solid_masks)
from i18n import tr
from theme import action_button, palette as T, set_action_images


EXPORT_PAPER = '#ffffff'
EXPORT_INK = '#233936'
EXPORT_LINK = '#417a62'
EXPORT_NODE_FILL = '#f3f9f5'
STEP = 28
EXPORT_MARGIN = 24
START_CANVAS = (-1300, -1000, 3300, 2500)
MAX_NODE_SIZE = 24000
MIN_WORLD_ZOOM = 0.03
MAX_WORLD_ZOOM = 4.0
HANDLES = ('nw', 'ne', 'sw', 'se')
MAX_EXPORT_PIXELS = 36_000_000
AUTO_HD_PIXELS = 16_000_000
MAX_HD_SCALE = 6.0
PLACEMENT_WIDTH, PLACEMENT_HEIGHT = 520, 380


def rectangle(item):
    x, y, width, height = (item[key] for key in ('x', 'y', 'w', 'h'))
    return x, y, x + width, y + height


def content_bounds(items):
    if not items:
        return 0, 0, 800, 540
    boxes = [rectangle(item) for item in items]
    return (min(box[0] for box in boxes), min(box[1] for box in boxes),
            max(box[2] for box in boxes), max(box[3] for box in boxes))


def group_mark_frame(layout):
    """Give the padded export rectangle in unscaled group canvas coordinates."""
    left, top, right, bottom = content_bounds((layout or {}).get('items', ()))
    margin = EXPORT_MARGIN
    return [left - margin, top - margin, right - left + 2 * margin, bottom - top + 2 * margin]


def reanchor_group_mosaics(issue, layout):
    """Move redactions with the covered content, keeping arrows in world space.

    Called before replacing the layout (also on Undo and Redo). Retain the stored
    mark frame so changing a single image does not rewrite every annotation.
    """
    marks = issue.get('composition_marks') or []
    previous = issue.get('composition') or {}
    if not previous.get('items') or not any(mark.get('type') == 'mosaic' for mark in marks):
        return
    frame = issue.get('composition_mark_frame') or group_mark_frame(previous)
    issue['composition_mark_frame'] = frame
    ox, oy, width, height = frame
    destinations = {item['id']: item for item in layout.get('items', ())}
    if all(item['id'] in destinations and rectangle(item) == rectangle(destinations[item['id']])
           for item in previous['items']) and len(destinations) == len(previous['items']):
        return
    updated = []
    for mark in marks:
        if mark.get('type') != 'mosaic':
            updated.append(mark)
            continue
        x, y = ox + mark['x'] * width, oy + mark['y'] * height
        right, bottom = x + mark['w'] * width, y + mark['h'] * height
        covered = []
        for item in previous['items']:
            if mark.get('group_anchor', item['id']) != item['id']:
                continue
            l, t, r, b = rectangle(item)
            part = max(l, x), max(t, y), min(r, right), min(b, bottom)
            if part[2] > part[0] and part[3] > part[1]:
                # Keep the old position when a node leaves the canvas. Undo
                # restores that exact position, including its privacy mask.
                covered.append((item, destinations.get(item['id'], item), part))
        if not covered or (mark.get('group_anchor') and all(rectangle(src) == rectangle(dst)
                                                           for src, dst, _ in covered)):
            updated.append(mark)
            continue
        # A mask may cross two images. Split once, never rebind a piece to
        # subsequent passers-by when images are dragged across one another.
        for src, dst, part in covered:
            l, t, r, b = part if len(covered) > 1 else (x, y, right, bottom)
            sx, sy = dst['w'] / src['w'], dst['h'] / src['h']
            # A node can change aspect ratio. Make size changes reversible on Undo.
            scale = max(dst['w'], dst['h']) / max(src['w'], src['h'])
            updated.append(dict(mark, group_anchor=src['id'],
                                x=(dst['x'] + (l - src['x']) * sx - ox) / width,
                                y=(dst['y'] + (t - src['y']) * sy - oy) / height,
                                w=(r - l) * sx / width, h=(b - t) * sy / height,
                                block=mark.get('block', .026) * scale))
    issue['composition_marks'] = updated


def project_group_marks(marks, from_frame, to_frame):
    """Keep group marks fixed in world coordinates when the export viewport changes."""
    projected = deepcopy(marks or [])
    if not projected or not from_frame or not to_frame or list(from_frame) == list(to_frame):
        return projected
    source_x, source_y, source_width, source_height = from_frame
    target_x, target_y, target_width, target_height = to_frame
    if min(source_width, source_height, target_width, target_height) <= 0:
        raise ValueError(tr('组图标注的画布范围无效。'))
    scale_x, scale_y = source_width / target_width, source_height / target_height
    offset_x, offset_y = (source_x - target_x) / target_width, (source_y - target_y) / target_height
    scale_style = min(source_width, source_height) / min(target_width, target_height)
    for mark in projected:
        for field in ('x', 'x2'):
            if field in mark:
                mark[field] = mark[field] * scale_x + offset_x
        for field in ('y', 'y2'):
            if field in mark:
                mark[field] = mark[field] * scale_y + offset_y
        if 'w' in mark:
            mark['w'] *= scale_x
        if 'h' in mark:
            mark['h'] *= scale_y
        if 'points' in mark:
            points = []
            for point in mark['points']:
                if isinstance(point, dict):
                    points.append({**point, 'x': point['x'] * scale_x + offset_x,
                                   'y': point['y'] * scale_y + offset_y})
                else:
                    points.append([point[0] * scale_x + offset_x, point[1] * scale_y + offset_y])
            mark['points'] = points
        defaults = {'stroke': .006}
        kind = mark.get('type')
        if kind == 'mosaic':
            defaults['block'] = .026
        elif kind == 'text':
            defaults['size'] = .047
        elif kind == 'number':
            defaults['radius'] = .029
        for field, fallback in defaults.items():
            mark[field] = mark.get(field, fallback) * scale_style
    return projected


def visible_group_marks(marks):
    """Crop mosaic sampling to the export rather than allocating outside the image."""
    visible = []
    for mark in marks:
        if mark.get('type') == 'mosaic':
            left, top = max(0, mark['x']), max(0, mark['y'])
            right = min(1, mark['x'] + mark['w'])
            bottom = min(1, mark['y'] + mark['h'])
            if left >= right or top >= bottom:
                continue
            mark = {**mark, 'x': left, 'y': top, 'w': right - left, 'h': bottom - top}
        visible.append(mark)
    return visible


def image_size(path):
    try:
        with Image.open(path) as source:
            width, height = source.size
            if source.getexif().get(274) in (5, 6, 7, 8):
                width, height = height, width
            return width, height
    except (OSError, ValueError):
        return 320, 220


def place_image(items, file_id, source):
    width, height = image_size(source)
    ratio = min(PLACEMENT_WIDTH / width, PLACEMENT_HEIGHT / height, max(1.0, 160 / max(width, height)))
    width, height = max(1, round(width * ratio)), max(1, round(height * ratio))
    if not items:
        x = y = 0
    else:
        previous = items[-1]
        x = previous['x'] + previous['w'] + STEP
        y = previous['y']
        left, _, _, bottom = content_bounds(items)
        if x + width > max(left + 1130, 580) or previous['kind'] == 'text':
            x, y = left, bottom + STEP
    items.append({'id': uuid4().hex, 'kind': 'image', 'file_id': file_id,
                  'x': x, 'y': y, 'w': width, 'h': height})


def normalize_layout(layout, images):
    """Load pre-composition records and place newly attached images alongside existing items."""
    layout = layout or {}
    excluded = [key for key in layout.get('excluded', ()) if key in images]
    items = [deepcopy(item) for item in layout.get('items', ())
             if item['kind'] == 'text' or (item['kind'] == 'image' and item['file_id'] in images)]
    added = {item['file_id'] for item in items if item['kind'] == 'image'}
    for key, (source, _) in images.items():
        if key not in added and key not in excluded:
            place_image(items, key, source)
    ids = {item['id'] for item in items}
    links = [deepcopy(link) for link in layout.get('links', ()) if link['from'] in ids and link['to'] in ids]
    return {'items': items, 'links': links, 'excluded': excluded}


def connector(source, target):
    """Return link endpoints on the sides of the two rectangles."""
    cx = source['x'] + source['w'] / 2
    cy = source['y'] + source['h'] / 2
    tx = target['x'] + target['w'] / 2
    ty = target['y'] + target['h'] / 2
    dx, dy = tx - cx, ty - cy
    if not dx and not dy:
        return None
    source_scale = min(source['w'] / (2 * abs(dx)) if dx else math.inf,
                       source['h'] / (2 * abs(dy)) if dy else math.inf)
    target_scale = min(target['w'] / (2 * abs(dx)) if dx else math.inf,
                       target['h'] / (2 * abs(dy)) if dy else math.inf)
    if source_scale + target_scale >= 1:
        return None
    return (cx + source_scale * dx, cy + source_scale * dy,
            tx - target_scale * dx, ty - target_scale * dy)


def arrow_points(box, length, wing):
    x1, y1, x2, y2 = box
    distance = math.hypot(x2 - x1, y2 - y1)
    if distance < 1:
        return []
    unit_x, unit_y = (x2 - x1) / distance, (y2 - y1) / distance
    length = min(distance * .68, length)
    wing = min(length * .63, wing)
    base_x, base_y = x2 - unit_x * length, y2 - unit_y * length
    return [(x2, y2), (base_x - unit_y * wing, base_y + unit_x * wing),
            (base_x + unit_y * wing, base_y - unit_x * wing)]


def wrap_node_text(value, font, width):
    lines = []
    for paragraph in value.split('\n'):
        line = ''
        for ch in paragraph:
            if line and font.getlength(line + ch) > width:
                lines.append(line.rstrip())
                line = ch.lstrip()
            else:
                line += ch
        lines.append(line)
    return lines


def node_label(value, width, height, scale):
    size = max(5, round(20 * scale))
    font = annotation_font('微软雅黑', size)
    pad = max(2, round(14 * scale))
    line_height = max(6, round(size * 1.42))
    lines = wrap_node_text(value, font, max(3, width - 2 * pad))
    permitted = max(1, int((height - 2 * pad) / line_height))
    if len(lines) > permitted:
        lines = lines[:permitted]
        final = lines[-1]
        while final and font.getlength(final + '…') > width - 2 * pad:
            final = final[:-1]
        lines[-1] = final + '…'
    return lines, font, line_height


def decoded_image(source, marks):
    image = _read_image(source)
    try:
        if marks:
            _draw_marks(image, marks, in_place=True)
        return image
    except Exception:
        image.close()
        raise


def _export_scale(items, images, width, height, max_edge, high_resolution):
    """Recover detail lost to auto-placement without increasing the editor's memory use."""
    pixels = width * height
    limit = min(max_edge / max(width, height), math.sqrt(MAX_EXPORT_PIXELS / pixels))
    if not high_resolution or limit <= 1 or pixels >= AUTO_HD_PIXELS:
        return min(1, limit)
    cap = min(limit, MAX_HD_SCALE, math.sqrt(AUTO_HD_PIXELS / pixels))
    factor = 1.0
    for item in items:
        if item['kind'] != 'image' or item['file_id'] not in images:
            continue
        w, h = image_size(images[item['file_id']][0])
        if w <= PLACEMENT_WIDTH and h <= PLACEMENT_HEIGHT:
            continue
        factor = max(factor, w / max(1, item['w']), h / max(1, item['h']))
        if factor >= cap:
            return cap
    return factor


def _tile_solid_masks(masks, frame, item):
    """Pre-mask the relevant source samples before any filtering or pixelation.

    Layout and tile edges can be fractional. Include the editor's rounded
    boundaries as well as the continuous layout, even when exporting a thumbnail.
    """
    if not masks:
        return []
    left, top, width, height = frame
    def axis(start, span, edge, size, extent):
        first = math.floor(start * min(extent, round(extent)))
        last = math.ceil((start + span) * max(extent, round(extent)))
        # Enclose both projections (world coordinates and rendered editor pixels).
        lo, hi = round(edge), round(edge + size)
        pixels = max(1, hi - lo)
        return (max(0, min((first - edge) / size, (first - lo) / pixels)),
                min(1, max((last - edge) / size, (last - lo) / pixels)))
    output = []
    for m in masks:
        x, r = axis(m['x'], m['w'], item['x'] - left, item['w'], width)
        y, b = axis(m['y'], m['h'], item['y'] - top, item['h'], height)
        if x < r and y < b:
            output.append(dict(m, x=x, y=y, w=r - x, h=b - y))
    return output


def _hd_mosaic(mark, width, height, scale, size):
    """Keep every protected editor pixel and at most the editor's sampling density."""
    block = max(3, math.ceil(mark.get('block', .026) * min(width, height)))

    def project_edge(start, span, extent, limit):
        first = math.floor(start * (min(extent, round(extent)) if mark.get('solid') else extent))
        end = math.ceil((start + span) * (max(extent, round(extent)) if mark.get('solid') else extent))
        # Each pasted tile edge is independently rounded by up to half a pixel.
        # Scaling by the rounded output dimensions instead can miss an edge.
        low = max(0, math.floor(first * scale - .5))
        high = min(limit, math.ceil(end * scale + .5))
        cells = max(1, math.ceil((end - first) / block))
        return low / limit, (high - low) / limit, math.ceil((high - low) / cells)

    x, w, block_x = project_edge(mark['x'], mark['w'], width, size[0])
    y, h, block_y = project_edge(mark['y'], mark['h'], height, size[1])
    return dict(mark, x=x, y=y, w=w, h=h,
                block=max(block * scale, block_x, block_y) / min(size))


def render_group(layout, images, output, *, marks=None, mark_frame=None, max_edge=14000,
                 high_resolution=True):
    """Export from the originals. Limit automatic enlargement to 16 MP and 6x."""
    items = layout.get('items', ()) if layout else ()
    if not items:
        raise ValueError(tr('画布为空，无法导出组图。'))
    frame = group_mark_frame(layout)
    left, top, width, height = frame
    scale = _export_scale(items, images, width, height, max_edge, high_resolution)
    projected = visible_group_marks(project_group_marks(marks, mark_frame, frame)) if marks else []
    solid = solid_masks(projected)

    def project(box):
        x1, y1, x2, y2 = box
        return tuple(round(value * scale) for value in (x1 - left, y1 - top, x2 - left, y2 - top))

    by_id = {item['id']: item for item in items}
    size = max(1, round(width * scale)), max(1, round(height * scale))
    if size[0] * size[1] > (AUTO_HD_PIXELS if scale > 1 else MAX_EXPORT_PIXELS):
        size = max(1, math.floor(width * scale)), max(1, math.floor(height * scale))
    with closing(Image.new('RGB', size, EXPORT_PAPER)) as result:
        draw = ImageDraw.Draw(result)
        for link in layout.get('links', ()):
            if link['from'] not in by_id or link['to'] not in by_id:
                continue
            segment = connector(by_id[link['from']], by_id[link['to']])
            if segment:
                box = project(segment)
                draw.line(box, fill=EXPORT_LINK, width=max(1, round(3 * scale)))
                triangle = arrow_points(box, max(4, 12 * scale), max(2, 5 * scale))
                if triangle:
                    draw.polygon(triangle, fill=EXPORT_LINK)
        for item in items:
            x1, y1, x2, y2 = project(rectangle(item))
            w, h = max(1, x2 - x1), max(1, y2 - y1)
            if item['kind'] == 'image':
                if item['file_id'] not in images:
                    raise ValueError(tr('组图缺少一个原始图片附件。'))
                path, local = images[item['file_id']]
                # Whole-image redactions must already be opaque when Lanczos samples
                # the original. Work on a decoded copy, never on the stored file.
                tile_masks = _tile_solid_masks(solid, frame, item)
                with closing(decoded_image(path, [*(local or ()), *tile_masks])) as source:
                    if source.size == (w, h):
                        result.paste(source, (x1, y1))
                    else:
                        with closing(source.resize((w, h), Image.Resampling.LANCZOS)) as tile:
                            # Re-apply the exact tile footprint after resampling.
                            paint_solid(tile, solid_masks(local))
                            result.paste(tile, (x1, y1))
            else:
                draw.rounded_rectangle((x1, y1, x2, y2), radius=max(1, round(10 * scale)),
                                       fill=EXPORT_NODE_FILL, outline=EXPORT_LINK, width=max(1, round(2 * scale)))
                lines, font, line_height = node_label(item.get('text', ''), w, h, scale)
                start = (y1 + y2) / 2 - (len(lines) - 1) * line_height / 2
                if w > 10 and h > 10:
                    for index, line in enumerate(lines):
                        draw.text(((x1 + x2) / 2, start + index * line_height), line,
                                  fill=EXPORT_INK, font=font, anchor='mm')
        if projected:
            # Keep whole-image masks opaque even on downscaled submissions.
            for index, mark in enumerate(projected):
                if mark['type'] == 'mosaic' and (scale > 1 or mark.get('solid')):
                    projected[index] = _hd_mosaic(mark, width, height, scale, size)
            _draw_marks(result, projected, in_place=True)
        result.save(output, format='PNG')
    return output


def group_icon(tool, color, size):
    if tool in ('select', 'pen', 'undo', 'redo'):
        return _tool_icon(tool, color, size)
    rate = max(3, math.ceil(size / 8))
    original = Image.new('RGBA', (24 * rate, 24 * rate))
    draw = ImageDraw.Draw(original)

    def line(*points):
        draw.line([(round(x * rate), round(y * rate)) for x, y in points],
                  fill=color, width=round(1.8 * rate), joint='curve')

    def box(bounds, radius=1.8):
        draw.rounded_rectangle([round(value * rate) for value in bounds], radius=round(radius * rate),
                               outline=color, width=round(1.8 * rate))

    if tool == 'node':
        box((3.5, 4, 17.5, 19.5))
        line((6.6, 8.5), (13.7, 8.5))
        line((6.6, 12), (11.3, 12))
        line((15.5, 15), (21.5, 15))
        line((18.5, 12), (18.5, 18))
    elif tool == 'connect':
        box((3.5, 4.5, 9.3, 10.4), 1.2)
        box((14.7, 13.6, 20.5, 19.5), 1.2)
        line((7.2, 11.4), (7.2, 16.6), (12.5, 16.6))
        line((10.5, 14.4), (12.7, 16.6), (10.5, 18.8))
    elif tool == 'annotate':
        line((3.5, 15), (3.5, 4.2), (17.5, 4.2))
        line((6.3, 17.7), (6.3, 7), (19, 7))
        line((10.5, 19.6), (11.6, 15.7), (18.9, 8.4), (21.6, 11.1),
             (14.3, 18.4), (10.5, 19.6))
        line((17, 10.3), (19.7, 13))
    elif tool == 'delete':
        line((4.8, 7.2), (19.2, 7.2))
        line((8.8, 6.8), (9.5, 4), (14.5, 4), (15.2, 6.8))
        line((6.6, 7.5), (7.6, 19.9), (16.4, 19.9), (17.4, 7.5))
        line((10.3, 10.1), (10.5, 17.2))
        line((13.7, 10.1), (13.5, 17.2))
    elif tool == 'fit':
        line((3.6, 9), (3.6, 4.6), (8.4, 4.6))
        line((15.6, 4.6), (20.4, 4.6), (20.4, 9))
        line((3.6, 15), (3.6, 19.4), (8.4, 19.4))
        line((15.6, 19.4), (20.4, 19.4), (20.4, 15))
        box((7.3, 8.8, 16.7, 15.2), 1.1)
    else:
        line((5.2, 12), (18.8, 12))
        if tool == 'plus':
            line((12, 5.2), (12, 18.8))
    return original.resize((size, size), Image.Resampling.LANCZOS)


class Tooltip:
    def __init__(self, control, text):
        self.control, self.text = control, text
        self.task = self.popup = None
        control.bind('<Enter>', self.start, add='+')
        control.bind('<Leave>', self.hide, add='+')
        control.bind('<ButtonPress>', self.hide, add='+')
        control.bind('<FocusIn>', self.start, add='+')
        control.bind('<FocusOut>', self.hide, add='+')
        control.bind('<Unmap>', self.hide, add='+')
        control.bind('<Destroy>', self.hide, add='+')

    def start(self, _event=None):
        self.hide()
        self.task = self.control.after(540, self.show)

    def show(self):
        self.task = None
        if not self.control.winfo_ismapped():
            return
        popup = self.popup = tk.Toplevel(self.control)
        popup.overrideredirect(True)
        popup.attributes('-topmost', True)
        tk.Label(popup, text=self.text, bg=T.HEADER, fg=T.HEADER_INK, padx=9, pady=5,
                 font=('Microsoft YaHei UI', 9)).pack()
        popup.geometry(f'+{self.control.winfo_rootx()}+{self.control.winfo_rooty() + self.control.winfo_height() + 4}')

    def hide(self, _event=None):
        if self.task:
            self.control.after_cancel(self.task)
            self.task = None
        if self.popup:
            if self.popup.winfo_exists():
                self.popup.destroy()
            self.popup = None


class GroupCanvas(tk.Frame):
    def __init__(self, parent, on_change=None, on_edit_image=None, *, on_annotate_group=None, toolbar_parent=None):
        super().__init__(parent, bg=T.PAPER)
        self.on_change = on_change
        self.on_edit_image = on_edit_image
        self.on_annotate_group = on_annotate_group
        self.toolbar_parent = toolbar_parent or self
        self.toolbar_host = None
        self.ui_scale = max(.8, min(2.0, self.winfo_fpixels('1i') / 96))
        self.key = None
        self.images = {}
        self.image_versions = {}
        self.layout = normalize_layout(None, {})
        self.timelines = OrderedDict()
        self.views = OrderedDict()
        self.past, self.future = [], []
        self.editable = True
        self.compact = False
        self.zoom = 1.0
        self.tool = 'select'
        self.selection = None
        self.drag = None
        self.preview = None
        self.link_origin = None
        self.link_end = None
        self.space = False
        self.tiles = OrderedDict()
        self.sources = OrderedDict()
        self.photos = []
        self.view_task = None
        self.pan_task = None
        self.fit_on_show = False
        self.grid_pattern = None
        self.mode_task = None
        self.expanded_view = None
        self.restore_expanded = False
        self._build()

    def destroy(self):
        self._stop_auto_pan()
        for task in (self.view_task, self.mode_task):
            if task is not None:
                self.after_cancel(task)
        for source in self.sources.values():
            source.close()
        self.sources.clear()
        self.tiles.clear()
        super().destroy()

    def _build(self):
        self.local_toolbar_host = tk.Frame(self, bg=T.PAPER)
        self.toolbar = tk.Frame(self.toolbar_parent, bg=T.SOFT, highlightbackground=T.BORDER,
                                highlightthickness=1, padx=max(3, round(4 * self.ui_scale)))
        self.tools = {}
        for name, icon, caption in (('select', 'select', '选择、移动或调整大小'),
                                    ('text', 'node', '添加流程节点'), ('connect', 'connect', '连接图片或流程节点')):
            self.tools[name] = self._button(icon, caption, partial(self.set_tool, name))
            self.tools[name].pack(side='left')
        self.annotate_button = self._button('annotate', '对合并后的整张画布添加标注', self._annotate_group)
        self.edit_button = self._button('pen', '编辑选中的节点文字或单张图片标注', self.edit_selection)
        self.edit_button.pack(side='left', padx=(4, 0))
        self.delete_button = self._button('delete', '从组图移除所选项目', self.delete_selection)
        self.delete_button.pack(side='left')
        self.undo_button = self._button('undo', '撤销', self.undo)
        self.undo_button.pack(side='left', padx=(4, 0))
        self.redo_button = self._button('redo', '重做', self.redo)
        self.redo_button.pack(side='left')
        enlarge = self._button('plus', '放大画布', lambda: self._zoom_by(1.25))
        self.zoom_button = self._button(None, '适应全部内容', self.fit, label='100%')
        shrink = self._button('minus', '缩小画布', lambda: self._zoom_by(.8))
        fit = self._button('fit', '适应全部内容', self.fit)
        self.zoom_controls = (enlarge, self.zoom_button, shrink, fit)
        for control in self.zoom_controls:
            control.pack(side='right')

        self.viewport = tk.Frame(self, bg=T.BG)
        self.viewport.pack(fill='both', expand=True)
        self.viewport.grid_rowconfigure(0, weight=1)
        self.viewport.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self.viewport, bg=T.BG, borderwidth=0, highlightthickness=0,
                                xscrollincrement=1, yscrollincrement=1, takefocus=True)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        self.vertical = ttk.Scrollbar(self.viewport, orient='vertical', command=self._yview)
        self.horizontal = ttk.Scrollbar(self.viewport, orient='horizontal', command=self._xview)
        self.vertical.grid(row=0, column=1, sticky='ns')
        self.horizontal.grid(row=1, column=0, sticky='ew')
        self.canvas.configure(xscrollcommand=self.horizontal.set, yscrollcommand=self.vertical.set)

        events = {'<ButtonPress-1>': self._press, '<B1-Motion>': self._motion,
                  '<ButtonRelease-1>': self._release, '<Double-Button-1>': self._double,
                  '<ButtonPress-2>': self._scan_start, '<B2-Motion>': self._scan_move,
                  '<MouseWheel>': self._wheel, '<Motion>': self._hover,
                  '<Configure>': self._resized, '<Map>': self._resized,
                  '<KeyPress-space>': self._space_down, '<KeyRelease-space>': self._space_up,
                  '<FocusOut>': self._space_up}
        for binding, handler in events.items():
            self.canvas.bind(binding, handler)
        for binding, action in (('<Delete>', self.delete_selection), ('<Escape>', self._cancel),
                                ('<Control-z>', self.undo), ('<Control-y>', self.redo),
                                ('<Control-Shift-Z>', self.redo), ('<Return>', self.edit_selection)):
            self.canvas.bind(binding, partial(self._shortcut, action))
        self._mount_toolbar()
        self._refresh_controls()

    def _button(self, icon, tooltip, command, *, label=''):
        button = action_button(self.toolbar, text=tr(label or tooltip), command=command,
                               compound='left' if label else 'none', font=('Microsoft YaHei UI', 9),
                               padx=max(3, round(4 * self.ui_scale)), pady=max(3, round(4 * self.ui_scale)))
        if icon:
            size = max(14, round(18 * self.ui_scale))
            colors = {'normal': T.INK, 'active': T.FOCUS, 'disabled': T.DISABLED}
            button.glyphs = {state: ImageTk.PhotoImage(group_icon(icon, color, size), master=self.toolbar_parent)
                             for state, color in colors.items()}
            set_action_images(button, button.glyphs['normal'], button.glyphs['active'])
        Tooltip(button, tr(tooltip))
        return button

    def _mount_toolbar(self):
        self.toolbar.pack_forget()
        self.local_toolbar_host.pack_forget()
        host = self.toolbar_host if self.compact else self.local_toolbar_host
        if host:
            if host is self.local_toolbar_host:
                host.pack(fill='x', before=self.viewport)
            self.toolbar.pack(in_=host, fill='x')
            self.toolbar.lift()

    def set_compact(self, active, toolbar_host=None):
        active = bool(active)
        old_host = self.toolbar_host
        self.toolbar_host = toolbar_host if active else None
        if active == self.compact:
            if old_host is not self.toolbar_host:
                self._mount_toolbar()
            return
        if active:
            self.expanded_view = (self.key, self.zoom, self._world(*self._screen_center()))
            self.restore_expanded = False
        else:
            self.restore_expanded = bool(self.expanded_view and self.expanded_view[0] == self.key)
        self.compact = active
        for control in self.zoom_controls:
            if active:
                control.pack_forget()
            else:
                control.pack(side='right')
        for control in self.toolbar.winfo_children():
            control.configure(padx=max(2, round((2 if active else 4) * self.ui_scale)))
        self._refresh_controls()
        self._mount_toolbar()
        if self.compact:
            self.vertical.grid_remove()
            self.horizontal.grid_remove()
        else:
            self.vertical.grid()
            self.horizontal.grid()
        self._defer_mode_view()
        self._schedule_draw()

    def forget_history(self, issue_id):
        """Discard only this issue's reversible edits, including a matching Redo stack."""
        self.timelines.pop(issue_id, None)
        if self.key == issue_id:
            self.past, self.future = [], []
            self.layout = deepcopy(self.layout)  # Invalidate pending modal edits.
            self.selection = None
            self._cancel()
            self._refresh_controls()

    def load(self, key, layout, images, editable=True):
        changed_key = self.key != key
        added_images = images.keys() - self.images.keys()
        versions = {file_id: (path, _source_revision(path)) for file_id, (path, _) in images.items()}
        if changed_key:
            self._remember_view()
            if self.key is not None and (self.past or self.future):
                self.timelines[self.key] = (self.layout, self.image_versions, self.past, self.future)
                self.timelines.move_to_end(self.key)
                while len(self.timelines) > 16:
                    self.timelines.popitem(last=False)
            self.past, self.future = [], []
        normalized = normalize_layout(layout, images)
        timeline = self.timelines.pop(key, None) if changed_key else None
        if timeline and timeline[0] == normalized and timeline[1] == versions:
            self.past, self.future = timeline[2:]
        elif changed_key or self.layout != normalized or self.image_versions != versions:
            self.past, self.future = [], []
            self.selection = None
        for file_id in self.images.keys() | images.keys():
            if self.images.get(file_id) != images.get(file_id) or self.image_versions.get(file_id) != versions.get(file_id):
                source = self.sources.pop(file_id, None)
                if source:
                    source.close()
                for tile_key in list(self.tiles):
                    if tile_key[0] == file_id:
                        del self.tiles[tile_key]
        self.images = {file_id: (path, deepcopy(marks)) for file_id, (path, marks) in images.items()}
        self.image_versions = versions
        self.key, self.layout, self.editable = key, normalized, bool(editable)
        self._cancel()
        if changed_key:
            self.selection = None
            if key in self.views:
                self.zoom, focus = self.views[key]
                self._set_region(focus)
                self.fit_on_show = False
            else:
                self.fit_on_show = True
                self._initial_fit()
        elif added_images:
            self.fit_on_show = True
            self._initial_fit()
        if self.compact or self.restore_expanded:
            self._defer_mode_view()
        self._refresh_controls()
        self._schedule_draw()

    def get_layout(self):
        return deepcopy(self.layout)

    def set_tool(self, name):
        if name != 'select' and not self.editable:
            return
        self.drag = self.preview = None
        self.link_origin = self.link_end = None
        self.tool = name
        self._refresh_controls()
        self.canvas.focus_set()
        self._schedule_draw()

    def undo(self):
        if self.editable and self.past:
            self.future.append(self.layout)
            self.layout = self.past.pop()
            self._changed()

    def redo(self):
        if self.editable and self.future:
            self.past.append(self.layout)
            self.layout = self.future.pop()
            self._changed()

    def _commit(self, after):
        if self.editable and self.layout != after:
            self.past.append(self.layout)
            self.past = self.past[-65:]
            self.future = []
            self.layout = after
            self._changed()

    def _changed(self):
        # Delete or Undo may happen while the mouse is still held down.
        # Retiring a stale drag prevents an old release from overwriting Undo.
        self._cancel()
        if self.canvas.winfo_viewable():
            self._set_region(self._world(*self._screen_center()))
        self._refresh_controls()
        self._schedule_draw()
        if self.on_change:
            self.on_change(self.get_layout())

    def _item(self, item_id):
        return next((item for item in self.layout['items'] if item['id'] == item_id), None)

    def _selected_item(self):
        return self._item(self.selection[1]) if self.selection and self.selection[0] == 'item' else None

    def _annotate_group(self):
        if self.layout['items'] and self.on_annotate_group:
            self.on_annotate_group()

    @staticmethod
    def _button_state(control, enabled, active=False):
        glyph = 'disabled' if not enabled else 'active' if active else 'normal'
        control.configure(state='normal' if enabled else 'disabled')
        set_action_images(control, control.glyphs[glyph], control.glyphs['active'])

    def _refresh_controls(self):
        if not self.editable:
            self.tool = 'select'
        for name, control in self.tools.items():
            active = name == self.tool
            self._button_state(control, self.editable or name == 'select', active)
        if self.compact and self.layout['items'] and self.on_annotate_group:
            self.annotate_button.configure(text=tr('整图标注' if self.editable else '查看整图'))
            if not self.annotate_button.winfo_manager():
                self.annotate_button.pack(side='left', padx=(4, 1), before=self.edit_button)
        else:
            self.annotate_button.pack_forget()
        selected = self._selected_item()
        link = self.selection and self.selection[0] == 'link' and any(
            item['id'] == self.selection[1] for item in self.layout['links'])
        self._button_state(self.edit_button, selected and (self.editable or selected['kind'] == 'image'))
        self._button_state(self.delete_button, self.editable and (selected or link))
        self._button_state(self.undo_button, self.editable and self.past)
        self._button_state(self.redo_button, self.editable and self.future)
        self.canvas.configure(cursor='crosshair' if self.tool != 'select' else 'arrow')

    def _remember_view(self):
        if self.key is not None and self.canvas.winfo_width() > 2:
            self.views[self.key] = self.zoom, self._world(*self._screen_center())
            self.views.move_to_end(self.key)
            while len(self.views) > 16:
                self.views.popitem(last=False)

    def _screen_center(self):
        return self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2

    def _world(self, x, y):
        return self.canvas.canvasx(x) / self.zoom, self.canvas.canvasy(y) / self.zoom

    def _resized(self, _event=None):
        if self.fit_on_show:
            self._initial_fit()
        if self.compact or self.restore_expanded:
            self._defer_mode_view()
        self._schedule_draw()

    def _defer_mode_view(self):
        if self.mode_task is not None:
            self.after_cancel(self.mode_task)
        self.mode_task = self.after(30, self._apply_mode_view)

    def _apply_mode_view(self):
        self.mode_task = None
        if not self.canvas.winfo_viewable():
            return
        if self.compact:
            self.fit()
        elif self.restore_expanded:
            self.restore_expanded = False
            if self.expanded_view[0] == self.key:
                _, self.zoom, focus = self.expanded_view
                self._set_region(focus)
                self._schedule_draw()

    def _initial_fit(self):
        if self.canvas.winfo_width() > 10 and self.canvas.winfo_height() > 10 and self.canvas.winfo_viewable():
            self.fit_on_show = False
            self.fit()

    def _set_region(self, target=None, anchor=None):
        canvas = self.canvas
        left, top, right, bottom = content_bounds(self.layout['items'])
        base_x1, base_y1, base_x2, base_y2 = START_CANVAS
        screen_w, screen_h = canvas.winfo_width(), canvas.winfo_height()
        z = self.zoom
        padding = max(1250, screen_w / z, screen_h / z)
        if target:
            left, top, right, bottom = min(left, target[0]), min(top, target[1]), max(right, target[0]), max(bottom, target[1])
        bounds = (round(min(base_x1, left - padding) * z), round(min(base_y1, top - padding) * z),
                  round(max(base_x2, right + padding) * z), round(max(base_y2, bottom + padding) * z))
        canvas.configure(scrollregion=bounds)
        if target:
            ax, ay = anchor or self._screen_center()
            x1, y1, x2, y2 = bounds
            canvas.xview_moveto((target[0] * z - ax - x1) / max(1, x2 - x1))
            canvas.yview_moveto((target[1] * z - ay - y1) / max(1, y2 - y1))

    def fit(self):
        left, top, right, bottom = content_bounds(self.layout['items'])
        screen_w, screen_h = self.canvas.winfo_width(), self.canvas.winfo_height()
        margin_x, margin_y = (24, 24) if self.compact else (106, 86)
        self.zoom = max(MIN_WORLD_ZOOM, min(1.3, (screen_w - margin_x) / max(1, right - left),
                                             (screen_h - margin_y) / max(1, bottom - top)))
        self._set_region(((left + right) / 2, (top + bottom) / 2))
        self._schedule_draw()

    def _zoom_by(self, factor, anchor=None):
        anchor = anchor or self._screen_center()
        target = self._world(*anchor)
        self.zoom = min(MAX_WORLD_ZOOM, max(MIN_WORLD_ZOOM, self.zoom * factor))
        self._set_region(target, anchor)
        self._schedule_draw()

    def _xview(self, *args):
        self.canvas.xview(*args)
        self._schedule_draw()

    def _yview(self, *args):
        self.canvas.yview(*args)
        self._schedule_draw()

    def _wheel(self, event):
        direction = max(-3, min(3, int(event.delta / 120))) or (1 if event.delta > 0 else -1)
        if event.state & 0x0004:
            self._zoom_by(1.22 ** direction, (event.x, event.y))
        else:
            view = self._xview if event.state & 0x0001 else self._yview
            view('scroll', -direction * 52, 'units')
        return 'break'

    def _space_down(self, _event):
        self.space = True
        self.canvas.configure(cursor='fleur')
        return 'break'

    def _space_up(self, _event):
        self.space = False
        self._refresh_controls()

    def _scan_start(self, event):
        self.canvas.focus_set()
        self.canvas.scan_mark(event.x, event.y)
        return 'break'

    def _scan_move(self, event):
        self.canvas.scan_dragto(event.x, event.y, gain=1)
        self._schedule_draw()
        return 'break'

    def _shortcut(self, action, _event):
        action()
        return 'break'

    def _cancel(self):
        self.drag = self.preview = self.link_origin = self.link_end = None
        self._stop_auto_pan()
        self._schedule_draw()

    def _screen_box(self, item):
        return tuple(round(value * self.zoom) for value in rectangle(item))

    def _handle(self, point):
        selected = self._selected_item()
        if not selected or not self.editable or self.compact:
            return None
        left, top, right, bottom = rectangle(selected)
        tolerance = 9 / self.zoom
        for handle, (x, y) in zip(HANDLES, ((left, top), (right, top), (left, bottom), (right, bottom))):
            if abs(point[0] - x) <= tolerance and abs(point[1] - y) <= tolerance:
                return handle
        return None

    def _hit_item(self, point):
        x, y = point
        for item in reversed(self.layout['items']):
            left, top, right, bottom = rectangle(item)
            if left <= x <= right and top <= y <= bottom:
                return item
        return None

    def _hit_link(self, point):
        by_id = {item['id']: item for item in self.layout['items']}
        for link in reversed(self.layout['links']):
            segment = connector(by_id[link['from']], by_id[link['to']])
            if segment:
                x1, y1, x2, y2 = segment
                px, py = point
                dx, dy = x2 - x1, y2 - y1
                denominator = dx * dx + dy * dy
                t = min(1, max(0, ((px - x1) * dx + (py - y1) * dy) / denominator)) if denominator else 0
                if math.hypot(px - x1 - t * dx, py - y1 - t * dy) <= 8 / self.zoom:
                    return link
        return None

    def _hover(self, event):
        if self.drag:
            return
        point = self._world(event.x, event.y)
        if self.tool == 'connect' and self.link_origin:
            self.link_end = point
            self._schedule_draw()
        handle = self._handle(point) if self.tool == 'select' else None
        cursor = 'crosshair' if self.tool != 'select' else 'arrow'
        if handle:
            cursor = 'size_nw_se' if handle in ('nw', 'se') else 'size_ne_sw'
        elif self.space or (self.tool == 'select' and self.editable and self._hit_item(point)):
            cursor = 'fleur'
        self.canvas.configure(cursor=cursor)

    def _press(self, event):
        self.canvas.focus_set()
        if self.space:
            self.drag = {'mode': 'pan'}
            return self._scan_start(event)
        point = self._world(event.x, event.y)
        item = self._hit_item(point)
        if self.tool == 'text' and self.editable:
            self._create_text(point)
            return 'break'
        if self.tool == 'connect' and self.editable:
            self._connect_press(item, point)
            return 'break'
        handle = self._handle(point)
        if handle:
            item = self._selected_item()
        link = self._hit_link(point) if not item else None
        self.selection = ('item', item['id']) if item else ('link', link['id']) if link else None
        if item and self.editable:
            self.drag = {'mode': 'resize' if handle else 'move', 'item': item, 'handle': handle,
                         'start': point, 'pointer': (event.x, event.y)}
        elif not link:
            self.drag = {'mode': 'pan'}
            self._scan_start(event)
        self._refresh_controls()
        self._schedule_draw()
        return 'break'

    def _connect_press(self, item, point):
        if not item:
            self.link_origin = self.link_end = None
            self.drag = None
        elif self.link_origin and self.link_origin != item['id']:
            self._create_link(self.link_origin, item['id'])
        else:
            self.link_origin = item['id']
            self.link_end = point
            self.drag = {'mode': 'connect', 'start': point}
        self._schedule_draw()

    def _motion(self, event):
        if not self.drag:
            return
        if self.drag['mode'] == 'pan':
            return self._scan_move(event)
        self.drag['pointer'] = (event.x, event.y)
        self._update_drag(self._world(event.x, event.y))
        if self.drag['mode'] in ('move', 'resize') and not self.pan_task:
            self._auto_pan()
        return 'break'

    def _auto_pan(self):
        self.pan_task = None
        if not self.drag or self.drag['mode'] not in ('move', 'resize'):
            return
        x, y = self.drag['pointer']
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        margin = 23
        dx = -12 if x < margin else 12 if x > width - margin else 0
        dy = -12 if y < margin else 12 if y > height - margin else 0
        if dx or dy:
            current = self._world(*self._screen_center())
            self._set_region((current[0] + dx / self.zoom, current[1] + dy / self.zoom))
            self._update_drag(self._world(x, y))
            self.pan_task = self.after(32, self._auto_pan)

    def _stop_auto_pan(self):
        if self.pan_task:
            self.after_cancel(self.pan_task)
            self.pan_task = None

    def _update_drag(self, point):
        operation = self.drag['mode']
        if operation == 'connect':
            self.link_end = point
        else:
            item = self.drag['item']
            if operation == 'move':
                x0, y0 = self.drag['start']
                self.preview = {**item, 'x': round(item['x'] + point[0] - x0, 2),
                                'y': round(item['y'] + point[1] - y0, 2)}
            else:
                self.preview = self._resize_item(item, self.drag['handle'], point)
        self._schedule_draw()

    @staticmethod
    def _resize_item(item, handle, point):
        left, top, right, bottom = rectangle(item)
        horizontal = -1 if 'w' in handle else 1
        vertical = -1 if 'n' in handle else 1
        anchor_x = right if horizontal < 0 else left
        anchor_y = bottom if vertical < 0 else top
        dx = (point[0] - anchor_x) * horizontal
        dy = (point[1] - anchor_y) * vertical
        if item['kind'] == 'image':
            ratio = item['w'] / item['h']
            h = (ratio * dx + dy) / (ratio * ratio + 1)
            max_h = min(MAX_NODE_SIZE / ratio, MAX_NODE_SIZE)
            min_h = min(max_h, max(12, 32 / ratio))
            h = min(max_h, max(min_h, h))
            w = h * ratio
        else:
            w, h = min(MAX_NODE_SIZE, max(100, dx)), min(MAX_NODE_SIZE, max(60, dy))
        return {**item, 'x': round(anchor_x - w if horizontal < 0 else anchor_x, 2),
                'y': round(anchor_y - h if vertical < 0 else anchor_y, 2),
                'w': round(w, 2), 'h': round(h, 2)}

    def _release(self, event):
        self._stop_auto_pan()
        if not self.drag:
            return
        mode = self.drag['mode']
        point = self._world(event.x, event.y)
        if mode in ('move', 'resize') and self.preview:
            self._update_drag(point)
            after = self.get_layout()
            place = next(index for index, item in enumerate(after['items']) if item['id'] == self.preview['id'])
            after['items'][place] = self.preview
            self._commit(after)
        elif mode == 'connect' and self.link_origin:
            target = self._hit_item(point)
            if target and target['id'] != self.link_origin:
                self._create_link(self.link_origin, target['id'])
        self.drag = self.preview = None
        self._schedule_draw()
        return 'break'

    def _double(self, event):
        if self.tool == 'select':
            item = self._hit_item(self._world(event.x, event.y))
            self.drag = None
            if item:
                self.selection = ('item', item['id'])
                self.edit_selection()
            return 'break'

    def _create_link(self, source, target):
        self.link_origin = self.link_end = self.drag = None
        if source == target or any(item['from'] == source and item['to'] == target for item in self.layout['links']):
            return
        after = self.get_layout()
        link = {'id': uuid4().hex, 'from': source, 'to': target}
        after['links'].append(link)
        self.selection = ('link', link['id'])
        self._commit(after)

    def _create_text(self, point):
        layout = self.layout
        value = simpledialog.askstring(tr('添加流程节点'), tr('请输入节点文字'), parent=self.winfo_toplevel())
        if self.layout is not layout or not self.editable:
            return
        self.set_tool('select')
        if not value or not value.strip():
            return
        after = self.get_layout()
        item = {'id': uuid4().hex, 'kind': 'text', 'x': round(point[0] - 110, 2),
                'y': round(point[1] - 43, 2), 'w': 220, 'h': 86, 'text': value.strip()}
        after['items'].append(item)
        self.selection = ('item', item['id'])
        self._commit(after)

    def edit_selection(self):
        item = self._selected_item()
        if not item:
            return
        if item['kind'] == 'image':
            if self.on_edit_image:
                self.on_edit_image(item['file_id'])
            return
        if not self.editable:
            return
        layout = self.layout
        value = simpledialog.askstring(tr('编辑流程节点'), tr('请输入节点文字'), initialvalue=item.get('text', ''),
                                       parent=self.winfo_toplevel())
        if self.layout is layout and self.editable and value and value.strip():
            after = self.get_layout()
            place = next(index for index, candidate in enumerate(after['items']) if candidate['id'] == item['id'])
            after['items'][place]['text'] = value.strip()
            self._commit(after)

    def delete_selection(self):
        if not self.editable or not self.selection:
            return
        after = self.get_layout()
        kind, item_id = self.selection
        if kind == 'item':
            item = self._item(item_id)
            if not item:
                return
            if item['kind'] == 'image':
                after['excluded'].append(item['file_id'])
            after['items'] = [candidate for candidate in after['items'] if candidate['id'] != item_id]
            after['links'] = [link for link in after['links'] if item_id not in (link['from'], link['to'])]
        else:
            after['links'] = [link for link in after['links'] if link['id'] != item_id]
        self.selection = None
        self._commit(after)

    def _schedule_draw(self):
        if self.view_task is None:
            self.view_task = self.after_idle(self._paint)

    def _source(self, file_id):
        if file_id not in self.sources:
            self.sources[file_id] = decoded_image(*self.images[file_id])
        self.sources.move_to_end(file_id)
        total = sum(item.width * item.height for item in self.sources.values())
        while len(self.sources) > 1 and total > 24_000_000:
            discarded = self.sources.popitem(last=False)[1]
            total -= discarded.width * discarded.height
            discarded.close()
        return self.sources[file_id]

    def _photo(self, file_id, size, crop):
        key = (file_id, size, crop)
        if key not in self.tiles:
            image = self._source(file_id)
            width, height = size
            l, t, r, b = crop
            box = (l * image.width / width, t * image.height / height,
                   min(image.width, r * image.width / width), min(image.height, b * image.height / height))
            with image.resize((r - l, b - t), Image.Resampling.LANCZOS, box=box) as tile:
                self.tiles[key] = ImageTk.PhotoImage(tile, master=self.canvas)
        self.tiles.move_to_end(key)
        total = sum(item.width() * item.height() for item in self.tiles.values())
        while len(self.tiles) > 1 and total > 5_000_000:
            discarded = self.tiles.popitem(last=False)[1]
            total -= discarded.width() * discarded.height()
        return self.tiles[key]

    def _paint(self):
        self.view_task = None
        canvas = self.canvas
        if not canvas.winfo_viewable():
            return
        canvas.delete('world')
        self.photos = []
        self.zoom_button.configure(text=f'{self.zoom:.0%}')
        left, top = canvas.canvasx(0), canvas.canvasy(0)
        visible = (round(left), round(top), round(left + canvas.winfo_width()), round(top + canvas.winfo_height()))
        self._paint_grid(visible)
        items = [self.preview if self.preview and self.preview['id'] == item['id'] else item for item in self.layout['items']]
        by_id = {item['id']: item for item in items}
        for link in self.layout['links']:
            box = connector(by_id[link['from']], by_id[link['to']])
            if box:
                selected = self.selection == ('link', link['id']) and not self.compact
                self._paint_link(tuple(value * self.zoom for value in box), T.FOCUS if selected else T.LINK,
                                 4 if selected else 2, False)
        if self.link_origin in by_id and self.link_end:
            origin = by_id[self.link_origin]
            box = (origin['x'] + origin['w'] / 2, origin['y'] + origin['h'] / 2, *self.link_end)
            self._paint_link(tuple(value * self.zoom for value in box), T.FOCUS, 2, True)
        for item in items:
            self._paint_item(item, visible)
        if not items and not self.compact:
            canvas.create_text((visible[0] + visible[2]) / 2, (visible[1] + visible[3]) / 2,
                               text=tr('导入截图，或添加流程节点'), fill=T.MUTED,
                               font=('Microsoft YaHei UI', 10), tags='world')
        elif self.tool == 'connect' and self.link_origin and not self.compact:
            canvas.create_text(visible[0] + 15, visible[1] + 12, anchor='nw', text=tr('请选择另一个节点作为箭头终点'),
                               fill=T.FOCUS, font=('Microsoft YaHei UI', 9), tags='world')

    def _paint_grid(self, bounds):
        left, top, right, bottom = bounds
        gap = max(23, round(28 * self.zoom))
        if self.compact:
            pattern = None
        else:
            pattern = gap, (left // gap) * gap, (top // gap) * gap, (right // gap) * gap, (bottom // gap) * gap
        if pattern == self.grid_pattern:
            return
        self.grid_pattern = pattern
        self.canvas.delete('grid')
        if pattern:
            _, x1, y1, x2, y2 = pattern
            for x in range(x1, x2 + 1, gap):
                for y in range(y1, y2 + 1, gap):
                    self.canvas.create_oval(x, y, x + 1, y + 1, fill=T.GRID, outline='', tags='grid')

    def _paint_link(self, box, color, width, draft):
        self.canvas.create_line(*box, fill=color, width=max(1, round(width * self.zoom)),
                                dash=(4, 4) if draft else '', tags='world')
        triangle = arrow_points(box, max(6, 12 * self.zoom), max(3, 5 * self.zoom))
        if triangle:
            self.canvas.create_polygon(*[value for point in triangle for value in point], fill=color, tags='world')

    def _paint_item(self, item, visible):
        canvas = self.canvas
        x1, y1, x2, y2 = self._screen_box(item)
        if x2 <= visible[0] or y2 <= visible[1] or x1 >= visible[2] or y1 >= visible[3]:
            return
        w, h = max(1, x2 - x1), max(1, y2 - y1)
        if item['kind'] == 'image':
            left, top, right, bottom = (max(0, visible[0] - x1), max(0, visible[1] - y1),
                                        min(w, visible[2] - x1), min(h, visible[3] - y1))
            if right > left and bottom > top:
                try:
                    photo = self._photo(item['file_id'], (w, h), (left, top, right, bottom))
                except (OSError, ValueError):
                    canvas.create_rectangle(x1, y1, x2, y2, fill=T.PAPER, outline=T.BORDER, tags='world')
                    canvas.create_text((x1 + x2) / 2, (y1 + y2) / 2, text=tr('无法预览图片'), fill=T.INK, tags='world')
                else:
                    self.photos.append(photo)
                    canvas.create_image(x1 + left, y1 + top, anchor='nw', image=photo, tags='world')
            canvas.create_rectangle(x1, y1, x2, y2, outline=T.BORDER, tags='world')
        else:
            canvas.create_rectangle(x1, y1, x2, y2, fill=T.NODE_FILL, outline=T.LINK,
                                    width=max(1, round(2 * self.zoom)), tags='world')
            lines, _, line_height = node_label(item.get('text', ''), w, h, self.zoom)
            if w > 10 and h > 10:
                start = (y1 + y2) / 2 - (len(lines) - 1) * line_height / 2
                for index, line in enumerate(lines):
                    canvas.create_text((x1 + x2) / 2, start + index * line_height, text=line, fill=T.INK,
                                       font=('Microsoft YaHei UI', -max(5, round(20 * self.zoom))), tags='world')
        selected = item['id'] == self.link_origin or self.selection == ('item', item['id'])
        if selected and not self.compact:
            canvas.create_rectangle(x1, y1, x2, y2, outline=T.FOCUS, width=2, tags='world')
            if self.editable and self.tool == 'select':
                for x, y in ((x1, y1), (x2, y1), (x1, y2), (x2, y2)):
                    canvas.create_rectangle(x - 4, y - 4, x + 4, y + 4,
                                            fill=T.PAPER, outline=T.FOCUS, width=1, tags='world')
