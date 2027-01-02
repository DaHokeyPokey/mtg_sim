"""The Windows .ico that packaging/mtg_sim.spec makes from the app's icon. Standard library only."""
import struct


def ico(pngs):
    """An .ico file's bytes from {size: PNG bytes}, each a square image up to 256 pixels. Windows reads PNGs in an .ico."""
    header = struct.pack("<HHH", 0, 1, len(pngs))  # reserved, 1 for an icon, the number of images
    offset = len(header) + 16 * len(pngs)  # the PNGs follow the header and one 16-byte entry for each
    entries = []
    for size, png in pngs.items():
        side = 0 if size == 256 else size  # one byte, where 0 is 256; struct refuses a bigger size
        # width, height, no palette, reserved, 1 color plane, 32 bits per pixel, the PNG's length and where it starts
        entries.append(struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    return header + b"".join(entries) + b"".join(pngs.values())
