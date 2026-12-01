# Vendored-From: https://github.com/microsoft/UFO
# Commit: eae3c0a8d168c47cb10df0652e293e092eda1078
# Path: ufo/automator/ui_control/screenshot.py#L1223-L1275
# SPDX-License-Identifier: MIT
# Copyright (c) Microsoft Corporation.
# Modified-By-Koan: rectangle tuples instead of UIAWrapper; return additional
# indexes; require threshold; reject malformed geometry; guard zero-area union.
"""UIA-first overlap selection for one window snapshot in one coordinate space."""

import math


def _rectangle(rect):
    if (not isinstance(rect, (list, tuple)) or len(rect) != 4
            or any(type(value) is not int for value in rect)
            or rect[2] < rect[0] or rect[3] < rect[1]):
        raise ValueError('rectangle must contain ordered integer edges')
    return rect


def control_iou(rect1, rect2):
    """Intersection / union; a degenerate rectangle has no overlap evidence."""
    rect1, rect2 = _rectangle(rect1), _rectangle(rect2)
    left, top = max(rect1[0], rect2[0]), max(rect1[1], rect2[1])
    right, bottom = min(rect1[2], rect2[2]), min(rect1[3], rect2[3])
    intersection = max(0, right - left) * max(0, bottom - top)
    area1 = (rect1[2] - rect1[0]) * (rect1[3] - rect1[1])
    area2 = (rect2[2] - rect2[0]) * (rect2[3] - rect2[1])
    union = area1 + area2 - intersection
    return intersection / union if union else 0.0


def uncovered_indices(main_rects, additional_rects, *, iou_overlap_threshold):
    """Keep additions whose IoU with every primary rect is <= the threshold.

    As upstream, only primary controls suppress additions: this is not visual
    non-maximum suppression. Order is stable and the inputs are never changed.
    Threshold 0 removes any positive overlap; 1 disables overlap suppression.
    """
    if (type(iou_overlap_threshold) not in (int, float)
            or not math.isfinite(iou_overlap_threshold)
            or not 0 <= iou_overlap_threshold <= 1):
        raise ValueError('IoU threshold must be finite and between 0 and 1')
    main = [_rectangle(rect) for rect in main_rects]
    additional = [_rectangle(rect) for rect in additional_rects]
    return [index for index, rect in enumerate(additional)
            if not any(control_iou(rect, primary) > iou_overlap_threshold
                       for primary in main)]
