"""Writes an animated GIF with nothing but numpy, since Blender has no GIF output of its own."""

import struct

import numpy as np


def _palette(samples):
    """255 colours that suit `samples` (n x 3 uint8), by k-means over a coarse histogram."""
    s = samples.astype(np.int32) >> 3
    bins, count = np.unique((s[:, 0] << 10) | (s[:, 1] << 5) | s[:, 2], return_counts=True)
    colors = np.stack([bins >> 10, (bins >> 5) & 31, bins & 31], 1).astype(np.float32) * 8 + 4
    weight = np.sqrt(count.astype(np.float32))  # small bright handles count too
    if len(colors) <= 255:
        centers = colors
    else:
        # seeds spread over the colours in use, along a curve that keeps neighbours together
        order = np.argsort(colors @ np.array([0.3, 0.59, 0.11], np.float32), kind="stable")
        share = np.cumsum(weight[order])
        centers = colors[order][np.searchsorted(share, np.linspace(0, share[-1], 257)[1:-1][:255])]
        for _ in range(16):
            nearest = _nearest(colors, centers)
            total = np.bincount(nearest, weight, 255)
            for c in range(3):
                mean = np.bincount(nearest, weight * colors[:, c], 255)
                centers[:, c] = np.where(total > 0, mean / np.maximum(total, 1e-6), centers[:, c])
    out = np.zeros((256, 3), np.uint8)
    out[:len(centers)] = np.clip(np.round(centers), 0, 255)
    return out


def _nearest(colors, centers):
    square = (centers ** 2).sum(1)
    out = np.empty(len(colors), np.int64)
    for i in range(0, len(colors), 16384):
        out[i:i + 16384] = (square - 2 * colors[i:i + 16384] @ centers.T).argmin(1)
    return out


def _lzw(indices):
    """GIF's LZW for 8-bit indices, already split into data blocks."""
    clear, stop = 256, 257
    data = bytearray()
    table, free, bits = {}, 258, 9
    buffer, held = clear, 9
    pixels = indices.tobytes()
    prefix = pixels[0]
    for value in pixels[1:]:
        key = prefix << 8 | value
        code = table.get(key)
        if code is not None:
            prefix = code
            continue
        buffer |= prefix << held
        held += bits
        while held >= 8:
            data.append(buffer & 255)
            buffer >>= 8
            held -= 8
        prefix = value
        if free < 4096:
            table[key] = free
            if free == 1 << bits:
                bits += 1
            free += 1
        else:
            buffer |= clear << held
            held += bits
            table, free, bits = {}, 258, 9
    buffer |= prefix << held
    held += bits
    if free == 1 << bits and bits < 12:  # the decoder has added one more code by now
        bits += 1
    buffer |= stop << held
    held += bits
    while held > 0:
        data.append(buffer & 255)
        buffer >>= 8
        held -= 8
    out = bytearray([8])
    for i in range(0, len(data), 255):
        block = data[i:i + 255]
        out.append(len(block))
        out += block
    out.append(0)
    return bytes(out)


def write(path, frames, order, hundredths):
    """`frames`: equal-sized h x w x 3 uint8 arrays. `order`: which frame to show, in turn; a frame
    shown twice is only encoded once. `hundredths`: time each one stays, in 1/100 s, or a list with one
    for each entry in `order`."""
    times = hundredths if isinstance(hundredths, list) else [hundredths] * len(order)
    h, w = frames[0].shape[:2]
    step = max(1, len(frames) * h * w // 400000)
    palette = _palette(np.concatenate([f.reshape(-1, 3)[i % step::step] for i, f in enumerate(frames)]))
    # nearest palette entry for every colour, at 6 bits a channel
    axis = np.arange(64, dtype=np.float32) * 4 + 2
    cube = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
    lookup = _nearest(cube, palette[:255].astype(np.float32)).astype(np.uint8)
    # a fixed 8 x 8 dither hides banding on the backdrop and doesn't crawl between frames
    bayer = np.array([[0]])
    for _ in range(3):
        bayer = np.block([[4 * bayer, 4 * bayer + 2], [4 * bayer + 3, 4 * bayer + 1]])
    dither = np.tile(((bayer + 0.5) / 64 - 0.5) * 9, (h // 8 + 1, w // 8 + 1))[:h, :w, None]
    packed = []
    for f in frames:
        q = np.clip(f + dither, 0, 255).astype(np.int32) >> 2
        packed.append(_lzw(lookup[(q[..., 0] << 12) | (q[..., 1] << 6) | q[..., 2]]))
    with open(path, "wb") as out:
        out.write(b"GIF89a" + struct.pack("<HHBBB", w, h, 0xF7, 0, 0) + palette.tobytes())
        out.write(b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00")
        for i, time in zip(order, times):
            out.write(b"\x21\xf9\x04\x04" + struct.pack("<H", time) + b"\x00\x00")
            out.write(b"\x2c" + struct.pack("<HHHHB", 0, 0, w, h, 0) + packed[i])
        out.write(b"\x3b")
