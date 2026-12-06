import math
import tempfile
from pathlib import Path
import numpy as np
import build123d as bd
import pyvista as pv
from pyvistaqt import QtInteractor
from PySide6.QtCore import Signal


class CADView3D(QtInteractor):
    # Сигнал для передачи информации о выделенной грани/ребре в интерфейс
    selection_changed = Signal(str)

    def __init__(self, theme_manager, parent=None):
        super().__init__(parent)
        self.app_theme = theme_manager
        self.current_solid = None
        self.current_mesh = None
        self.base_height = 10.0

        # Параметры 3D-обработки
        self.edge_mod_type = "none"      # "none", "fillet", "chamfer"
        self.edge_mod_radius = 1.0
        self.shell_thickness = 0.0       # Если > 0, делает деталь полой (коробка/корпус)
        self.view_mode = "shaded_edges"  # "shaded_edges", "shaded", "wireframe", "xray"
        self.material_preset = "accent"  # "accent", "steel", "aluminum", "brass", "plastic"

        # Настройка сцены и освещения (PBR / студийный свет)
        self._setup_lighting_and_camera()
        self.refresh_theme()

    def _setup_lighting_and_camera(self):
        # Включаем сглаживание (Anti-Aliasing)
        try:
            self.enable_anti_aliasing("ssaa")
        except Exception:
            pass

        # Студийное трехточечное освещение вместо плоского дефолтного
        self.remove_all_lights()
        key_light = pv.Light(position=(200, -200, 300), focal_point=(0, 0, 0), intensity=0.85)
        fill_light = pv.Light(position=(-250, 150, 150), focal_point=(0, 0, 0), intensity=0.45)
        back_light = pv.Light(position=(0, 250, -150), focal_point=(0, 0, 0), intensity=0.35)
        self.add_light(key_light)
        self.add_light(fill_light)
        self.add_light(back_light)

        # Интерактивный гизмо осей (как в Blender / Fusion 360)
        self.add_camera_orientation_widget()

        # Включаем клик по поверхности модели для измерения координат и размеров
        self.enable_surface_point_picking(
            callback=self._on_surface_picked,
            show_message=False,
            color="#ff3b30",
            point_size=10,
            use_picker=True
        )

    def _on_surface_picked(self, point):
        if point is not None:
            x, y, z = point
            self.selection_changed.emit(f"Точка на 3D-модели: X={x:.2f} мм, Y={y:.2f} мм, Z={z:.2f} мм")

    def refresh_theme(self):
        c = self.app_theme.colors
        # Градиентный фон как в профессиональных CAD (Fusion 360 / SolidWorks)
        if self.app_theme.config["mode"] == "dark":
            self.set_background("#16181f", top="#252836")
        else:
            self.set_background("#e5e7eb", top="#ffffff")
        self._redraw_grid()
        self.render()

    def _redraw_grid(self):
        # Удаляем старую сетку и строим аккуратную напольную сетку в плоскости Z=0
        try:
            self.remove_actor("floor_grid")
        except Exception:
            pass

        grid_color = "#3b4054" if self.app_theme.config["mode"] == "dark" else "#cbd5e1"
        plane = pv.Plane(center=(0, 0, -0.05), direction=(0, 0, 1), i_size=300, j_size=300, i_resolution=30, j_resolution=30)
        self.add_mesh(
            plane,
            name="floor_grid",
            style="wireframe",
            color=grid_color,
            line_width=1.0,
            opacity=0.45,
            pickable=False
        )

    # --- Стандартные CAD-виды (с плавным сохранением масштаба) ---
    def set_standard_view(self, view_name: str):
        if view_name == "iso":
            self.view_isometric()
        elif view_name == "top":
            self.view_xy()
        elif view_name == "front":
            self.view_xz()
        elif view_name == "right":
            self.view_yz()
        self.reset_camera()
        self.render()

    # --- Главная функция генерации 3D из 2D-чертежа ---
    def build_from_2d(self, shapes_data: list, default_height: float, preserve_camera: bool = True) -> tuple[bool, str]:
        # Сохраняем текущее положение камеры, чтобы экран не прыгал при правках!
        saved_cam = self.camera_position if preserve_camera else None
        self.base_height = default_height

        if not shapes_data:
            self.clear_model_only()
            return False, "На 2D-холсте нет фигур."

        try:
            # Разделяем фигуры по ролям:
            # - "solid" (обычные контуры -> основа или отверстия)
            # - "boss" (выступы вверх от основания)
            # - "pocket" (глухие карманы/вырезы сверху вниз)
            base_shapes = []
            extra_ops = []

            for s in shapes_data:
                op = s.get("op_3d", "auto")  # "auto", "boss", "cut"
                if op == "auto":
                    base_shapes.append(s)
                else:
                    extra_ops.append(s)

            if not base_shapes:
                return False, "Нужен хотя бы один базовый контур (режим 'Авто / Основа')."

            # 1. Строим базовый 2D-эскиз и определяем внешний контур и сквозные отверстия
            base_faces = self._shapes_to_faces(base_shapes)
            if not base_faces:
                return False, "Не найдено замкнутых контуров (проверьте, замкнуты ли линии)."

            # Сортируем по площади: большие контуры — основа, маленькие внутри них — отверстия
            faces_sorted = sorted(base_faces, key=lambda f: f.area, reverse=True)
            used = [False] * len(faces_sorted)
            solids = []

            for i, outer in enumerate(faces_sorted):
                if used[i]:
                    continue
                used[i] = True
                profile = outer

                # Ищем все контуры, лежащие строго внутри текущего внешнего контура
                for j in range(i + 1, len(faces_sorted)):
                    if not used[j]:
                        inner = faces_sorted[j]
                        if outer.is_inside(inner.center()):
                            profile = profile - inner
                            used[j] = True

                part_solid = bd.extrude(profile, amount=default_height)
                solids.append(part_solid)

            # Объединяем все базовые детали в единое твердое тело
            result_solid = solids[0]
            for s_item in solids[1:]:
                result_solid = result_solid + s_item

            # 2. Применяем индивидуальные операции (Бобышки / Выступы и Карманы / Вырезы)
            for op_shape in extra_ops:
                op_faces = self._shapes_to_faces([op_shape])
                if not op_faces:
                    continue
                op_face = op_faces[0]
                op_type = op_shape.get("op_3d")
                op_depth = float(op_shape.get("depth_3d", default_height / 2.0))

                if op_type == "boss":
                    # Выступ вверх от верхней крышки детали
                    boss_solid = bd.extrude(op_face, amount=default_height + op_depth)
                    result_solid = result_solid + boss_solid

                elif op_type == "cut":
                    # Вырез сверху вниз на заданную глубину (карман или сквозной)
                    cut_h = min(op_depth, default_height + 0.1)
                    cut_solid = bd.extrude(op_face, amount=cut_h)
                    # Сдвигаем вырез к верхней грани детали
                    cut_solid = cut_solid.moved(bd.Location((0, 0, default_height - cut_h)))
                    result_solid = result_solid - cut_solid

            # 3. Если включена оболочка (Shell / Полый корпус) — вынимаем внутренность
            if self.shell_thickness > 0.05:
                try:
                    top_faces = result_solid.faces().sort_by(bd.Axis.Z)[-1:]
                    result_solid = bd.offset(result_solid, amount=-self.shell_thickness, openings=top_faces)
                except Exception:
                    pass

            # 4. Если включено скругление (Fillet) или фаска (Chamfer) — обрабатываем ребра
            if self.edge_mod_type != "none" and self.edge_mod_radius > 0.05:
                try:
                    edges = result_solid.edges()
                    if self.edge_mod_type == "fillet":
                        result_solid = bd.fillet(edges, radius=self.edge_mod_radius)
                    elif self.edge_mod_type == "chamfer":
                        result_solid = bd.chamfer(edges, length=self.edge_mod_radius)
                except Exception:
                    # Если радиус слишком большой для мелких деталей — пробуем безопасный малый радиус
                    try:
                        safe_r = min(self.edge_mod_radius, 0.4)
                        if self.edge_mod_type == "fillet":
                            result_solid = bd.fillet(result_solid.edges(), radius=safe_r)
                        else:
                            result_solid = bd.chamfer(result_solid.edges(), length=safe_r)
                    except Exception:
                        pass

            self.current_solid = result_solid
            self._render_solid(result_solid, saved_cam)

            # Вычисляем реальные габариты и объем детали
            bbox = result_solid.bounding_box()
            vol_cm3 = result_solid.volume / 1000.0
            info = (
                f"3D готово: {bbox.size.X:.1f} × {bbox.size.Y:.1f} × {bbox.size.Z:.1f} мм "
                f"| Объём: {vol_cm3:.2f} см³"
            )
            return True, info

        except Exception as e:
            return False, f"Ошибка 3D-генерации: {e}"

    def _shapes_to_faces(self, shapes: list) -> list:
        faces = []
        line_edges = []

        for s in shapes:
            stype = s["type"]
            if stype == "rect":
                cx, cy = s["center"]
                w, h = s["width"], s["height"]
                if w > 0.01 and h > 0.01:
                    face = bd.Pos(cx, cy) * bd.Rectangle(w, h)
                    faces.append(face.face())

            elif stype == "circle":
                cx, cy = s["center"]
                r = s["radius"]
                if r > 0.01:
                    face = bd.Pos(cx, cy) * bd.Circle(r)
                    faces.append(face.face())

            elif stype == "line":
                p1, p2 = s["p1"], s["p2"]
                if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) > 0.01:
                    line_edges.append(bd.Edge.make_line(p1, p2))

        if line_edges:
            wires = bd.Wire.combine(line_edges)
            for w in wires:
                if w.is_closed:
                    faces.append(bd.make_face(w))

        return faces

    def _get_material_props(self) -> dict:
        c = self.app_theme.colors
        presets = {
            "accent":   {"color": c["accent"], "metallic": 0.15, "roughness": 0.45},
            "steel":    {"color": "#94a3b8",   "metallic": 0.85, "roughness": 0.25},
            "aluminum": {"color": "#cbd5e1",   "metallic": 0.75, "roughness": 0.35},
            "brass":    {"color": "#eab308",   "metallic": 0.85, "roughness": 0.25},
            "plastic":  {"color": "#f97316",   "metallic": 0.05, "roughness": 0.55},
        }
        return presets.get(self.material_preset, presets["accent"])

    def _render_solid(self, solid, saved_cam=None):
        with tempfile.NamedTemporaryFile(suffix=".stl", delete=False) as tmp:
            tmp_path = tmp.name

        # Высокая точность триангуляции для гладких кругов и фасок
        bd.export_stl(solid, tmp_path, tolerance=0.05, angular_tolerance=0.1)
        mesh = pv.read(tmp_path)
        Path(tmp_path).unlink(missing_ok=True)
        self.current_mesh = mesh

        self.clear_model_only()
        mat = self._get_material_props()

        # Режимы отображения (как в Fusion 360 / SolidWorks)
        style = "surface"
        show_edges = True
        opacity = 1.0
        edge_color = "#0f172a" if self.app_theme.config["mode"] == "light" else "#090a0f"

        if self.view_mode == "shaded":
            show_edges = False
        elif self.view_mode == "wireframe":
            style = "wireframe"
            edge_color = mat["color"]
        elif self.view_mode == "xray":
            opacity = 0.45

        self.add_mesh(
            mesh,
            name="cad_part",
            color=mat["color"],
            style=style,
            opacity=opacity,
            smooth_shading=True,
            split_sharp_edges=True,
            show_edges=show_edges,
            edge_color=edge_color,
            line_width=1.2,
            pbr=True,
            metallic=mat["metallic"],
            roughness=mat["roughness"]
        )

        # Добавляем габаритный контейнер (Bounding Box) с подписанными размерами в мм
        self.add_mesh(
            mesh.outline(),
            name="cad_bbox",
            color="#64748b",
            line_width=1.0,
            opacity=0.5,
            pickable=False
        )

        if saved_cam is not None:
            self.camera_position = saved_cam
        else:
            self.set_standard_view("iso")
        self.render()

    def clear_model_only(self):
        for actor_name in ("cad_part", "cad_bbox"):
            try:
                self.remove_actor(actor_name)
            except Exception:
                pass
        self.render()

    def clear_view(self):
        self.current_solid = None
        self.current_mesh = None
        self.clear_model_only()

    def export_model(self, file_path: str) -> tuple[bool, str]:
        if self.current_solid is None:
            return False, "Нет 3D-модели для экспорта."
        try:
            low = file_path.lower()
            if low.endswith(".step") or low.endswith(".stp"):
                bd.export_step(self.current_solid, file_path)
            else:
                bd.export_stl(self.current_solid, file_path, tolerance=0.02, angular_tolerance=0.05)
            return True, f"Файл успешно сохранён: {file_path}"
        except Exception as e:
            return False, f"Ошибка экспорта: {e}"
