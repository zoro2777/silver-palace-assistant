"""1080p baseline coordinate geometry and resolution scaling.

All screen_info definitions are authored in 1920x1080 logical coordinates.
ResolutionProfile converts logical points/rects to physical client-area pixels
and supports future multi-resolution and automatic resolution detection.
"""

from __future__ import annotations

from dataclasses import dataclass

BASE_WIDTH = 1920
BASE_HEIGHT = 1080


@dataclass(frozen=True)
class Point:
    x: int
    y: int


@dataclass(frozen=True)
class Rect:
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        return max(0, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(0, self.y2 - self.y1)

    @property
    def center(self) -> Point:
        return Point((self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2)

    @classmethod
    def from_list(cls, coords: list[int] | tuple[int, int, int, int]) -> Rect:
        if len(coords) != 4:
            raise ValueError(f"Expected 4 coordinates [x1, y1, x2, y2], got {coords}")
        return cls(int(coords[0]), int(coords[1]), int(coords[2]), int(coords[3]))

    def to_list(self) -> list[int]:
        return [self.x1, self.y1, self.x2, self.y2]


@dataclass(frozen=True)
class ResolutionProfile:
    """Maps 1920x1080 logical coordinates to an actual client-area resolution."""

    width: int = BASE_WIDTH
    height: int = BASE_HEIGHT
    base_width: int = BASE_WIDTH
    base_height: int = BASE_HEIGHT
    auto_scale: bool = True

    @property
    def is_native_1080p(self) -> bool:
        return self.width == BASE_WIDTH and self.height == BASE_HEIGHT

    @property
    def scale_x(self) -> float:
        return self.width / float(self.base_width) if self.auto_scale else 1.0

    @property
    def scale_y(self) -> float:
        return self.height / float(self.base_height) if self.auto_scale else 1.0

    @property
    def aspect_ratio(self) -> float:
        return self.width / float(max(1, self.height))

    def to_client_point(self, pt: Point) -> Point:
        """Scale a 1080p logical Point into actual client pixels."""
        x = round(pt.x * self.scale_x)
        y = round(pt.y * self.scale_y)
        return Point(
            x=max(0, min(self.width - 1, x)),
            y=max(0, min(self.height - 1, y)),
        )

    def to_client_rect(self, rect: Rect) -> Rect:
        """Scale a 1080p logical Rect into actual client pixels."""
        x1 = max(0, min(self.width, round(rect.x1 * self.scale_x)))
        y1 = max(0, min(self.height, round(rect.y1 * self.scale_y)))
        x2 = max(x1, min(self.width, round(rect.x2 * self.scale_x)))
        y2 = max(y1, min(self.height, round(rect.y2 * self.scale_y)))
        return Rect(x1, y1, x2, y2)

    def to_logical_point(self, client_pt: Point) -> Point:
        """Convert actual client pixels back into 1080p logical coordinates."""
        sx = self.scale_x or 1.0
        sy = self.scale_y or 1.0
        return Point(round(client_pt.x / sx), round(client_pt.y / sy))

    def to_normalized(self, pt: Point) -> tuple[float, float]:
        """Convert a 1080p logical Point into [0.0, 1.0] normalized coordinates."""
        return (
            round(pt.x / float(self.base_width), 6),
            round(pt.y / float(self.base_height), 6),
        )
