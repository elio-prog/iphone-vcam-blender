# SPDX-License-Identifier: GPL-3.0-or-later
"""JPEG encoding (no bpy). simplejpeg = libjpeg-turbo; shipped as a wheel with the extension."""

import numpy as np


class EncoderUnavailable(RuntimeError):
    pass


def _simplejpeg():
    try:
        import simplejpeg
    except ImportError as exc:  # extension installed without its wheel?
        raise EncoderUnavailable("simplejpeg is missing: reinstall the extension zip") from exc
    return simplejpeg


def encode_jpeg(rgba, quality=70):
    """RGBA uint8 image (H, W, 4), top row first -> JPEG bytes."""
    img = np.ascontiguousarray(rgba, dtype=np.uint8)
    return _simplejpeg().encode_jpeg(img, quality=int(quality), colorspace="RGBA",
                                     colorsubsampling="420", fastdct=True)


def available():
    try:
        _simplejpeg()
        return True
    except EncoderUnavailable:
        return False
