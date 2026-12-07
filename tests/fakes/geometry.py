"""Fake B-rep topology with real geometry: faces with normals, edges with ends.

Shapes match what pywin32 returns from SolidWorks: arrays come back as tuples,
zero-argument accessors are methods, ``IFace2.Normal`` is a property.
"""

from __future__ import annotations

import math
from itertools import count

_ids = count(1)


def _sub(a, b):
    return [a[i] - b[i] for i in range(3)]


def _length(v):
    return math.sqrt(sum(c * c for c in v))


class _Selectable:
    """``IEntity.Select4`` plus a stable identity for ``index_of_entity``."""

    def __init__(self):
        self._id = next(_ids)
        self.selected = False
        self.selectable = True
        self.owner = None  # set by FakeDoc so selection lands in its manager

    def Select4(self, append, data):
        if not self.selectable:
            return False
        self.selected = True
        if self.owner is not None:
            self.owner._select(self, append, getattr(data, "Mark", 0) if data is not None else 0)
        return True

    def __int__(self):
        return self._id


class FakeSurface:
    def __init__(self, kind: str, *, normal=None, point=None, axis=None, axis_point=None, radius=None):
        self.kind = kind
        self._normal = normal
        self._point = point
        self._axis = axis
        self._axis_point = axis_point
        self._radius = radius

    def IsPlane(self):
        return self.kind == "plane"

    def IsCylinder(self):
        return self.kind == "cylinder"

    @property
    def PlaneParams(self):
        if self.kind != "plane":
            return None
        return tuple(self._normal) + tuple(self._point)

    @property
    def CylinderParams(self):
        if self.kind != "cylinder":
            return None
        return tuple(self._axis_point) + tuple(self._axis) + (self._radius,)


class FakeFace(_Selectable):
    """A face: planar (``normal`` + ``point``) or cylindrical (``axis`` + ``radius``)."""

    def __init__(
        self,
        *,
        normal=None,
        point=(0.0, 0.0, 0.0),
        area=1.0,
        box=None,
        kind="plane",
        axis=None,
        radius=None,
    ):
        super().__init__()
        self.point = tuple(point)
        self.area = area
        self.kind = kind
        self.Normal = tuple(normal) if (normal is not None and kind == "plane") else (0.0, 0.0, 0.0)
        half = math.sqrt(area) / 2.0
        self.box = box or tuple(c - half for c in point) + tuple(c + half for c in point)
        self.surface = FakeSurface(
            kind, normal=normal, point=point, axis=axis, axis_point=point, radius=radius
        )
        self.edges: list = []
        self.feature = None
        self.render_material = None
        self.MaterialPropertyValues = None

    def GetArea(self):
        return self.area

    def GetBox(self):
        return self.box

    def GetClosestPointOn(self, x, y, z):
        return self.point + (0.0, 0.0)

    def GetSurface(self):
        return self.surface

    def GetEdges(self):
        return tuple(self.edges)

    def GetFeature(self):
        return self.feature


class FakeCurve:
    def __init__(self, start, end, circle=None):
        self.start = start
        self.end = end
        self.circle = circle  # (center, axis, radius)

    def IsLine(self):
        return self.circle is None

    def IsCircle(self):
        return self.circle is not None

    @property
    def CircleParams(self):
        if self.circle is None:
            return None
        center, axis, radius = self.circle
        return tuple(center) + tuple(axis) + (radius,)

    def _at(self, t):
        if self.circle is not None:
            center, _axis, radius = self.circle
            return (center[0] + radius * math.cos(t), center[1] + radius * math.sin(t), center[2])
        return tuple(self.start[i] + (self.end[i] - self.start[i]) * t for i in range(3))

    def Evaluate(self, t):
        return self._at(t) + (0.0, 0.0, 0.0)

    def Evaluate2(self, t, derivatives):
        return self._at(t) + (0.0, 0.0, 0.0)

    def GetLength3(self, t0, t1):
        if self.circle is not None:
            return abs(t1 - t0) * self.circle[2]
        return _length(_sub(self.end, self.start)) * abs(t1 - t0)


class FakeEdge(_Selectable):
    """A straight edge between two points, or a closed circle."""

    def __init__(self, start=None, end=None, *, circle=None):
        super().__init__()
        self.start = tuple(start) if start is not None else None
        self.end = tuple(end) if end is not None else None
        self.circle = circle
        self.curve = FakeCurve(self.start, self.end, circle)
        self.feature = None

    @property
    def GetCurveParams2(self):
        if self.circle is not None:
            center = self.circle[0]
            # Closed curve: SolidWorks reports coincident start/end.
            return tuple(center) + tuple(center) + (0.0, 2 * math.pi, 0, 0, 0)
        return self.start + self.end + (0.0, 1.0, 0, 0, 0)

    def GetCurve(self):
        return self.curve

    def GetStartVertex(self):
        return FakeVertex(self.start) if self.start is not None else None

    def GetEndVertex(self):
        return FakeVertex(self.end) if self.end is not None else None


class FakeVertex:
    """``IVertex``: only ``GetPoint`` (there is no ``Point`` member)."""

    def __init__(self, point):
        self.point = tuple(point)

    def GetPoint(self):
        return self.point


class FakeBody:
    def __init__(self, faces, edges, *, volume=1.0, name="Body1"):
        self.faces = list(faces)
        self.edges = list(edges)
        self.volume = volume
        self.Name = name

    def GetFaces(self):
        return tuple(self.faces)

    def GetEdges(self):
        return tuple(self.edges)

    def GetFaceCount(self):
        return len(self.faces)

    def GetEdgeCount(self):
        return len(self.edges)

    def GetVertexCount(self):
        return 8 if len(self.faces) == 6 else 0

    def GetMassProperties(self, density):
        return (0.0, 0.0, 0.0, self.volume, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def Copy(self):
        return FakeBody(self.faces, self.edges, volume=self.volume, name=self.Name)

    def Copy2(self, preserve_ids):
        return self.Copy()


def box_body(x0=0.0, y0=0.0, z0=0.0, x1=0.08, y1=0.06, z1=0.01) -> FakeBody:
    """An axis-aligned box: 6 planar faces with outward normals, 12 straight edges.

    Face order (stable, so tests can assert indices): -Z, +Z, -Y, +Y, -X, +X.
    """
    cx, cy, cz = (x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2
    dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
    faces = [
        FakeFace(normal=(0, 0, -1), point=(cx, cy, z0), area=dx * dy, box=(x0, y0, z0, x1, y1, z0)),
        FakeFace(normal=(0, 0, 1), point=(cx, cy, z1), area=dx * dy, box=(x0, y0, z1, x1, y1, z1)),
        FakeFace(normal=(0, -1, 0), point=(cx, y0, cz), area=dx * dz, box=(x0, y0, z0, x1, y0, z1)),
        FakeFace(normal=(0, 1, 0), point=(cx, y1, cz), area=dx * dz, box=(x0, y1, z0, x1, y1, z1)),
        FakeFace(normal=(-1, 0, 0), point=(x0, cy, cz), area=dy * dz, box=(x0, y0, z0, x0, y1, z1)),
        FakeFace(normal=(1, 0, 0), point=(x1, cy, cz), area=dy * dz, box=(x1, y0, z0, x1, y1, z1)),
    ]
    corners = {
        (i, j, k): (x1 if i else x0, y1 if j else y0, z1 if k else z0)
        for i in (0, 1)
        for j in (0, 1)
        for k in (0, 1)
    }
    edges = []
    for (i, j, k), point in corners.items():
        for axis in range(3):
            key = [i, j, k]
            if key[axis] == 0:
                key[axis] = 1
                edges.append(FakeEdge(point, corners[tuple(key)]))
    for face in faces:  # an edge bounds a face when both ends lie in its plane
        normal = face.Normal
        level = sum(normal[k] * face.point[k] for k in range(3))
        face.edges = [
            edge
            for edge in edges
            if all(
                abs(sum(normal[k] * end[k] for k in range(3)) - level) < 1e-12
                for end in (edge.start, edge.end)
            )
        ]
    return FakeBody(faces, edges, volume=dx * dy * dz)
