"""CraftCAD 2D drawing canvas.

Coordinates in saved shape dictionaries use mathematical Y-up coordinates.
QGraphicsScene uses screen-style Y-down coordinates; conversion happens here.
"""

import copy
import math
import uuid

from PySide6.QtCore import Qt, QPointF, QRectF, Signal, QEvent
from PySide6.QtGui import QPen, QColor, QPainter, QFont, QPolygonF, QBrush, QAction, QPainterPath, QPainterPathStroker
from PySide6.QtWidgets import (
    QGraphicsView, QGraphicsScene, QGraphicsLineItem, QGraphicsRectItem,
    QGraphicsEllipseItem, QGraphicsSimpleTextItem, QGraphicsPolygonItem, QGraphicsPathItem,
    QRubberBand, QMenu, QFrame, QLineEdit, QLabel, QHBoxLayout, QVBoxLayout,
    QInputDialog
)


class CADCanvas2D(QGraphicsView):
    cursor_moved = Signal(float, float, str)
    shape_selected = Signal(object)
    scene_modified = Signal()
    report_message = Signal(str)

    def __init__(self, theme_manager):
        super().__init__()
        self.theme = theme_manager
        self.scene = QGraphicsScene(-5000, -5000, 10000, 10000, self)
        self.setScene(self.scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)

        self.current_tool = "select"
        canvas_cfg = self.theme.config.setdefault("canvas", {})
        self.grid_step = float(canvas_cfg.get("grid_step", 10.0))
        self.snap_step = float(canvas_cfg.get("snap_step", 5.0))
        self.show_grid = bool(canvas_cfg.get("show_grid", True))
        self.snap_enabled = True
        self.ortho_enabled = False
        self.ortho_mode = False  # compatibility with main.py
        self.polar_enabled = True
        self.polar_step = 15.0
        self.dynamic_input_enabled = True

        self.snap_pos = QPointF(0, 0)
        self.snap_type = "grid"
        self.start_point = None
        self.polyline_origin = None
        self.temp_item = None
        self.temp_label = None
        self.shapes_data = []
        self.dimension_items = []
        self.selected_shape = None
        self.active_layer = "0"
        self.layers = {"0": True}
        self.similar_selected_ids = set()
        self._match_source = None
        self._trim_boundary = None
        self.block_library = {}

        self.typed_buffer = ""
        self._input_values = []
        self._input_field = 0
        self._input_fields = []
        self._input_popup = None
        self._input_edits = []
        self.dimension_stage = 0
        self._dimension_preview_items = []
        self._last_mouse_pos = QPointF()
        # True only while the pointer is physically over the drawing viewport.
        # Prevents toolbar clicks from reusing an obsolete canvas coordinate.
        self._cursor_inside_viewport = False
        self._dragging_shape = False
        self._drag_last_pos = None
        self._panning = False
        self._pan_start = None
        self._rubber_origin = None
        self._rubber_band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._selection_candidates = []
        self._undo_stack = []
        self._redo_stack = []
        self._restoring = False
        self.centerOn(0, 0)

    # ---------- coordinate helpers ----------
    @staticmethod
    def _to_data_point(point: QPointF):
        return (round(point.x(), 3), round(-point.y(), 3))

    @staticmethod
    def _from_data_point(point):
        """Convert a stored (x, y-up) point to a scene QPointF (y-down).

        Accept QPointF as well as tuple/list data.  QPointF is deliberately
        returned (not unpacked), so callers must read .x()/.y().
        """
        if isinstance(point, QPointF):
            x, y = point.x(), point.y()
        else:
            x, y = point[0], point[1]
        return QPointF(float(x), -float(y))

    def _zoom(self):
        return max(0.02, abs(self.transform().m11()))

    # ---------- undo / redo ----------
    def _serialize_state(self):
        shapes = [{k: copy.deepcopy(v) for k, v in s.items() if k != "item"} for s in self.shapes_data]
        dimensions = [copy.deepcopy(d["data"]) for d in self.dimension_items]
        return {"shapes": shapes, "dimensions": dimensions, "layers": copy.deepcopy(self.layers), "active_layer": self.active_layer, "blocks": copy.deepcopy(self.block_library)}

    def push_undo_state(self):
        if self._restoring:
            return
        self._undo_stack.append(self._serialize_state())
        if len(self._undo_stack) > 100:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def undo(self):
        if not self._undo_stack:
            return
        self._redo_stack.append(self._serialize_state())
        self._restore_state(self._undo_stack.pop())

    def redo(self):
        if not self._redo_stack:
            return
        self._undo_stack.append(self._serialize_state())
        self._restore_state(self._redo_stack.pop())

    def _restore_state(self, state):
        self._restoring = True
        try:
            self._cancel_drawing()
            self.scene.clear()
            self.shapes_data.clear()
            self.dimension_items.clear()
            self.selected_shape = None
            self.layers = copy.deepcopy(state.get("layers", {"0": True})); self.active_layer = state.get("active_layer", "0"); self.block_library = copy.deepcopy(state.get("blocks", {}))
            for raw in state.get("shapes", []):
                self._create_shape_from_dict(raw)
            for dim in state.get("dimensions", []):
                self._restore_annotation(dim)
            self.refresh_theme()
        finally:
            self._restoring = False
        self.shape_selected.emit(None)
        self.scene_modified.emit()

    # ---------- public controls ----------
    def set_tool(self, tool_code: str):
        self._cancel_drawing()
        self.current_tool = tool_code
        if tool_code == "explode":
            self.explode_selected()
            self.current_tool = "select"
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._refresh_cursor_snap()
            return
        selection_commands = ("copy", "rotate", "mirror", "scale", "offset", "array", "hatch", "solid", "area", "select_similar", "match_properties", "zoom_selection", "trim", "extend", "fillet", "chamfer", "join", "layers", "blocks")
        if tool_code == "match_properties":
            self._match_source = self.selected_shape
        if tool_code in ("trim", "extend", "fillet", "chamfer", "join"):
            self._trim_boundary = self.selected_shape if tool_code in ("trim", "extend") else None
        if tool_code not in selection_commands:
            self.clear_selection()
        elif self.selected_shape is None:
            self.status_message = "Сначала выделите объект"
        self.setCursor(Qt.CursorShape.ArrowCursor if tool_code == "select" else Qt.CursorShape.CrossCursor)
        self._refresh_cursor_snap()
        self.setFocus()

    def set_grid_visible(self, visible):
        self.show_grid = bool(visible)
        self.viewport().update()

    def set_snap_enabled(self, enabled):
        """Toggle object/grid snapping and immediately refresh the cursor marker.

        The old implementation only changed the flag.  Consequently the
        foreground painter kept drawing the last cached snap_pos/snap_type,
        which looked like a stuck green snap point until another mouse move.
        """
        self.snap_enabled = bool(enabled)
        self._refresh_cursor_snap()

    def _refresh_cursor_snap(self):
        """Refresh the marker only when the pointer is actually over the canvas."""
        if not self._cursor_inside_viewport:
            self.snap_type = "none"
            self.viewport().update()
            return
        try:
            raw = self.mapToScene(self._last_mouse_pos.toPoint())
            self.snap_pos = self.compute_snap(raw)
            self.cursor_moved.emit(self.snap_pos.x(), -self.snap_pos.y(), self._snap_label())
        except (AttributeError, RuntimeError):
            # Safe during early widget construction/destruction.
            self.snap_type = "none"
        self.viewport().update()

    def enterEvent(self, event):
        # Wait for the first actual mouse-move event; do not resurrect the
        # coordinate cached before the pointer visited the toolbar/panels.
        self._cursor_inside_viewport = True
        self.snap_type = "none"
        self.viewport().update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        # The pointer may be over a toolbar button now. A cached snap point
        # must not remain painted at its old canvas location.
        self._cursor_inside_viewport = False
        self.snap_type = "none"
        self.viewport().update()
        super().leaveEvent(event)

    def set_ortho(self, enabled):
        self.ortho_enabled = bool(enabled)
        self.ortho_mode = self.ortho_enabled

    def set_polar(self, enabled):
        self.polar_enabled = bool(enabled)

    # ---------- grid and snapping ----------
    def drawBackground(self, painter, rect):
        colors = self.theme.colors
        cfg = self.theme.config.setdefault("canvas", {})
        background = cfg.get("background") or colors["canvas_bg"]
        painter.fillRect(rect, QColor(background))
        cfg = self.theme.config.setdefault("canvas", {})
        axes_on = bool(cfg.get("show_axes", True))
        if not self.show_grid:
            if axes_on:
                axis_color = QColor(cfg.get("axis_color") or colors["accent"])
                painter.setPen(QPen(axis_color, 0))
                if rect.left() <= 0 <= rect.right():
                    painter.drawLine(QPointF(0, rect.top()), QPointF(0, rect.bottom()))
                if rect.top() <= 0 <= rect.bottom():
                    painter.drawLine(QPointF(rect.left(), 0), QPointF(rect.right(), 0))
            return
        base_step = max(0.1, float(self.grid_step))
        stride = max(1, int(math.ceil(6.0 / max(0.001, base_step * self._zoom()))))
        step = base_step * stride
        left = math.floor(rect.left() / step) * step
        top = math.floor(rect.top() / step) * step
        minor_on = bool(cfg.get("show_minor_grid", True))
        major_on = bool(cfg.get("show_major_grid", True))
        major_every = max(2, int(cfg.get("major_every", 5)))
        style = cfg.get("grid_style", "lines")
        minor_color = QColor(cfg.get("grid_minor") or colors["grid_minor"])
        major_color = QColor(cfg.get("grid_major") or colors["grid_major"])
        axis_color = QColor(cfg.get("axis_color") or colors["accent"])
        if style == "dots":
            x = left
            while x <= rect.right():
                y = top
                while y <= rect.bottom():
                    is_axis = abs(x) < 1e-8 or abs(y) < 1e-8
                    is_major = round(x / base_step) % major_every == 0 or round(y / base_step) % major_every == 0
                    if is_axis and axes_on:
                        painter.setPen(QPen(axis_color, 2))
                        painter.drawPoint(QPointF(x, y))
                    elif is_major and major_on:
                        painter.setPen(QPen(major_color, 2))
                        painter.drawPoint(QPointF(x, y))
                    elif minor_on:
                        painter.setPen(QPen(minor_color, 1))
                        painter.drawPoint(QPointF(x, y))
                    y += step
                x += step
            return
        x = left
        while x <= rect.right():
            is_axis = abs(x) < 1e-8
            is_major = round(x / base_step) % major_every == 0
            if is_axis and axes_on:
                painter.setPen(QPen(axis_color, 0))
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            elif is_major and major_on:
                painter.setPen(QPen(major_color, 0))
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            elif minor_on:
                painter.setPen(QPen(minor_color, 0))
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
        y = top
        while y <= rect.bottom():
            is_axis = abs(y) < 1e-8
            is_major = round(y / base_step) % major_every == 0
            if is_axis and axes_on:
                painter.setPen(QPen(axis_color, 0))
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            elif is_major and major_on:
                painter.setPen(QPen(major_color, 0))
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            elif minor_on:
                painter.setPen(QPen(minor_color, 0))
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step

    def drawForeground(self, painter, rect):
        # Never leave a stale green marker visible after snapping is disabled.
        if self.current_tool == "select" or not self.snap_enabled or self.snap_type == "none":
            return
        z = self._zoom()
        r = 5.5 / z
        p = self.snap_pos
        canvas_cfg = self.theme.config.setdefault("canvas", {})
        color = QColor(canvas_cfg.get("snap_color") or self.theme.colors.get("snap", "#10b981"))
        pen = QPen(color, 0)
        pen.setWidthF(1.7)
        painter.setPen(pen)
        if self.snap_type == "endpoint":
            painter.drawRect(QRectF(p.x() - r, p.y() - r, 2*r, 2*r))
        elif self.snap_type == "center":
            painter.drawEllipse(p, r, r)
        elif self.snap_type == "midpoint":
            painter.drawLine(p.x() - r, p.y() + r, p.x(), p.y() - r)
            painter.drawLine(p.x(), p.y() - r, p.x() + r, p.y() + r)
        elif self.snap_type == "intersection":
            painter.drawLine(p.x()-r, p.y()-r, p.x()+r, p.y()+r)
            painter.drawLine(p.x()-r, p.y()+r, p.x()+r, p.y()-r)
        else:
            painter.drawEllipse(p, r * .65, r * .65)

    def _shape_segments(self, shape):
        """Return finite scene-coordinate segments represented by a shape."""
        typ = shape.get("type")
        if typ in ("line", "ray", "xline", "centerline"):
            a = self._from_data_point(shape["p1"])
            b = self._from_data_point(shape["p2"])
            if typ == "line":
                return [(a, b)]
            dx, dy = b.x() - a.x(), b.y() - a.y()
            length = math.hypot(dx, dy)
            if length < 1e-9:
                return []
            ux, uy = dx / length, dy / length
            extent = 20000.0
            if typ == "ray":
                return [(a, QPointF(a.x() + ux * extent, a.y() + uy * extent))]
            return [(QPointF(a.x() - ux * extent, a.y() - uy * extent),
                     QPointF(a.x() + ux * extent, a.y() + uy * extent))]
        if typ in ("polyline", "polygon", "arc"):
            pts = [self._from_data_point(pt) for pt in shape.get("points", [])]
            segs = list(zip(pts, pts[1:]))
            if typ == "polygon" and len(pts) > 2:
                segs.append((pts[-1], pts[0]))
            return segs
        if typ == "rect":
            c = self._from_data_point(shape["center"])
            w, h = float(shape["width"]), float(shape["height"])
            pts = [QPointF(c.x()-w/2,c.y()-h/2), QPointF(c.x()+w/2,c.y()-h/2),
                   QPointF(c.x()+w/2,c.y()+h/2), QPointF(c.x()-w/2,c.y()+h/2)]
            return list(zip(pts, pts[1:] + pts[:1]))
        return []

    def _snap_points(self):
        candidates = []
        all_segments = []
        for shape in self.shapes_data:
            typ = shape.get("type")
            segments = self._shape_segments(shape)
            all_segments.extend(segments)
            if typ in ("line", "ray", "xline", "centerline"):
                a = self._from_data_point(shape["p1"])
                b = self._from_data_point(shape["p2"])
                candidates.extend([(a, "endpoint"), (b, "endpoint"),
                                   (QPointF((a.x()+b.x())/2, (a.y()+b.y())/2), "midpoint")])
            elif typ in ("polyline", "polygon", "arc"):
                pts = [self._from_data_point(pt) for pt in shape.get("points", [])]
                candidates.extend((pt, "endpoint") for pt in pts)
                candidates.extend((QPointF((a.x()+b.x())/2, (a.y()+b.y())/2), "midpoint")
                                  for a, b in segments)
                if pts and typ in ("polyline", "polygon"):
                    center = QPointF(sum(pt.x() for pt in pts)/len(pts),
                                     sum(pt.y() for pt in pts)/len(pts))
                    candidates.append((center, "center"))
            elif typ == "rect":
                center = self._from_data_point(shape["center"])
                cx, cy = center.x(), center.y()
                w, h = float(shape["width"]), float(shape["height"])
                pts = [QPointF(cx-w/2,cy-h/2), QPointF(cx+w/2,cy-h/2),
                       QPointF(cx+w/2,cy+h/2), QPointF(cx-w/2,cy+h/2)]
                mids = [QPointF(cx,cy-h/2), QPointF(cx+w/2,cy),
                        QPointF(cx,cy+h/2), QPointF(cx-w/2,cy)]
                candidates += [(pt,"endpoint") for pt in pts] + [(pt,"midpoint") for pt in mids] + [(center,"center")]
            elif typ in ("circle", "ellipse"):
                center = self._from_data_point(shape["center"])
                cx, cy = center.x(), center.y()
                rx = float(shape["radius"]) if typ == "circle" else float(shape["rx"])
                ry = rx if typ == "circle" else float(shape["ry"])
                candidates += [(center,"center"), (QPointF(cx+rx,cy),"quadrant"),
                               (QPointF(cx-rx,cy),"quadrant"), (QPointF(cx,cy+ry),"quadrant"),
                               (QPointF(cx,cy-ry),"quadrant")]
            elif typ == "text":
                candidates.append((self._from_data_point(shape["position"]), "endpoint"))

        # Intersections of finite line/polyline/rectangle segments.
        straight = []
        for shape in self.shapes_data:
            if shape.get("type") in ("line", "ray", "xline", "polyline", "polygon", "rect"):
                straight.extend(self._shape_segments(shape))
        for i, (a, b) in enumerate(straight):
            for c, d in straight[i+1:]:
                den=(a.x()-b.x())*(c.y()-d.y())-(a.y()-b.y())*(c.x()-d.x())
                if abs(den) < 1e-9: continue
                det1=a.x()*b.y()-a.y()*b.x(); det2=c.x()*d.y()-c.y()*d.x()
                x=(det1*(c.x()-d.x())-(a.x()-b.x())*det2)/den
                y=(det1*(c.y()-d.y())-(a.y()-b.y())*det2)/den
                if (min(a.x(),b.x())-1e-6 <= x <= max(a.x(),b.x())+1e-6 and
                    min(a.y(),b.y())-1e-6 <= y <= max(a.y(),b.y())+1e-6 and
                    min(c.x(),d.x())-1e-6 <= x <= max(c.x(),d.x())+1e-6 and
                    min(c.y(),d.y())-1e-6 <= y <= max(c.y(),d.y())+1e-6):
                    candidates.append((QPointF(x,y), "intersection"))
        return candidates

    def compute_snap(self, raw_pos, shift_held=False):
        pos = QPointF(raw_pos)
        if self.start_point is not None and (self.ortho_enabled or self.ortho_mode or shift_held):
            dx=pos.x()-self.start_point.x(); dy=pos.y()-self.start_point.y()
            if abs(dx) >= abs(dy): pos.setY(self.start_point.y())
            else: pos.setX(self.start_point.x())
        elif self.start_point is not None and self.polar_enabled:
            dx=pos.x()-self.start_point.x(); dy=pos.y()-self.start_point.y(); dist=math.hypot(dx,dy)
            if dist > 1e-6:
                angle=math.atan2(dy,dx); step=math.radians(self.polar_step); snapped=round(angle/step)*step
                if abs(angle-snapped) < math.radians(3.0):
                    pos=QPointF(self.start_point.x()+dist*math.cos(snapped), self.start_point.y()+dist*math.sin(snapped))
        if not self.snap_enabled:
            self.snap_type="none"; return pos
        tolerance=12.0/self._zoom(); candidates=self._snap_points()
        # Nearest points on all supported straight and sampled curve segments.
        segments=[]
        for shape in self.shapes_data:
            segments.extend(self._shape_segments(shape))
        for a,b in segments:
            vx=b.x()-a.x(); vy=b.y()-a.y(); den=vx*vx+vy*vy
            if den < 1e-12: continue
            t=max(0.0,min(1.0,((pos.x()-a.x())*vx+(pos.y()-a.y())*vy)/den))
            candidates.append((QPointF(a.x()+t*vx,a.y()+t*vy),"nearest"))
        # Nearest point on circle/ellipse circumference.
        for shape in self.shapes_data:
            if shape.get("type") not in ("circle", "ellipse"):
                continue
            c=self._from_data_point(shape["center"])
            rx=float(shape["radius"]) if shape["type"] == "circle" else float(shape["rx"])
            ry=rx if shape["type"] == "circle" else float(shape["ry"])
            dx,dy=pos.x()-c.x(),pos.y()-c.y()
            if rx > 1e-9 and ry > 1e-9 and (abs(dx)+abs(dy)) > 1e-9:
                # Radial projection gives a stable, useful nearest candidate.
                scale=1.0/math.sqrt((dx/rx)**2+(dy/ry)**2)
                candidates.append((QPointF(c.x()+dx*scale,c.y()+dy*scale),"nearest"))
        best=None; best_dist=tolerance; best_kind="grid"
        for point,kind in candidates:
            distance=math.hypot(pos.x()-point.x(),pos.y()-point.y())
            if distance < best_dist:
                best,best_dist,best_kind=point,distance,kind
        if best is not None:
            self.snap_type=best_kind; return best
        self.snap_type="grid"
        return QPointF(round(pos.x()/self.snap_step)*self.snap_step, round(pos.y()/self.snap_step)*self.snap_step)

    def _snap_label(self):
        return {"endpoint":"Конец", "midpoint":"Середина", "center":"Центр", "quadrant":"Квадрант", "intersection":"Пересечение", "nearest":"Ближайшая точка", "grid":"Сетка", "none":"Свободно"}.get(self.snap_type,"Сетка")

    # ---------- mouse and keyboard ----------
    def event(self, event):
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Tab and self.start_point is not None:
            self._show_input_popup()
            return True
        return super().event(event)

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1/1.15
        new_zoom = self._zoom() * factor
        if 0.03 <= new_zoom <= 80:
            self.scale(factor, factor)
        event.accept()

    def mousePressEvent(self, event):
        self.setFocus()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning=True; self._pan_start=event.position().toPoint(); self.setCursor(Qt.CursorShape.ClosedHandCursor); event.accept(); return
        if event.button() == Qt.MouseButton.RightButton:
            if self.start_point is not None:
                self._cancel_drawing()
            else:
                self._show_context_menu(event.position().toPoint())
            event.accept(); return
        if event.button() == Qt.MouseButton.LeftButton:
            self._cursor_inside_viewport = True
            view_pos=event.position().toPoint()
            self._last_mouse_pos = QPointF(view_pos)
            if self.current_tool == "select":
                hit=self._hit_test(self.mapToScene(view_pos))
                if hit:
                    if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                        self.clear_selection()
                    self.selected_shape=hit
                    self._dragging_shape=True
                    self._drag_last_pos=self.mapToScene(view_pos)
                    self.push_undo_state()
                    self.refresh_theme(); self.shape_selected.emit(hit)
                else:
                    self.clear_selection()
                    self._rubber_origin=view_pos
                    self._rubber_band.setGeometry(QRectF(view_pos,QPointF()).toRect())
                    self._rubber_band.show()
                return
            shift=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            point=self.compute_snap(self.mapToScene(view_pos),shift)
            self.snap_pos = QPointF(point)
            if self.start_point is None: self._start_shape(point)
            elif self.current_tool == "dimension" and self.dimension_stage == 1: self._finish_dimension_offset(point)
            else: self._finish_shape(point)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        self._cursor_inside_viewport = True
        view_pos=event.position().toPoint()
        self._last_mouse_pos = QPointF(view_pos)
        if self._panning:
            delta=view_pos-self._pan_start; self._pan_start=view_pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value()-delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value()-delta.y())
            return
        raw=self.mapToScene(view_pos)
        shift=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self.snap_pos=self.compute_snap(raw,shift)
        self.cursor_moved.emit(self.snap_pos.x(),-self.snap_pos.y(),self._snap_label())
        if self._rubber_origin is not None:
            rect=QRectF(self._rubber_origin,QPointF(view_pos)).normalized()
            self._rubber_band.setGeometry(rect.toRect()); return
        if self._dragging_shape and self.selected_shape is not None:
            current=self.mapToScene(view_pos); delta=current-self._drag_last_pos
            self._move_shape(self.selected_shape,delta.x(),-delta.y())
            self._drag_last_pos=current
            self.shape_selected.emit(self.selected_shape); self.scene_modified.emit(); return
        if self.start_point is not None and self.temp_item is not None:
            self._update_temp_shape(self.snap_pos)
        self.viewport().update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning=False
            self.setCursor(Qt.CursorShape.ArrowCursor if self.current_tool=="select" else Qt.CursorShape.CrossCursor)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._rubber_origin is not None:
                end=event.position().toPoint(); rect=QRectF(self._rubber_origin,QPointF(end)).normalized()
                crossing=end.x() < self._rubber_origin.x()
                scene_rect=self.mapToScene(rect.toRect()).boundingRect()
                self._select_in_rect(scene_rect,crossing)
                self._rubber_band.hide(); self._rubber_origin=None
            self._dragging_shape=False
            self._refresh_cursor_snap()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self,event):
        key=event.key(); mods=event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            if key==Qt.Key.Key_Z: self.undo(); return
            if key==Qt.Key.Key_Y: self.redo(); return
            if key==Qt.Key.Key_A:
                self.selected_shape=self.shapes_data[0] if self.shapes_data else None
                self.refresh_theme(); self.shape_selected.emit(self.selected_shape); return
        if key==Qt.Key.Key_Escape:
            if self.start_point is not None: self._cancel_drawing()
            else: self.clear_selection()
            return
        if key in (Qt.Key.Key_Delete,Qt.Key.Key_Backspace): self.delete_selected(); return
        if self.start_point is not None:
            if key==Qt.Key.Key_Backspace and self.typed_buffer:
                self.typed_buffer=self.typed_buffer[:-1]; self._update_temp_shape(self.snap_pos); return
            if key in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                if self._input_popup and self._input_popup.isVisible():
                    self._hide_input_popup(); self._apply_typed_dimensions(); return
                self._commit_input_field(); self._apply_typed_dimensions(); return
            text=event.text()
            if text and (text.isdigit() or text in ".,-+<>xX"):
                self.typed_buffer += text.replace(",",".").replace("X","x")
                self._update_temp_shape(self.snap_pos); return
        if key==Qt.Key.Key_F8:
            self.set_ortho(not (self.ortho_enabled or self.ortho_mode)); return
        if key==Qt.Key.Key_F3:
            self.set_snap_enabled(not self.snap_enabled); return
        if key==Qt.Key.Key_F7:
            self.set_grid_visible(not self.show_grid); return
        if key==Qt.Key.Key_Home:
            self.zoom_to_extents(); return
        super().keyPressEvent(event)

    def zoom_to_extents(self):
        bounds = QRectF()
        for shape in self.shapes_data:
            if shape.get("type") in ("ray", "xline"):
                continue
            item = shape.get("item")
            if item is not None:
                bounds = bounds.united(item.sceneBoundingRect())
        for dimension in self.dimension_items:
            for item in dimension.get("items", []):
                bounds = bounds.united(item.sceneBoundingRect())
        if bounds.isNull() or bounds.isEmpty():
            self.resetTransform(); self.centerOn(0, 0); return
        bounds = bounds.adjusted(-20, -20, 20, 20)
        self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)

    # ---------- selection and transforms ----------
    def _hit_test(self, scene_pos):
        tolerance = 8.0 / self._zoom()
        for shape in reversed(self.shapes_data):
            item = shape.get("item")
            if item is None:
                continue
            try:
                local = item.mapFromScene(scene_pos)
                hit_shape = item.shape()
                if hit_shape.contains(local):
                    return shape
                stroker = QPainterPathStroker()
                stroker.setWidth(2.0 * tolerance)
                if stroker.createStroke(hit_shape).contains(local):
                    return shape
                # QGraphicsLineItem's stroked shape is usually sufficient; this
                # fallback keeps very thin imported geometry selectable.
                bounds = item.sceneBoundingRect().adjusted(-tolerance, -tolerance, tolerance, tolerance)
                if bounds.contains(scene_pos) and shape.get("type") == "text":
                    return shape
            except RuntimeError:
                continue
        return None

    def _select_in_rect(self, rect, crossing=False):
        hits=[]
        for shape in self.shapes_data:
            item=shape.get("item")
            if not item:
                continue
            try:
                local_rect = item.mapFromScene(rect).boundingRect()
                if crossing:
                    if item.shape().intersects(QPainterPath(local_rect)):
                        hits.append(shape)
                elif rect.contains(item.sceneBoundingRect()):
                    hits.append(shape)
            except RuntimeError:
                continue
        self.selected_shape=hits[-1] if hits else None
        self.similar_selected_ids.clear()
        self.refresh_theme(); self.shape_selected.emit(self.selected_shape)

    def _handle_selection_click(self, view_pos):
        self.selected_shape=self._hit_test(self.mapToScene(view_pos))
        self.refresh_theme(); self.shape_selected.emit(self.selected_shape)

    def clear_selection(self):
        self.selected_shape=None; self.similar_selected_ids.clear(); self.refresh_theme(); self.shape_selected.emit(None)

    def select_shape_by_id(self, shape_id):
        self.similar_selected_ids.clear()
        self.selected_shape=next((s for s in self.shapes_data if s.get("id")==shape_id),None)
        self.refresh_theme(); self.shape_selected.emit(self.selected_shape)

    def delete_selected(self):
        if not self.selected_shape: return
        self.push_undo_state()
        item=self.selected_shape.get("item")
        if item: self.scene.removeItem(item)
        self.shapes_data.remove(self.selected_shape)
        self.selected_shape=None; self.refresh_theme(); self.shape_selected.emit(None); self.scene_modified.emit()

    def explode_selected(self):
        """Explode a compound 2D entity into editable line segments."""
        source = self.selected_shape
        if source is None:
            self.status_message = "Сначала выделите объект"
            return
        typ = source.get("type")
        points = []
        closed = False
        if typ in ("polyline", "polygon", "arc"):
            points = [tuple(pt) for pt in source.get("points", [])]
            closed = typ == "polygon"
        elif typ == "rect":
            cx, cy = source["center"]; w, h = float(source["width"]), float(source["height"])
            points = [(cx-w/2,cy-h/2),(cx+w/2,cy-h/2),(cx+w/2,cy+h/2),(cx-w/2,cy+h/2)]
            closed = True
        elif typ in ("circle", "ellipse"):
            cx, cy = source["center"]
            rx = float(source["radius"]) if typ == "circle" else float(source["rx"])
            ry = rx if typ == "circle" else float(source["ry"])
            points = [(cx+rx*math.cos(2*math.pi*i/64),cy+ry*math.sin(2*math.pi*i/64)) for i in range(64)]
            closed = True
        else:
            self.status_message = "Этот объект нельзя разобрать на сегменты"
            return
        if len(points) < 2:
            return
        self.push_undo_state()
        old_item = source.get("item")
        if old_item is not None and old_item.scene() is self.scene:
            self.scene.removeItem(old_item)
        self.shapes_data.remove(source)
        segments = list(zip(points, points[1:]))
        if closed:
            segments.append((points[-1], points[0]))
        for a, b in segments:
            raw = {k: copy.deepcopy(v) for k, v in source.items() if k not in ("item", "id", "type", "center", "width", "height", "radius", "rx", "ry", "points", "position", "text")}
            raw.update({"id": str(uuid.uuid4())[:8], "type": "line", "p1": tuple(a), "p2": tuple(b)})
            self._create_shape_from_dict(raw)
        self.selected_shape = None
        self.refresh_theme()
        self.shape_selected.emit(None)
        self.scene_modified.emit()

    def _move_shape(self, shape, dx, dy):
        """Move any supported shape in mathematical coordinates."""
        typ = shape.get("type")
        if typ in ("rect", "circle", "ellipse"):
            x, y = shape["center"]
            shape["center"] = (round(x + dx, 3), round(y + dy, 3))
        elif typ in ("line", "ray", "xline", "centerline"):
            for key in ("p1", "p2"):
                x, y = shape[key]
                shape[key] = (round(x + dx, 3), round(y + dy, 3))
        elif typ in ("polyline", "polygon", "arc"):
            shape["points"] = [(round(x + dx, 3), round(y + dy, 3)) for x, y in shape["points"]]
        elif typ == "text":
            x, y = shape["position"]
            shape["position"] = (round(x + dx, 3), round(y + dy, 3))
        self.sync_item_from_data(shape)

    def sync_item_from_data(self, shape):
        """Rebuild the visual item from canonical shape data after edits."""
        old = shape.get("item")
        if old is not None and old.scene() is self.scene:
            self.scene.removeItem(old)
        replacement = self._make_graphic_item(shape)
        if replacement is not None:
            shape["item"] = replacement
            self.scene.addItem(replacement)
            self._apply_layer_visibility(shape)
        self.refresh_theme()
        self.scene_modified.emit()

    update_shape_geometry = sync_item_from_data

    # ---------- creation and dynamic input ----------
    def _make_graphic_item(self, shape):
        """Build a scene item from a serializable geometry dictionary."""
        typ = shape.get("type")
        if typ in ("line", "ray", "xline", "centerline"):
            a = self._from_data_point(shape["p1"]); b = self._from_data_point(shape["p2"])
            if typ in ("ray", "xline"):
                dx, dy = b.x()-a.x(), b.y()-a.y()
                length = math.hypot(dx, dy)
                if length > 1e-9:
                    ux, uy = dx/length, dy/length
                    extent = 20000.0
                    if typ == "ray":
                        b = QPointF(a.x()+ux*extent, a.y()+uy*extent)
                    else:
                        a = QPointF(a.x()-ux*extent, a.y()-uy*extent)
                        b = QPointF(b.x()+ux*extent, b.y()+uy*extent)
            item = QGraphicsLineItem(a.x(), a.y(), b.x(), b.y())
        elif typ == "rect":
            center = self._from_data_point(shape["center"]); cx, cy = center.x(), center.y(); w=float(shape["width"]); h=float(shape["height"])
            item = QGraphicsRectItem(QRectF(cx-w/2, cy-h/2, w, h))
        elif typ in ("circle", "ellipse"):
            center = self._from_data_point(shape["center"]); cx, cy = center.x(), center.y()
            if typ == "circle": rx=ry=shape["radius"]
            else: rx=shape["rx"]; ry=shape["ry"]
            item = QGraphicsEllipseItem(QRectF(cx-rx, cy-ry, 2*rx, 2*ry))
        elif typ in ("polyline", "polygon", "arc"):
            pts = [self._from_data_point(p) for p in shape.get("points", [])]
            path = QPainterPath()
            if pts:
                path.moveTo(pts[0])
                for pt in pts[1:]: path.lineTo(pt)
                if typ == "polygon": path.closeSubpath()
                if typ == "arc" and len(pts) >= 3:
                    # Arc is stored as sampled points so it remains stable in every file version.
                    pass
            item = QGraphicsPathItem(path)
        elif typ == "text":
            item = QGraphicsSimpleTextItem(shape.get("text", "Текст"))
            item.setFont(QFont(self.theme.config["font_family"], max(6, int(shape.get("height", 10)))))
            item.setPos(self._from_data_point(shape["position"]))
            item.setRotation(float(shape.get("rotation", 0.0)))
        else:
            return None
        item.setPen(self._get_stroke_pen(is_construction=shape.get("type") in ("ray", "xline", "centerline"), is_dimension=shape.get("type") == "centerline"))
        if typ == "text":
            item.setBrush(QColor(self.theme.colors["text"]))
        elif shape.get("fill") == "hatch" and hasattr(item, "setBrush"):
            item.setBrush(QBrush(QColor(self.theme.colors["accent"]), Qt.BrushStyle.BDiagPattern))
        elif shape.get("fill") == "solid" and hasattr(item, "setBrush"):
            fill = QColor(self.theme.colors["accent"]); fill.setAlpha(70)
            item.setBrush(QBrush(fill))
        return item

    def _start_shape(self,pos):
        # Commands that operate on an existing entity or report a measurement.
        if self.current_tool in ("hatch", "solid"):
            if self.selected_shape is None:
                self.report_message.emit("Сначала выделите замкнутый объект для заливки.")
                return
            if self.selected_shape.get("type") not in ("rect", "circle", "ellipse", "polygon"):
                self.report_message.emit("Заливка доступна для прямоугольников, окружностей, эллипсов и многоугольников.")
                return
            self.push_undo_state()
            self.selected_shape["fill"] = "hatch" if self.current_tool == "hatch" else "solid"
            self.sync_item_from_data(self.selected_shape)
            self.scene_modified.emit()
            self.report_message.emit("Добавлена штриховка." if self.current_tool == "hatch" else "Добавлена сплошная заливка.")
            return
        if self.current_tool == "select_similar":
            if self.selected_shape is None:
                self.report_message.emit("Сначала выделите объект, чтобы найти похожие.")
            else:
                source = self.selected_shape
                keys = ("type", "fill", "layer", "op_3d", "op_mode")
                self.similar_selected_ids = {s.get("id") for s in self.shapes_data
                    if all(s.get(k) == source.get(k) for k in keys)}
                self.refresh_theme()
                self.report_message.emit(f"Выбрано похожих объектов: {len(self.similar_selected_ids)}")
            return
        if self.current_tool == "match_properties":
            target = self._hit_test(pos)
            source = self._match_source
            if source is None:
                self.report_message.emit("Сначала выделите объект-источник, затем включите «Свойства».")
            elif target is None:
                self.report_message.emit("Щёлкните по объекту, которому нужно передать свойства.")
            elif target is source:
                self.report_message.emit("Это объект-источник. Выберите другой объект.")
            else:
                self.push_undo_state()
                for key in ("fill", "layer", "op_3d", "depth_3d", "op_mode", "op_depth", "z_offset"):
                    if key in source: target[key] = copy.deepcopy(source[key])
                    elif key in target and key in ("fill",): target.pop(key, None)
                self._apply_layer_visibility(target)
                self.sync_item_from_data(target)
                self.report_message.emit("Свойства объекта скопированы.")
            return
        if self.current_tool == "layers":
            self._show_layers_menu()
            return
        if self.current_tool == "blocks":
            self._show_blocks_menu(pos)
            return
        if self.current_tool in ("trim", "extend"):
            self._trim_or_extend(pos, self.current_tool == "extend")
            return
        if self.current_tool in ("fillet", "chamfer"):
            self._corner_edit(pos, self.current_tool)
            return
        if self.current_tool == "join":
            self._join_at(pos)
            return
        if self.current_tool == "zoom_selection":
            if self.selected_shape and self.selected_shape.get("item"):
                bounds = self.selected_shape["item"].sceneBoundingRect()
                if bounds.width() > 0 and bounds.height() > 0:
                    bounds.adjust(-15, -15, 15, 15)
                    self.fitInView(bounds, Qt.AspectRatioMode.KeepAspectRatio)
                    self.report_message.emit("Масштаб подогнан под выбранный объект.")
            else:
                self.report_message.emit("Сначала выделите объект.")
            return
        if self.current_tool == "area":
            if self.selected_shape is None:
                self.report_message.emit("Выделите замкнутый объект, чтобы измерить площадь.")
                return
            area, perimeter = self._shape_area_perimeter(self.selected_shape)
            if area is None:
                self.report_message.emit("Для этого типа объекта расчёт площади пока недоступен.")
            else:
                self.report_message.emit(f"Площадь: {area:.2f} мм²  |  Периметр: {perimeter:.2f} мм")
            return
        if self.current_tool in ("copy", "rotate", "mirror", "scale", "offset", "array"):
            if self.selected_shape is None:
                self.start_point=None; return
            if self.current_tool == "array":
                count, ok = QInputDialog.getInt(self, "Массив", "Количество копий:", 3, 2, 100)
                if not ok:
                    self.start_point=None; return
                self._array_count = int(count)
            self.start_point=QPointF(pos); self.temp_item=QGraphicsLineItem(pos.x(),pos.y(),pos.x(),pos.y())
            self.temp_item.setPen(self._get_stroke_pen(is_construction=True)); self.scene.addItem(self.temp_item)
            return
        self.start_point=QPointF(pos); self.typed_buffer=""; self._input_values=[]; self._input_field=0
        self._input_fields=["Длина","Угол"] if self.current_tool in ("line","dimension","ray","xline","centerline","measure") else (["Ширина","Высота"] if self.current_tool in ("rect","ellipse") else (["Радиус"] if self.current_tool == "circle" else []))
        if self.current_tool == "polygon":
            from PySide6.QtWidgets import QInputDialog
            sides, ok = QInputDialog.getInt(self, "Многоугольник", "Количество сторон:", 6, 3, 64)
            if not ok:
                self.start_point = None
                return
            self._polygon_sides = int(sides)
        if self.current_tool in ("line","dimension","ray","xline","centerline","measure","dim_radius","dim_diameter","dim_angle","leader"):
            self.temp_item=QGraphicsLineItem(pos.x(),pos.y(),pos.x(),pos.y())
        elif self.current_tool=="rect": self.temp_item=QGraphicsRectItem(QRectF(pos,pos))
        elif self.current_tool in ("circle","ellipse"): self.temp_item=QGraphicsEllipseItem(QRectF(pos,pos))
        elif self.current_tool in ("polyline","polygon","arc"):
            self.temp_item=QGraphicsPathItem(); self._geometry_points=[QPointF(pos)]
        elif self.current_tool == "text":
            self.push_undo_state()
            from PySide6.QtWidgets import QInputDialog
            value, ok = QInputDialog.getText(self, "Текст", "Введите текст:")
            if ok and value.strip():
                raw={"id":str(uuid.uuid4())[:8],"type":"text","position":self._to_data_point(pos),"text":value,"height":10.0}
                self._create_shape_from_dict(raw); self.scene_modified.emit()
            self.start_point=None; return
        else:
            self.start_point=None; return
        self.temp_item.setPen(self._get_stroke_pen(is_dimension=self.current_tool in ("dimension", "centerline"))); self.scene.addItem(self.temp_item)
        self.temp_label=QGraphicsSimpleTextItem("")
        self.temp_label.setBrush(QColor(self.theme.colors["accent"]))
        self.temp_label.setFont(QFont(self.theme.config["font_family"],9,QFont.Weight.Bold))
        self.temp_label.setFlag(QGraphicsSimpleTextItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.scene.addItem(self.temp_label)
        self._update_temp_shape(pos)

    def _apply_layer_visibility(self, shape):
        item = shape.get("item")
        if item is not None:
            item.setVisible(bool(self.layers.get(shape.get("layer", "0"), True)))

    def _show_layers_menu(self):
        menu=QMenu(self)
        for name in sorted(self.layers):
            layer_menu=menu.addMenu(("● " if name==self.active_layer else "")+name)
            make_current=layer_menu.addAction("Сделать текущим")
            make_current.setData(("current",name))
            toggle=layer_menu.addAction("Скрыть слой" if self.layers[name] else "Показать слой")
            toggle.setData(("visibility",name))
        menu.addSeparator()
        create=menu.addAction("＋ Создать слой…")
        chosen=menu.exec(self.mapToGlobal(self.viewport().rect().center()))
        if chosen is None:return
        if chosen is create:
            name,ok=QInputDialog.getText(self,"Новый слой","Название слоя:")
            name=name.strip()
            if ok and name:
                if name in self.layers:
                    self.report_message.emit("Слой с таким названием уже существует.");return
                self.push_undo_state();self.layers[name]=True;self.active_layer=name
                self.report_message.emit(f"Создан и активирован слой «{name}».")
            return
        data=chosen.data()
        if not data:return
        action,name=data
        if action=="current":
            self.active_layer=name
            self.report_message.emit(f"Текущий слой: {name}")
        elif action=="visibility":
            self.push_undo_state();self.layers[name]=not self.layers.get(name,True)
            for shape in self.shapes_data:
                if shape.get("layer","0")==name and shape.get("item"):
                    shape["item"].setVisible(self.layers[name])
            self.report_message.emit(f"Слой «{name}»: {'видим' if self.layers[name] else 'скрыт'}")

    def _show_blocks_menu(self, click_pos):
        menu=QMenu(self)
        create=menu.addAction("Создать блок из выделенного объекта…")
        create.setEnabled(self.selected_shape is not None)
        insert_menu=menu.addMenu("Вставить блок")
        if self.block_library:
            for name in sorted(self.block_library):
                act=insert_menu.addAction(name); act.setData(name)
        else:
            insert_menu.setEnabled(False)
        chosen=menu.exec(self.mapToGlobal(self.viewport().rect().center()))
        if chosen is None:return
        if chosen is create:
            name,ok=QInputDialog.getText(self,"Создать блок","Имя блока:")
            name=name.strip()
            if not ok or not name:return
            if name in self.block_library:
                self.report_message.emit("Блок с таким именем уже существует.");return
            self.push_undo_state()
            self.block_library[name]={k:copy.deepcopy(v) for k,v in self.selected_shape.items() if k!="item"}
            self.report_message.emit(f"Блок «{name}» создан. Его можно вставлять через «Блоки».")
        else:
            name=chosen.data()
            if name not in self.block_library:return
            template=copy.deepcopy(self.block_library[name])
            anchor=self._shape_anchor(template)
            click=QPointF(click_pos)
            self._translate_raw(template,click.x()-anchor.x(),-click.y()-anchor.y())
            template["id"]=str(uuid.uuid4())[:8];template["block_name"]=name;template["layer"]=self.active_layer
            self.push_undo_state();self._create_shape_from_dict(template);self.scene_modified.emit()
            self.report_message.emit(f"Вставлен блок «{name}» в центр вида.")

    def _shape_anchor(self, raw):
        typ=raw.get("type")
        if typ in ("rect","circle","ellipse"):
            return self._from_data_point(raw["center"])
        if typ in ("line","ray","xline","centerline"):
            return self._from_data_point(raw["p1"])
        if typ=="text":return self._from_data_point(raw["position"])
        pts=raw.get("points",[])
        return self._from_data_point(pts[0]) if pts else QPointF()

    @staticmethod
    def _line_intersection(a1, a2, b1, b2, segment_a=True, segment_b=True):
        x1,y1=a1.x(),a1.y(); x2,y2=a2.x(),a2.y(); x3,y3=b1.x(),b1.y(); x4,y4=b2.x(),b2.y()
        den=(x1-x2)*(y3-y4)-(y1-y2)*(x3-x4)
        if abs(den)<1e-10: return None
        t=((x1-x3)*(y3-y4)-(y1-y3)*(x3-x4))/den
        u=-((x1-x2)*(y1-y2)-(y1-y2)*(x3-x4))/den
        if segment_a and not (-1e-8 <= t <= 1+1e-8): return None
        if segment_b and not (-1e-8 <= u <= 1+1e-8): return None
        return QPointF(x1+t*(x2-x1), y1+t*(y2-y1))

    def _trim_or_extend(self, click_pos, extend=False):
        boundary=self._trim_boundary
        target=self._hit_test(click_pos)
        if boundary is None or target is None or target is boundary:
            self.report_message.emit("Сначала выделите режущую/граничную линию, затем щёлкните по изменяемому отрезку.")
            return
        if boundary.get("type") != "line" or target.get("type") != "line":
            self.report_message.emit("Пока Trim/Extend поддерживает два отрезка."); return
        a1=self._from_data_point(boundary["p1"]); a2=self._from_data_point(boundary["p2"])
        b1=self._from_data_point(target["p1"]); b2=self._from_data_point(target["p2"])
        ip=self._line_intersection(a1,a2,b1,b2,True,False)
        if ip is None:
            self.report_message.emit("Отрезки не пересекаются (или граничный отрезок параллелен)."); return
        d1=math.hypot(ip.x()-b1.x(),ip.y()-b1.y()); d2=math.hypot(ip.x()-b2.x(),ip.y()-b2.y())
        if extend:
            seg_len=math.hypot(b2.x()-b1.x(),b2.y()-b1.y())
            if d1 <= seg_len+1e-6 and d2 <= seg_len+1e-6:
                self.report_message.emit("Отрезок уже пересекает граничный объект; удлинять нечего."); return
            endpoint="p1" if d1>d2 else "p2"
            new_value=self._to_data_point(ip)
        else:
            # Trim the side nearest the click point; the intersection is the new endpoint.
            endpoint="p1" if math.hypot(click_pos.x()-b1.x(),click_pos.y()-b1.y()) < math.hypot(click_pos.x()-b2.x(),click_pos.y()-b2.y()) else "p2"
            new_value=self._to_data_point(ip)
        self.push_undo_state(); target[endpoint]=new_value; self.sync_item_from_data(target)
        self.report_message.emit("Отрезок удлинён." if extend else "Отрезок обрезан.")

    def _corner_edit(self, click_pos, mode):
        shape=self.selected_shape
        if shape is None or shape.get("type") not in ("polyline", "polygon"):
            self.report_message.emit("Выберите полилинию или многоугольник."); return
        pts=[self._from_data_point(p) for p in shape.get("points", [])]
        if len(pts)<3:
            self.report_message.emit("Для операции нужно минимум три вершины."); return
        closed=shape.get("type")=="polygon"
        candidates=range(len(pts)) if closed else range(1,len(pts)-1)
        if not candidates:
            self.report_message.emit("У открытой полилинии нет подходящей внутренней вершины."); return
        idx=min(candidates,key=lambda i:math.hypot(pts[i].x()-click_pos.x(),pts[i].y()-click_pos.y()))
        amount,ok=QInputDialog.getDouble(self,"Скругление" if mode=="fillet" else "Фаска", "Радиус:" if mode=="fillet" else "Длина фаски:", 5.0,0.1,10000.0,2)
        if not ok:return
        prev=pts[(idx-1)%len(pts)]; v=pts[idx]; nxt=pts[(idx+1)%len(pts)]
        l1=math.hypot(prev.x()-v.x(),prev.y()-v.y()); l2=math.hypot(nxt.x()-v.x(),nxt.y()-v.y())
        if min(l1,l2)<1e-8:return
        u1=QPointF((prev.x()-v.x())/l1,(prev.y()-v.y())/l1); u2=QPointF((nxt.x()-v.x())/l2,(nxt.y()-v.y())/l2)
        if mode=="chamfer":
            d=min(amount,l1*0.45,l2*0.45)
            q1=QPointF(v.x()+u1.x()*d,v.y()+u1.y()*d); q2=QPointF(v.x()+u2.x()*d,v.y()+u2.y()*d)
            replacement=[q1,q2]
        else:
            dot=max(-0.999999,min(0.999999,u1.x()*u2.x()+u1.y()*u2.y()))
            theta=math.acos(dot)
            tangent=min(amount/math.tan(theta/2),l1*0.45,l2*0.45)
            if tangent<=0:return
            q1=QPointF(v.x()+u1.x()*tangent,v.y()+u1.y()*tangent); q2=QPointF(v.x()+u2.x()*tangent,v.y()+u2.y()*tangent)
            bis=QPointF(u1.x()+u2.x(),u1.y()+u2.y()); bl=math.hypot(bis.x(),bis.y())
            if bl<1e-8:return
            center_dist=amount/math.sin(theta/2)
            center=QPointF(v.x()+bis.x()/bl*center_dist,v.y()+bis.y()/bl*center_dist)
            aa=math.atan2(q1.y()-center.y(),q1.x()-center.x()); ab=math.atan2(q2.y()-center.y(),q2.x()-center.x())
            delta=(ab-aa+math.pi*3)%(2*math.pi)-math.pi
            replacement=[QPointF(center.x()+amount*math.cos(aa+delta*j/12),center.y()+amount*math.sin(aa+delta*j/12)) for j in range(13)]
        self.push_undo_state()
        newpts=pts[:idx]+replacement+pts[idx+1:]
        if closed and idx==0: newpts=newpts[1:]+newpts[:1]
        shape["points"]=[self._to_data_point(q) for q in newpts]
        self.sync_item_from_data(shape); self.report_message.emit("Скругление выполнено." if mode=="fillet" else "Фаска выполнена.")

    def _join_at(self, click_pos):
        first=self.selected_shape; second=self._hit_test(click_pos)
        if first is None or second is None or first is second:
            self.report_message.emit("Выделите первый отрезок, включите «Объединить» и щёлкните по второму."); return
        def ends(sh):
            if sh.get("type")=="line": return [self._from_data_point(sh["p1"]),self._from_data_point(sh["p2"])]
            if sh.get("type")=="polyline": return [self._from_data_point(p) for p in sh.get("points",[])]
            return None
        a,b=ends(first),ends(second)
        if not a or not b:
            self.report_message.emit("Объединение пока поддерживает отрезки и полилинии."); return
        tol=1.0/self._zoom()+0.5
        pairs=[(math.hypot(a[-1].x()-b[0].x(),a[-1].y()-b[0].y()),a+b[1:]),
               (math.hypot(a[-1].x()-b[-1].x(),a[-1].y()-b[-1].y()),a+b[-2::-1]),
               (math.hypot(a[0].x()-b[-1].x(),a[0].y()-b[-1].y()),b+a[1:]),
               (math.hypot(a[0].x()-b[0].x(),a[0].y()-b[0].y()),list(reversed(b))+a[1:])]
        dist,pts=min(pairs,key=lambda x:x[0])
        if dist>tol:
            self.report_message.emit("Концы объектов должны соприкасаться (допуск 1 мм). "); return
        self.push_undo_state()
        for sh in (first,second):
            if sh.get("item") and sh["item"].scene() is self.scene:self.scene.removeItem(sh["item"])
            self.shapes_data.remove(sh)
        raw={"id":str(uuid.uuid4())[:8],"type":"polyline","points":[self._to_data_point(q) for q in pts],"layer":first.get("layer","0")}
        self._create_shape_from_dict(raw); self.selected_shape=None; self.refresh_theme(); self.shape_selected.emit(None); self.scene_modified.emit()
        self.report_message.emit("Объекты объединены в полилинию.")

    def _show_input_popup(self):
        if self._input_popup is None:
            self._input_popup=QFrame(self.viewport())
            self._input_popup.setObjectName("dynamicInputPopup")
            self._input_popup.setStyleSheet("QFrame#dynamicInputPopup { background:#252936; border:1px solid #f97316; border-radius:5px; } QLabel { color:#eeeeee; padding:2px; } QLineEdit { background:#151922; color:#ffffff; border:1px solid #596273; padding:3px; min-width:82px; }")
            layout=QVBoxLayout(self._input_popup); layout.setContentsMargins(7,6,7,6); layout.setSpacing(4)
            self._input_edits=[]
            for i,name in enumerate(self._input_fields):
                row=QHBoxLayout(); label=QLabel(name+":"); edit=QLineEdit()
                edit.setPlaceholderText("Авто")
                edit.installEventFilter(self)
                edit.textChanged.connect(lambda text, index=i: self._popup_value_changed(index,text))
                edit.returnPressed.connect(self._accept_dynamic_input)
                row.addWidget(label); row.addWidget(edit); layout.addLayout(row); self._input_edits.append(edit)
            self._input_popup.adjustSize()
        self._input_popup.move(self.mapFromGlobal(self.cursor().pos()) + QPointF(16,16).toPoint())
        self._input_popup.show(); self._input_popup.raise_()
        if self._input_edits:
            self._input_edits[0].setFocus(); self._input_edits[0].selectAll()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.FocusIn and watched in self._input_edits:
            watched.selectAll()
        return super().eventFilter(watched, event)

    def _accept_dynamic_input(self):
        self._hide_input_popup()
        self._apply_typed_dimensions()

    def _popup_value_changed(self,index,text):
        if len(self._input_values)<=index: self._input_values.extend([None]*(index+1-len(self._input_values)))
        try: self._input_values[index]=float(text.replace(",",".")) if text.strip() else None
        except ValueError: self._input_values[index]=None
        self._update_temp_shape(self.snap_pos)

    def _hide_input_popup(self):
        if self._input_popup:
            self._input_popup.hide()
            self._input_popup.deleteLater()
            self._input_popup=None
        self._input_edits=[]

    def _cycle_input_field(self):
        self._commit_input_field()
        if self._input_fields: self._input_field=(self._input_field+1)%len(self._input_fields)
        self._update_temp_shape(self.snap_pos)

    def _commit_input_field(self):
        if not self.typed_buffer.strip(): return
        try: value=float(self.typed_buffer.replace(",","."))
        except ValueError: return
        if len(self._input_values)<=self._input_field:
            self._input_values.extend([None]*(self._input_field+1-len(self._input_values)))
        self._input_values[self._input_field]=value
        self.typed_buffer=""

    def _dynamic_target(self, cursor):
        p1=self.start_point
        dx=cursor.x()-p1.x(); dy=cursor.y()-p1.y()
        dist=math.hypot(dx,dy); angle=math.degrees(math.atan2(-dy,dx))
        if self.current_tool in ("line", "dimension", "ray", "xline", "centerline", "measure", "dim_radius", "dim_diameter", "dim_angle", "leader"):
            length=self._input_values[0] if len(self._input_values)>0 and self._input_values[0] is not None else None
            typed_angle=self._input_values[1] if len(self._input_values)>1 and self._input_values[1] is not None else None
            if self.typed_buffer:
                try:
                    val=float(self.typed_buffer.replace(",","."))
                    if self._input_field==0: length=val
                    else: typed_angle=val
                except ValueError:
                    pass
            if length is not None:
                angle=typed_angle if typed_angle is not None else angle
                rad=math.radians(angle)
                return QPointF(p1.x()+length*math.cos(rad),p1.y()-length*math.sin(rad)),length,angle
        elif self.current_tool in ("rect", "ellipse"):
            w=self._input_values[0] if len(self._input_values)>0 and self._input_values[0] is not None else None
            h=self._input_values[1] if len(self._input_values)>1 and self._input_values[1] is not None else None
            if self.typed_buffer:
                try:
                    val=float(self.typed_buffer.replace(",","."))
                    if self._input_field==0: w=val
                    else: h=val
                except ValueError:
                    pass
            if w is not None or h is not None:
                return QPointF(p1.x()+(w if w is not None else dx),
                               p1.y()-(h if h is not None else -dy)),None,None
        elif self.current_tool=="circle":
            radius=self._input_values[0] if self._input_values and self._input_values[0] is not None else None
            if self.typed_buffer:
                try: radius=float(self.typed_buffer.replace(",","."))
                except ValueError: pass
            if radius is not None:
                return QPointF(p1.x()+radius,p1.y()),None,None
        return cursor,dist,angle

    def _update_temp_shape(self,end_pos):
        if not self.temp_item or self.start_point is None: return
        if self.current_tool in ("copy", "rotate", "mirror", "scale", "offset", "array"):
            self.temp_item.setLine(self.start_point.x(),self.start_point.y(),end_pos.x(),end_pos.y()); return
        if self.current_tool == "dimension" and self.dimension_stage == 1:
            self._update_dimension_preview(end_pos); return
        target, length, angle=self._dynamic_target(end_pos); p1=self.start_point; suffix=f"  | {self._input_fields[self._input_field]}: {self.typed_buffer}" if self.typed_buffer else ""
        if self.current_tool in ("line","dimension","centerline","measure","dim_radius","dim_diameter","dim_angle","leader"):
            self.temp_item.setLine(p1.x(),p1.y(),target.x(),target.y())
            d=math.hypot(target.x()-p1.x(),target.y()-p1.y()); a=math.degrees(math.atan2(-(target.y()-p1.y()),target.x()-p1.x()))
            self.temp_label.setText(f"{d:.2f} мм  ∠ {a:.1f}°{suffix}")
            self.temp_label.setPos((p1.x()+target.x())/2,(p1.y()+target.y())/2)
        elif self.current_tool=="rect":
            rect=QRectF(p1,target).normalized(); self.temp_item.setRect(rect)
            self.temp_label.setText(f"{rect.width():.2f} × {rect.height():.2f} мм{suffix}"); self.temp_label.setPos(rect.center())
        elif self.current_tool=="circle":
            radius=math.hypot(target.x()-p1.x(),target.y()-p1.y()); self.temp_item.setRect(QRectF(p1.x()-radius,p1.y()-radius,2*radius,2*radius))
            self.temp_label.setText(f"Ø {radius*2:.2f} мм  R {radius:.2f} мм{suffix}"); self.temp_label.setPos(target)
        elif self.current_tool=="ellipse":
            rect=QRectF(p1,target).normalized(); self.temp_item.setRect(rect)
            self.temp_label.setText(f"{rect.width():.2f} × {rect.height():.2f} мм"); self.temp_label.setPos(rect.center())
        elif self.current_tool in ("polyline","polygon","arc"):
            pts=getattr(self,"_geometry_points",[p1]); path=QPainterPath(pts[0])
            path.lineTo(target)
            if self.current_tool=="polygon":
                radius=math.hypot(target.x()-p1.x(),target.y()-p1.y()); count=getattr(self,"_polygon_sides",6)
                poly=[QPointF(p1.x()+radius*math.cos(2*math.pi*i/count),p1.y()+radius*math.sin(2*math.pi*i/count)) for i in range(count)]
                path=QPainterPath(poly[0]); [path.lineTo(pt) for pt in poly[1:]]; path.closeSubpath()
            elif self.current_tool=="arc":
                radius=math.hypot(target.x()-p1.x(),target.y()-p1.y()); a0=math.atan2(p1.y()-target.y(),p1.x()-target.x())
                path=QPainterPath(QPointF(target.x()+radius*math.cos(a0),target.y()+radius*math.sin(a0)))
                for i in range(1,33):
                    a=a0+math.pi*i/32; path.lineTo(target.x()+radius*math.cos(a),target.y()+radius*math.sin(a))
            self.temp_item.setPath(path)
        elif self.current_tool in ("ray","xline"):
            dx=target.x()-p1.x(); dy=target.y()-p1.y(); length=max(10000.0,math.hypot(dx,dy)*100)
            norm=max(1e-9,math.hypot(dx,dy)); sign=1 if self.current_tool=="ray" else 10000
            a=QPointF(p1.x()-dx/norm*length*(0 if sign==1 else 1),p1.y()-dy/norm*length*(0 if sign==1 else 1))
            b=QPointF(p1.x()+dx/norm*length,p1.y()+dy/norm*length)
            self.temp_item.setLine(a.x(),a.y(),b.x(),b.y())

    def _apply_typed_dimensions(self):
        if not self.typed_buffer and not any(v is not None for v in self._input_values): return
        self._commit_input_field()
        target,_,_=self._dynamic_target(self.snap_pos)
        self._finish_shape(target)

    def _finish_shape(self,end_pos):
        if self.start_point is None: return
        p1=self.start_point; p2=QPointF(end_pos)
        if math.hypot(p2.x()-p1.x(),p2.y()-p1.y())<1e-7:
            self._cancel_drawing(); return
        if self.current_tool in ("copy", "rotate", "mirror", "scale", "offset", "array"):
            self._apply_edit_operation(p1,p2)
            self._cancel_drawing()
            self.scene_modified.emit()
            return
        if self.current_tool=="dimension":
            self.dimension_stage=1
            self.dimension_p2=QPointF(p2)
            self._update_dimension_preview(self.snap_pos)
            return
        if self.current_tool in ("dim_radius", "dim_diameter"):
            self._place_radial_dimension(p1, p2, self.current_tool == "dim_diameter")
            self._cancel_drawing()
            return
        if self.current_tool == "dim_angle":
            if self.dimension_stage == 0:
                self.dimension_stage = 1
                self.dimension_p2 = QPointF(p2)
                self.temp_item.setLine(p1.x(), p1.y(), p2.x(), p2.y())
                return
            vertex = p1
            self._place_angular_dimension(vertex, self.dimension_p2, p2)
            self._cancel_drawing()
            return
        if self.current_tool == "leader":
            text, ok = QInputDialog.getText(self, "Выноска", "Текст выноски:")
            if ok and text.strip():
                self._place_leader(p1, p2, text.strip())
            self._cancel_drawing()
            return
        if self.current_tool == "measure":
            length = math.hypot(p2.x()-p1.x(), p2.y()-p1.y())
            angle = math.degrees(math.atan2(-(p2.y()-p1.y()), p2.x()-p1.x()))
            self.report_message.emit(f"Расстояние: {length:.2f} мм  |  Угол: {angle:.2f}°")
            self._cancel_drawing()
            return
        else:
            self.push_undo_state()
            if self.current_tool=="line":
                shape={"id":str(uuid.uuid4())[:8],"type":"line","p1":self._to_data_point(p1),"p2":self._to_data_point(p2),"op_3d":"auto","depth_3d":5.0,"op_mode":"auto","op_depth":10.0,"z_offset":0.0,"item":self.temp_item}
                self.scene.removeItem(self.temp_label); self.shapes_data.append(shape)
            elif self.current_tool=="rect":
                rect=QRectF(p1,p2).normalized()
                shape={"id":str(uuid.uuid4())[:8],"type":"rect","center":self._to_data_point(rect.center()),"width":round(rect.width(),3),"height":round(rect.height(),3),"op_3d":"auto","depth_3d":5.0,"op_mode":"auto","op_depth":10.0,"z_offset":0.0,"item":self.temp_item}
                self.scene.removeItem(self.temp_label); self.shapes_data.append(shape)
            elif self.current_tool=="circle":
                radius=math.hypot(p2.x()-p1.x(),p2.y()-p1.y())
                shape={"id":str(uuid.uuid4())[:8],"type":"circle","center":self._to_data_point(p1),"radius":round(radius,3),"op_3d":"auto","depth_3d":5.0,"op_mode":"auto","op_depth":10.0,"z_offset":0.0,"item":self.temp_item}
                self.scene.removeItem(self.temp_label); self.shapes_data.append(shape)
            elif self.current_tool=="ellipse":
                rect=QRectF(p1,p2).normalized(); shape={"id":str(uuid.uuid4())[:8],"type":"ellipse","center":self._to_data_point(rect.center()),"rx":round(rect.width()/2,3),"ry":round(rect.height()/2,3),"item":self.temp_item}
                self.scene.removeItem(self.temp_label); self.shapes_data.append(shape)
            elif self.current_tool in ("polyline","polygon","arc"):
                if self.current_tool=="polyline" and getattr(self,"_active_polyline",None):
                    existing=next((x for x in self.shapes_data if x.get("id")==self._active_polyline),None)
                    if existing:
                        existing["points"].append(self._to_data_point(p2))
                        self.scene.removeItem(existing["item"])
                        existing["item"]=self._make_graphic_item(existing); self.scene.addItem(existing["item"])
                        self.scene.removeItem(self.temp_item); self.scene.removeItem(self.temp_label)
                        self.temp_item=self.temp_label=None
                        self.shape_selected.emit(None); self.scene_modified.emit()
                        self.start_point=None; self.typed_buffer=""; self._input_values=[]; self._input_fields=[]; self._hide_input_popup()
                        self._start_shape(p2)
                        return
                if self.current_tool=="polygon":
                    sides=getattr(self,"_polygon_sides",6)
                    radius=math.hypot(p2.x()-p1.x(),p2.y()-p1.y())
                    pts=[QPointF(p1.x()+radius*math.cos(2*math.pi*i/sides),
                                 p1.y()+radius*math.sin(2*math.pi*i/sides)) for i in range(sides)]
                    typ="polygon"
                elif self.current_tool=="arc":
                    radius=math.hypot(p2.x()-p1.x(),p2.y()-p1.y()); a0=math.atan2(p1.y()-p2.y(),p1.x()-p2.x()); pts=[QPointF(p2.x()+radius*math.cos(a0+math.pi*i/32),p2.y()+radius*math.sin(a0+math.pi*i/32)) for i in range(33)]; typ="arc"
                else: pts=[p1,p2]; typ="polyline"
                shape={"id":str(uuid.uuid4())[:8],"type":typ,"points":[self._to_data_point(p) for p in pts],"item":self.temp_item}
                self.scene.removeItem(self.temp_label); self.shapes_data.append(shape)
                if typ=="polyline": self._active_polyline=shape["id"]
            elif self.current_tool in ("ray","xline","centerline"):
                shape={"id":str(uuid.uuid4())[:8],"type":self.current_tool,"p1":self._to_data_point(p1),"p2":self._to_data_point(p2),"item":self.temp_item}
                self.scene.removeItem(self.temp_label); self.shapes_data.append(shape)
            else:
                self._cancel_drawing(); return
            if "shape" in locals():
                shape.setdefault("layer", self.active_layer)
            self.temp_item=self.temp_label=None
            self.shape_selected.emit(None); self.scene_modified.emit()
        self.start_point=None; self.typed_buffer=""; self._input_values=[]; self._input_fields=[]
        self._hide_input_popup()
        self.polyline_origin=None
        # LINE behaves like a continuous CAD polyline: each click adds a segment;
        # right-click or Esc ends the command.
        if self.current_tool in ("line", "polyline"):
            self._start_shape(p2)

    def _apply_edit_operation(self, base, target):
        """Apply copy/rotate/mirror/scale to every supported 2D entity."""
        source = self.selected_shape
        if source is None:
            return
        op = self.current_tool
        raw = {k: copy.deepcopy(v) for k, v in source.items() if k != "item"}
        if op == "offset":
            typ = raw.get("type")
            if typ == "line":
                a=self._from_data_point(raw["p1"]); b=self._from_data_point(raw["p2"])
                dx,dy=b.x()-a.x(),b.y()-a.y(); length=math.hypot(dx,dy)
                if length < 1e-9: return
                nx,ny=-dy/length,dx/length
                distance=(target.x()-base.x())*nx+(target.y()-base.y())*ny
                self.push_undo_state()
                self._translate_raw(raw,nx*distance,-ny*distance)
            elif typ == "rect":
                distance=math.hypot(target.x()-base.x(),target.y()-base.y())
                self.push_undo_state()
                raw["width"] = round(max(0.001,float(raw["width"])+2*distance),3)
                raw["height"] = round(max(0.001,float(raw["height"])+2*distance),3)
            elif typ == "circle":
                distance=math.hypot(target.x()-base.x(),target.y()-base.y())
                self.push_undo_state()
                raw["radius"] = round(max(0.001,float(raw["radius"])+distance),3)
            elif typ == "ellipse":
                distance=math.hypot(target.x()-base.x(),target.y()-base.y())
                self.push_undo_state()
                raw["rx"] = round(max(0.001,float(raw["rx"])+distance),3)
                raw["ry"] = round(max(0.001,float(raw["ry"])+distance),3)
            else:
                self.status_message = "Смещение пока поддерживает отрезки, прямоугольники, окружности и эллипсы"
                return
            raw["id"] = str(uuid.uuid4())[:8]
            self._create_shape_from_dict(raw)
            self.scene_modified.emit()
            return
        if op == "array":
            dx=target.x()-base.x(); dy=-(target.y()-base.y())
            count=getattr(self,"_array_count",3)
            self.push_undo_state()
            for index in range(1,count+1):
                clone=copy.deepcopy(raw)
                self._translate_raw(clone,dx*index,dy*index)
                clone["id"] = str(uuid.uuid4())[:8]
                self._create_shape_from_dict(clone)
            self.scene_modified.emit()
            return
        if op == "copy":
            self.push_undo_state()
            self._translate_raw(raw, target.x()-base.x(), -(target.y()-base.y()))
            raw["id"] = str(uuid.uuid4())[:8]
            self._create_shape_from_dict(raw)
            self.scene_modified.emit()
            return

        self.push_undo_state()
        if op == "rotate":
            angle = math.atan2(-(target.y()-base.y()), target.x()-base.x())
            def transform(pt):
                point=self._from_data_point(pt); x,y=point.x(),point.y()
                dx,dy=x-base.x(),y-base.y()
                return self._to_data_point(QPointF(base.x()+dx*math.cos(angle)-dy*math.sin(angle),
                                                   base.y()+dx*math.sin(angle)+dy*math.cos(angle)))
            self._transform_raw_geometry(raw, transform, 1.0)
            if raw.get("type") == "text":
                raw["rotation"] = float(raw.get("rotation", 0.0)) + math.degrees(angle)
        elif op == "mirror":
            ax, ay = target.x()-base.x(), target.y()-base.y()
            den = ax*ax+ay*ay
            if den < 1e-9:
                return
            def transform(pt):
                point=self._from_data_point(pt); x,y=point.x(),point.y()
                vx,vy=x-base.x(),y-base.y(); t=(vx*ax+vy*ay)/den
                return self._to_data_point(QPointF(2*(base.x()+t*ax)-x, 2*(base.y()+t*ay)-y))
            self._transform_raw_geometry(raw, transform, 1.0)
        elif op == "scale":
            old = max(1e-6, self._scale_reference_distance(source, base))
            ref = math.hypot(target.x()-base.x(), target.y()-base.y())
            if ref < 1e-9:
                return
            factor = max(0.001, ref/old)
            def transform(pt):
                point=self._from_data_point(pt); x,y=point.x(),point.y()
                return self._to_data_point(QPointF(base.x()+(x-base.x())*factor,
                                                   base.y()+(y-base.y())*factor))
            self._transform_raw_geometry(raw, transform, factor)
        else:
            return

        self.scene.removeItem(source.get("item"))
        self.shapes_data.remove(source)
        raw["id"] = str(uuid.uuid4())[:8]
        self._create_shape_from_dict(raw)
        self.selected_shape = None
        self.refresh_theme()
        self.shape_selected.emit(None)
        self.scene_modified.emit()

    def _scale_reference_distance(self, shape, base):
        """Return the original size radius measured from the chosen base point."""
        typ = shape.get("type")
        if typ == "circle":
            center = self._from_data_point(shape["center"])
            return math.hypot(center.x()-base.x(), center.y()-base.y()) + float(shape["radius"])
        if typ == "ellipse":
            center = self._from_data_point(shape["center"])
            return math.hypot(center.x()-base.x(), center.y()-base.y()) + max(float(shape["rx"]), float(shape["ry"]))
        points = []
        if typ == "rect":
            center = self._from_data_point(shape["center"])
            w, h = float(shape["width"]), float(shape["height"])
            points = [QPointF(center.x()+sx*w/2, center.y()+sy*h/2)
                      for sx in (-1, 1) for sy in (-1, 1)]
        elif typ in ("line", "ray", "xline", "centerline"):
            points = [self._from_data_point(shape["p1"]), self._from_data_point(shape["p2"])]
        elif typ in ("polyline", "polygon", "arc"):
            points = [self._from_data_point(pt) for pt in shape.get("points", [])]
        elif typ == "text":
            point = self._from_data_point(shape["position"])
            return max(1.0, float(shape.get("height", 10.0)))
        if not points:
            return 1.0
        return max(math.hypot(pt.x()-base.x(), pt.y()-base.y()) for pt in points)

    def _transform_raw_geometry(self, raw, transform, scale_factor=1.0):
        """Transform geometry without silently losing rectangle/ellipse shape."""
        typ = raw.get("type")
        if typ in ("line", "ray", "xline", "centerline"):
            raw["p1"], raw["p2"] = transform(raw["p1"]), transform(raw["p2"])
        elif typ in ("polyline", "polygon", "arc"):
            raw["points"] = [transform(pt) for pt in raw.get("points", [])]
        elif typ == "text":
            raw["position"] = transform(raw["position"])
            raw["height"] = round(max(1.0, float(raw.get("height", 10.0))*scale_factor), 3)
        elif typ == "rect":
            c = self._from_data_point(raw["center"])
            w, h = float(raw["width"]), float(raw["height"])
            corners = [QPointF(c.x()-w/2,c.y()-h/2), QPointF(c.x()+w/2,c.y()-h/2),
                       QPointF(c.x()+w/2,c.y()+h/2), QPointF(c.x()-w/2,c.y()+h/2)]
            raw["type"] = "polygon"
            raw["points"] = [transform(self._to_data_point(pt)) for pt in corners]
            raw.pop("center", None); raw.pop("width", None); raw.pop("height", None)
        elif typ == "circle":
            raw["center"] = transform(raw["center"])
            raw["radius"] = round(max(0.001, float(raw["radius"])*scale_factor), 3)
        elif typ == "ellipse":
            c = self._from_data_point(raw["center"])
            rx, ry = float(raw["rx"]), float(raw["ry"])
            pts = [QPointF(c.x()+rx*math.cos(2*math.pi*i/64),
                           c.y()+ry*math.sin(2*math.pi*i/64)) for i in range(64)]
            raw["type"] = "polygon"
            raw["points"] = [transform(self._to_data_point(pt)) for pt in pts]
            raw.pop("center", None); raw.pop("rx", None); raw.pop("ry", None)

    def _translate_raw(self, raw, dx, dy):
        """Translate data coordinates without changing the entity's type."""
        typ = raw.get("type")
        if typ in ("rect", "circle", "ellipse"):
            x, y = raw["center"]
            raw["center"] = (round(x + dx, 3), round(y + dy, 3))
        elif typ in ("line", "ray", "xline", "centerline"):
            for key in ("p1", "p2"):
                x, y = raw[key]
                raw[key] = (round(x + dx, 3), round(y + dy, 3))
        elif typ in ("polyline", "polygon", "arc"):
            raw["points"] = [(round(x + dx, 3), round(y + dy, 3)) for x, y in raw["points"]]
        elif typ == "text":
            x, y = raw["position"]
            raw["position"] = (round(x + dx, 3), round(y + dy, 3))

    def _map_raw_points(self, raw, fn):
        # Compatibility wrapper for older internal callers.
        self._transform_raw_geometry(raw, fn, 1.0)

    def _update_dimension_preview(self, offset_point):
        if self.start_point is None or not hasattr(self,"dimension_p2"): return
        p1=self.start_point; p2=self.dimension_p2
        dx=p2.x()-p1.x(); dy=p2.y()-p1.y(); length=math.hypot(dx,dy)
        if length < 1e-9: return
        nx=-dy/length; ny=dx/length
        offset=(offset_point.x()-(p1.x()+p2.x())/2)*nx+(offset_point.y()-(p1.y()+p2.y())/2)*ny
        q1=QPointF(p1.x()+nx*offset,p1.y()+ny*offset); q2=QPointF(p2.x()+nx*offset,p2.y()+ny*offset)
        self.temp_item.setLine(q1.x(),q1.y(),q2.x(),q2.y())
        self.temp_label.setText(f"{length:.2f} мм")
        self.temp_label.setPos((q1.x()+q2.x())/2-8,(q1.y()+q2.y())/2-16)
        # Temporary extension lines indicate the measured source geometry.
        while len(self._dimension_preview_items)<2:
            item=QGraphicsLineItem(); item.setPen(self._get_stroke_pen(is_dimension=True)); self.scene.addItem(item); self._dimension_preview_items.append(item)
        self._dimension_preview_items[0].setLine(p1.x(),p1.y(),q1.x(),q1.y())
        self._dimension_preview_items[1].setLine(p2.x(),p2.y(),q2.x(),q2.y())

    def _finish_dimension_offset(self, offset_point):
        if self.start_point is None or not hasattr(self,"dimension_p2"): return
        p1=self.start_point; p2=self.dimension_p2
        dx=p2.x()-p1.x(); dy=p2.y()-p1.y(); length=math.hypot(dx,dy)
        if length < 1e-9: self._cancel_drawing(); return
        nx=-dy/length; ny=dx/length
        offset=(offset_point.x()-(p1.x()+p2.x())/2)*nx+(offset_point.y()-(p1.y()+p2.y())/2)*ny
        self.push_undo_state()
        for item in [self.temp_item,self.temp_label,*self._dimension_preview_items]:
            if item and item.scene() is self.scene: self.scene.removeItem(item)
        self.temp_item=self.temp_label=None; self._dimension_preview_items=[]
        self._place_dimension_graphics(p1,p2,False,offset)
        self.start_point=None; self.dimension_stage=0; del self.dimension_p2
        self.typed_buffer=""; self._input_values=[]; self._input_fields=[]; self._hide_input_popup()

    # ---------- dimensions ----------
    def _add_annotation_item(self, item, items):
        item.setZValue(20)
        self.scene.addItem(item)
        items.append(item)

    def _annotation_label(self, text, pos, items):
        label = QGraphicsSimpleTextItem(text)
        label.setBrush(QColor(self.theme.colors["accent"]))
        label.setFont(QFont(self.theme.config["font_family"], 9, QFont.Weight.Bold))
        label.setFlag(QGraphicsSimpleTextItem.GraphicsItemFlag.ItemIgnoresTransformations)
        label.setPos(pos)
        self._add_annotation_item(label, items)

    def _restore_annotation(self, data):
        kind = data.get("kind", "linear")
        items = []
        pen = self._get_stroke_pen(is_dimension=True)
        accent = QColor(self.theme.colors["accent"])
        if kind == "linear":
            p1=self._from_data_point(data["p1"]); p2=self._from_data_point(data["p2"])
            dx=p2.x()-p1.x(); dy=p2.y()-p1.y(); length=math.hypot(dx,dy)
            if length < 1e-9: return
            nx=-dy/length; ny=dx/length; off=float(data.get("offset",18.0))
            q1=QPointF(p1.x()+nx*off,p1.y()+ny*off); q2=QPointF(p2.x()+nx*off,p2.y()+ny*off)
            for a,b in ((p1,q1),(p2,q2),(q1,q2)):
                it=QGraphicsLineItem(a.x(),a.y(),b.x(),b.y()); it.setPen(pen); self._add_annotation_item(it,items)
            self._annotation_label(f"{length:.2f} мм", QPointF((q1.x()+q2.x())/2-8,(q1.y()+q2.y())/2-16),items)
            self._add_dimension_arrows(q1,q2,items,pen)
        elif kind in ("radius", "diameter"):
            c=self._from_data_point(data["center"]); e=self._from_data_point(data["edge"])
            dx=e.x()-c.x(); dy=e.y()-c.y(); r=math.hypot(dx,dy)
            if r < 1e-9: return
            if kind == "diameter":
                ux,uy=dx/r,dy/r; a=QPointF(c.x()-ux*r,c.y()-uy*r); b=QPointF(c.x()+ux*r,c.y()+uy*r)
                it=QGraphicsLineItem(a.x(),a.y(),b.x(),b.y()); it.setPen(pen); self._add_annotation_item(it,items)
                label=f"Ø {2*r:.2f} мм"; lp=QPointF((a.x()+b.x())/2+6,(a.y()+b.y())/2-16)
            else:
                it=QGraphicsLineItem(c.x(),c.y(),e.x(),e.y()); it.setPen(pen); self._add_annotation_item(it,items)
                label=f"R {r:.2f} мм"; lp=QPointF((c.x()+e.x())/2+5,(c.y()+e.y())/2-16)
            self._annotation_label(label,lp,items)
            if kind == "diameter":
                self._add_dimension_arrows(a,b,items,pen)
            else:
                self._add_dimension_arrows(c,e,items,pen,at_end=True)
        elif kind == "angle":
            v=self._from_data_point(data["vertex"]); a=self._from_data_point(data["p1"]); b=self._from_data_point(data["p2"])
            va=math.atan2(a.y()-v.y(),a.x()-v.x()); vb=math.atan2(b.y()-v.y(),b.x()-v.x())
            ra=math.hypot(a.x()-v.x(),a.y()-v.y()); rb=math.hypot(b.x()-v.x(),b.y()-v.y()); radius=max(8.0,min(ra,rb)*0.45)
            for q in (a,b):
                it=QGraphicsLineItem(v.x(),v.y(),q.x(),q.y()); it.setPen(pen); self._add_annotation_item(it,items)
            delta=(vb-va+math.pi*3)%(math.pi*2)-math.pi
            pts=[QPointF(v.x()+radius*math.cos(va+delta*i/32),v.y()+radius*math.sin(va+delta*i/32)) for i in range(33)]
            path=QPainterPath(pts[0])
            for pt in pts[1:]: path.lineTo(pt)
            arc=QGraphicsPathItem(path); arc.setPen(pen); self._add_annotation_item(arc,items)
            deg=abs(math.degrees(delta)); mid=va+delta/2
            self._annotation_label(f"{deg:.2f}°",QPointF(v.x()+(radius+7)*math.cos(mid),v.y()+(radius+7)*math.sin(mid)),items)
        elif kind == "leader":
            a=self._from_data_point(data["p1"]); b=self._from_data_point(data["p2"])
            line=QGraphicsLineItem(a.x(),a.y(),b.x(),b.y()); line.setPen(pen); self._add_annotation_item(line,items)
            self._annotation_label(str(data.get("text","Примечание")),QPointF(b.x()+5,b.y()-15),items)
            self._add_dimension_arrows(a,b,items,pen,at_start=True)
        self.dimension_items.append({"data":copy.deepcopy(data),"items":items})

    def _add_dimension_arrows(self, a, b, items, pen, at_start=False, at_end=False):
        dx=b.x()-a.x(); dy=b.y()-a.y(); angle=math.atan2(dy,dx); size=3.5; spread=math.radians(24)
        points=[(a,1)] if at_start else ([(b,-1)] if at_end else [(a,1),(b,-1)])
        for p,sign in points:
            p1=QPointF(p.x()+size*math.cos(angle+sign*spread),p.y()+size*math.sin(angle+sign*spread))
            p2=QPointF(p.x()+size*math.cos(angle-sign*spread),p.y()+size*math.sin(angle-sign*spread))
            poly=QGraphicsPolygonItem(QPolygonF([p,p1,p2])); poly.setPen(pen); poly.setBrush(QBrush(QColor(self.theme.colors["accent"])))
            self._add_annotation_item(poly,items)

    def _place_radial_dimension(self, center, edge, diameter=False):
        if math.hypot(edge.x()-center.x(),edge.y()-center.y()) < 1e-8: return
        self.push_undo_state()
        data={"kind":"diameter" if diameter else "radius","center":self._to_data_point(center),"edge":self._to_data_point(edge)}
        self._restore_annotation(data); self.scene_modified.emit()

    def _place_angular_dimension(self, vertex, p1, p2):
        va=math.atan2(p1.y()-vertex.y(),p1.x()-vertex.x()); vb=math.atan2(p2.y()-vertex.y(),p2.x()-vertex.x())
        if abs((vb-va+math.pi*3)%(math.pi*2)-math.pi) < 1e-5: return
        self.push_undo_state()
        data={"kind":"angle","vertex":self._to_data_point(vertex),"p1":self._to_data_point(p1),"p2":self._to_data_point(p2)}
        self._restore_annotation(data); self.scene_modified.emit()

    def _place_leader(self, p1, p2, text):
        self.push_undo_state()
        data={"kind":"leader","p1":self._to_data_point(p1),"p2":self._to_data_point(p2),"text":text}
        self._restore_annotation(data); self.scene_modified.emit()

    def _shape_area_perimeter(self, shape):
        typ=shape.get("type")
        if typ == "circle":
            r=float(shape["radius"]); return math.pi*r*r,2*math.pi*r
        if typ == "ellipse":
            a=float(shape["rx"]); b=float(shape["ry"])
            area=math.pi*a*b; perimeter=math.pi*(3*(a+b)-math.sqrt(max(0,(3*a+b)*(a+3*b))))
            return area,perimeter
        pts=[]
        if typ == "rect":
            c=self._from_data_point(shape["center"]); w=float(shape["width"]); h=float(shape["height"])
            pts=[QPointF(c.x()-w/2,c.y()-h/2),QPointF(c.x()+w/2,c.y()-h/2),QPointF(c.x()+w/2,c.y()+h/2),QPointF(c.x()-w/2,c.y()+h/2)]
        elif typ == "polygon": pts=[self._from_data_point(p) for p in shape.get("points",[])]
        else: return None,None
        if len(pts)<3: return None,None
        twice=sum(pts[i].x()*pts[(i+1)%len(pts)].y()-pts[(i+1)%len(pts)].x()*pts[i].y() for i in range(len(pts)))
        perimeter=sum(math.hypot(pts[(i+1)%len(pts)].x()-pts[i].x(),pts[(i+1)%len(pts)].y()-pts[i].y()) for i in range(len(pts)))
        return abs(twice)/2,perimeter

    def _place_dimension_graphics(self,p1,p2,record_undo=True,offset=18.0):
        if record_undo: self.push_undo_state()
        dx=p2.x()-p1.x(); dy=p2.y()-p1.y(); length=math.hypot(dx,dy)
        if length < 1e-9: return
        nx=-dy/length; ny=dx/length
        q1=QPointF(p1.x()+nx*offset,p1.y()+ny*offset); q2=QPointF(p2.x()+nx*offset,p2.y()+ny*offset)
        pen=self._get_stroke_pen(is_dimension=True); items=[]
        # Extension lines connect the measured geometry to its dimension line.
        for a,b in ((p1,q1),(p2,q2)):
            it=QGraphicsLineItem(a.x(),a.y(),b.x(),b.y()); it.setPen(pen); self.scene.addItem(it); items.append(it)
        line=QGraphicsLineItem(q1.x(),q1.y(),q2.x(),q2.y()); line.setPen(pen); self.scene.addItem(line); items.append(line)
        label=QGraphicsSimpleTextItem(f"{length:.2f} мм"); label.setBrush(QColor(self.theme.colors["accent"]))
        label.setFont(QFont(self.theme.config["font_family"],9,QFont.Weight.Bold)); label.setFlag(QGraphicsSimpleTextItem.GraphicsItemFlag.ItemIgnoresTransformations)
        label.setPos((q1.x()+q2.x())/2-8,(q1.y()+q2.y())/2-16); self.scene.addItem(label); items.append(label)
        angle=math.atan2(q2.y()-q1.y(),q2.x()-q1.x()); arrow_len=3.5; arrow_ang=math.radians(25)
        for point,sign in ((q1,1),(q2,-1)):
            a1=angle+sign*arrow_ang; a2=angle-sign*arrow_ang
            poly=QPolygonF([point,QPointF(point.x()+sign*arrow_len*math.cos(a1),point.y()+sign*arrow_len*math.sin(a1)),QPointF(point.x()+sign*arrow_len*math.cos(a2),point.y()+sign*arrow_len*math.sin(a2))])
            item=QGraphicsPolygonItem(poly); item.setPen(pen); item.setBrush(QBrush(QColor(self.theme.colors["accent"]))); self.scene.addItem(item); items.append(item)
        self.dimension_items.append({"data":{"kind":"linear","p1":self._to_data_point(p1),"p2":self._to_data_point(p2),"offset":round(float(offset),3)},"items":items})
        self.scene_modified.emit()

    # ---------- utility / persistence ----------
    def _cancel_drawing(self):
        self._hide_input_popup()
        self.dimension_stage=0
        for item in (self.temp_item,self.temp_label,*self._dimension_preview_items):
            if item and item.scene() is self.scene: self.scene.removeItem(item)
        self._dimension_preview_items=[]
        if hasattr(self,"dimension_p2"): del self.dimension_p2
        self.start_point=None; self.polyline_origin=None; self.temp_item=None; self.temp_label=None
        self._active_polyline=None
        self.typed_buffer=""; self._input_values=[]; self._input_fields=[]

    def clear_all(self):
        if not self.shapes_data and not self.dimension_items: return
        self.push_undo_state(); self._cancel_drawing(); self.scene.clear(); self.shapes_data.clear(); self.dimension_items.clear()
        self.selected_shape=None; self.shape_selected.emit(None); self.scene_modified.emit()

    def _create_shape_from_dict(self,raw):
        shape=copy.deepcopy(raw); shape.setdefault("id",str(uuid.uuid4())[:8]); shape.setdefault("layer", self.active_layer); shape.setdefault("op_3d","auto"); shape.setdefault("depth_3d",5.0); shape.setdefault("op_mode","auto"); shape.setdefault("op_depth",10.0); shape.setdefault("z_offset",0.0)
        typ=shape["type"]
        item=self._make_graphic_item(shape)
        if item is None: return
        item.setPen(self._get_stroke_pen(is_construction=typ in ("ray", "xline", "centerline"), is_dimension=typ == "centerline"))
        self.scene.addItem(item); shape["item"]=item; self.shapes_data.append(shape); self._apply_layer_visibility(shape)

    def load_shapes(self,shapes_list,dimensions_list=None,layers=None,active_layer="0",blocks=None):
        self.push_undo_state(); self._cancel_drawing(); self.scene.clear(); self.shapes_data.clear(); self.dimension_items.clear(); self.selected_shape=None
        self.layers=copy.deepcopy(layers or {"0": True}); self.active_layer=active_layer if active_layer in self.layers else "0"; self.block_library=copy.deepcopy(blocks or {})
        for raw in shapes_list: self._create_shape_from_dict(raw)
        for dim in dimensions_list or []: self._restore_annotation(dim)
        self.refresh_theme(); self.shape_selected.emit(None); self.scene_modified.emit()

    def refresh_theme(self):
        cfg = self.theme.config.setdefault("canvas", {})
        self.grid_step = float(cfg.get("grid_step", self.grid_step))
        self.snap_step = float(cfg.get("snap_step", self.snap_step))
        self.show_grid = bool(cfg.get("show_grid", self.show_grid))
        for shape in self.shapes_data:
            item=shape.get("item")
            if item:
                typ = shape.get("type")
                item.setPen(self._get_stroke_pen(
                    is_selected=(shape is self.selected_shape or shape.get("id") in self.similar_selected_ids),
                    is_construction=shape.get("op_mode") == "construction" or typ in ("ray", "xline"),
                    is_dimension=typ == "centerline"
                ))
                if typ == "text":
                    item.setBrush(QColor(self.theme.colors["text"]))
        for annotation in self.dimension_items:
            for item in annotation.get("items", []):
                if isinstance(item, QGraphicsSimpleTextItem):
                    item.setBrush(QColor(self.theme.colors["accent"]))
                elif isinstance(item, QGraphicsPolygonItem):
                    item.setPen(self._get_stroke_pen(is_dimension=True))
                    item.setBrush(QBrush(QColor(self.theme.colors["accent"])))
                elif hasattr(item, "setPen"):
                    item.setPen(self._get_stroke_pen(is_dimension=True))
        self.scene.update(); self.viewport().update()

    def _get_stroke_pen(self,is_dimension=False,is_selected=False,is_construction=False):
        colors=self.theme.colors
        if is_selected: color=QColor("#f97316"); width=2.4
        elif is_dimension: color=QColor(colors["accent"]); width=1.1
        elif is_construction: color=QColor(colors["text_muted"]); width=1.0
        else: color=QColor(colors["text"]); width=1.5
        pen=QPen(color,width); pen.setCosmetic(True)
        if is_dimension or is_construction: pen.setStyle(Qt.PenStyle.DashLine)
        return pen

    def _show_context_menu(self,view_pos):
        hit=self._hit_test(self.mapToScene(view_pos))
        if hit: self.selected_shape=hit; self.refresh_theme(); self.shape_selected.emit(hit)
        menu=QMenu(self)
        delete_action=menu.addAction("Удалить")
        duplicate_action=menu.addAction("Дублировать")
        menu.addSeparator()
        clear_action=menu.addAction("Снять выделение")
        chosen=menu.exec(self.viewport().mapToGlobal(view_pos))
        if chosen==delete_action: self.delete_selected()
        elif chosen==duplicate_action and self.selected_shape:
            self.push_undo_state(); raw={k:copy.deepcopy(v) for k,v in self.selected_shape.items() if k!="item"}
            if raw["type"] in ("rect","circle"):
                x,y=raw["center"]; raw["center"]=(x+10,y-10)
            elif raw["type"]=="line":
                for key in ("p1","p2"):
                    x,y=raw[key]; raw[key]=(x+10,y-10)
            self._create_shape_from_dict(raw); self.scene_modified.emit()
        elif chosen==clear_action: self.clear_selection()
