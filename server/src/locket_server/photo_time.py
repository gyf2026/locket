"""Read only EXIF original capture time, never file modification or digitization time."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import re
import struct
from zlib import crc32


def fields(dt, basis):
    local = dt.replace(tzinfo=None).isoformat(timespec="milliseconds")
    result = {"capture_basis": basis, "capture_local": local, "capture_date": local[:10]}
    if dt.utcoffset() is not None:
        result["capture_offset"] = dt.isoformat()[len(dt.replace(tzinfo=None).isoformat()):]
    return result


def _png_exif(data):
    # Pillow's PNG getexif() can decode the entire raster to find a trailing eXIf.
    pos = 8
    while pos + 12 <= len(data):
        size = int.from_bytes(data[pos:pos + 4], "big")
        end = pos + 8 + size
        if end + 4 > len(data) or data[pos + 4:pos + 8] == b"IEND":
            break
        if data[pos + 4:pos + 8] == b"eXIf" and size <= 1024 * 1024:
            if crc32(data[pos + 4:end]) == int.from_bytes(data[end:end + 4], "big"):
                return data[pos + 8:end]
        pos = end + 4
    return None


def read(data, fmt):
    from PIL import Image, ExifTags
    try:
        if fmt == "PNG":
            blob = _png_exif(data)
            if not blob:
                return None
            exif = Image.Exif()
            exif.load(blob)
        else:
            with Image.open(BytesIO(data), formats=["JPEG"]) as image:
                exif = image.getexif()
        tags = exif.get_ifd(ExifTags.IFD.Exif)
        if ExifTags.Base.DateTimeOriginal not in tags:
            tags = exif
        raw = str(tags.get(ExifTags.Base.DateTimeOriginal, "")).strip()
        if not re.fullmatch(r"[0-9]{4}:[0-9]{2}:[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", raw):
            return None
        dt = datetime.strptime(raw, "%Y:%m:%d %H:%M:%S")
        fraction = str(tags.get(ExifTags.Base.SubsecTimeOriginal, "")).strip()
        if re.fullmatch("[0-9]+", fraction):
            dt = dt.replace(microsecond=int((fraction + "000")[:3]) * 1000)
        offset = str(tags.get(ExifTags.Base.OffsetTimeOriginal, "")).strip()
        if re.fullmatch(r"[+-](?:0[0-9]|1[0-4]):[0-5][0-9]", offset) and offset != "-00:00":
            delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[4:]))
            if delta <= timedelta(hours=14):
                dt = dt.replace(tzinfo=timezone(delta if offset[0] == "+" else -delta))
                dt.astimezone(timezone.utc)  # reject overflow at calendar boundaries
        return dt
    except (OSError, ValueError, TypeError, SyntaxError, IndexError, KeyError, OverflowError,
            Image.DecompressionBombError, struct.error):
        return None
