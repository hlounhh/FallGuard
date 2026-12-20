"""Fit a preview into a resizable window without stretching or cropping."""

import cv2
import numpy as np


def draw_status(image, labels, *, position="top", colors=None):
    """Status text drawn directly over the video with a dark outline for
    readability on any background — no band, the scene stays untouched.
    position="bottom" pins the last label just above the lower edge.
    colors: optional per-label BGR fills (None entries fall back to white)."""
    scale = min(0.6, max(0.28, image.shape[1] / 1500))
    line_height = max(19, round(scale * 40))
    fills = list(colors) if colors else []
    for index, label in enumerate(labels):
        if position == "bottom":
                                                                   
            y = image.shape[0] - (len(labels) - index) * line_height - 6
            origin = (8, max(line_height, y))
        else:
            origin = (8, 22 + index * line_height)
        fill = fills[index] if index < len(fills) and fills[index] else (240, 240, 240)
        cv2.putText(image, label, origin, cv2.FONT_HERSHEY_SIMPLEX, scale,
                    (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(image, label, origin, cv2.FONT_HERSHEY_SIMPLEX, scale,
                    fill, 1, cv2.LINE_AA)


def fit_preview(image: np.ndarray, width: int, height: int) -> np.ndarray:
    if width <= 0 or height <= 0 or image.shape[0] <= 0 or image.shape[1] <= 0:
        raise ValueError("Preview dimensions must be positive.")
    source_height, source_width = image.shape[:2]
    if (source_width, source_height) == (width, height):
        return image
    ratio = min(width / source_width, height / source_height)
    fitted_width = min(width, max(1, round(source_width * ratio)))
    fitted_height = min(height, max(1, round(source_height * ratio)))
    interpolation = cv2.INTER_AREA if ratio < 1 else cv2.INTER_LINEAR
    fitted = cv2.resize(image, (fitted_width, fitted_height), interpolation=interpolation)
    canvas = np.zeros((height, width, 3), dtype=image.dtype)
    left = (width - fitted_width) // 2
    top = (height - fitted_height) // 2
    canvas[top:top + fitted_height, left:left + fitted_width] = fitted
    return canvas


def compose_secondary_tiles(image: np.ndarray, tiles: list[tuple], main_width: int) -> np.ndarray:
    """Cột camera phụ bên phải khung chính; tile None = ô xám "MAT HINH".

    tiles: [(ảnh hoặc None, nhãn), ...] theo thứ tự camera phụ.
    """
    if not tiles:
        return image
    height = image.shape[0]
    column_width = max(200, main_width // 4)
    tile_height = height // len(tiles)
    column = np.zeros((height, column_width, 3), dtype=image.dtype)
    for index, (frame, label) in enumerate(tiles):
        top = index * tile_height
        cell = column[top:top + tile_height]
        if frame is not None and frame.size:
            scale = min(column_width / frame.shape[1], tile_height / frame.shape[0])
            fitted = cv2.resize(frame, (max(1, round(frame.shape[1] * scale)),
                                        max(1, round(frame.shape[0] * scale))),
                                interpolation=cv2.INTER_AREA)
            offset_x = (column_width - fitted.shape[1]) // 2
            offset_y = (tile_height - fitted.shape[0]) // 2
            cell[offset_y:offset_y + fitted.shape[0],
                 offset_x:offset_x + fitted.shape[1]] = fitted
        else:
            cell[:] = (30, 30, 30)
        cv2.putText(cell, label[:38], (6, min(20, tile_height - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, (200, 220, 255), 1, cv2.LINE_AA)
        cv2.rectangle(column, (0, top), (column_width - 1, top + tile_height - 1),
                      (60, 60, 60), 1)
    return np.hstack((image, column))
