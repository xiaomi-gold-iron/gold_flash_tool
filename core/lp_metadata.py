"""Pure-Python Android liblp (LpMetadata) and Android sparse image utilities.

Supports parsing, extent reallocation/resizing, and serializing Android dynamic
partition metadata (v10.0 and v10.2) inside the physical ``super`` partition, as
well as streaming Android sparse images (magic 0xED26FF3A) without loading full
images into memory.
"""

from dataclasses import dataclass, field
import hashlib
import os
import struct
from typing import Iterator, List, Optional, Tuple

# Android liblp constants
LP_METADATA_GEOMETRY_MAGIC = 0x616C4467
LP_METADATA_GEOMETRY_SIZE = 4096
LP_METADATA_GEOMETRY_STRUCT_SIZE = 52
LP_PARTITION_RESERVED_BYTES = 4096

LP_METADATA_HEADER_MAGIC = 0x414C5030
LP_METADATA_MAJOR_VERSION = 10
LP_METADATA_HEADER_V1_0_SIZE = 128
LP_METADATA_HEADER_V1_2_SIZE = 256

LP_SECTOR_SIZE = 512

LP_TARGET_TYPE_LINEAR = 0
LP_TARGET_TYPE_ZERO = 1

# Android sparse image constants
SPARSE_HEADER_MAGIC = 0xED26FF3A
SPARSE_HEADER_FMT = "<IHHHHIIII"
SPARSE_HEADER_SIZE = struct.calcsize(SPARSE_HEADER_FMT)
SPARSE_CHUNK_HDR_FMT = "<HHII"
SPARSE_CHUNK_HDR_SIZE = struct.calcsize(SPARSE_CHUNK_HDR_FMT)

CHUNK_TYPE_RAW = 0xCAC1
CHUNK_TYPE_FILL = 0xCAC2
CHUNK_TYPE_DONT_CARE = 0xCAC3
CHUNK_TYPE_CRC32 = 0xCAC4


@dataclass
class LpMetadataGeometry:
    metadata_max_size: int
    metadata_slot_count: int
    logical_block_size: int
    raw_struct: bytes = b""

    def primary_slot_offset(self, slot: int) -> int:
        return (
            LP_PARTITION_RESERVED_BYTES
            + LP_METADATA_GEOMETRY_SIZE * 2
            + slot * self.metadata_max_size
        )

    def backup_slot_offset(self, slot: int) -> int:
        return (
            LP_PARTITION_RESERVED_BYTES
            + LP_METADATA_GEOMETRY_SIZE * 2
            + (self.metadata_slot_count + slot) * self.metadata_max_size
        )


@dataclass
class LpExtent:
    num_sectors: int
    target_type: int
    target_data: int
    target_source: int = 0

    @property
    def offset_bytes(self) -> int:
        return self.target_data * LP_SECTOR_SIZE

    @property
    def size_bytes(self) -> int:
        return self.num_sectors * LP_SECTOR_SIZE


@dataclass
class LpPartition:
    name: str
    attributes: int
    first_extent_index: int
    num_extents: int
    group_index: int


@dataclass
class LpGroup:
    name: str
    flags: int
    maximum_size: int


@dataclass
class LpBlockDevice:
    first_logical_sector: int
    alignment: int
    alignment_offset: int
    size: int
    partition_name: str
    flags: int = 0


@dataclass
class LpMetadata:
    geometry: LpMetadataGeometry
    major_version: int
    minor_version: int
    header_size: int
    header_tail: bytes  # Preserves bytes [128:header_size] (e.g. v10.2 flags)
    partitions: List[LpPartition] = field(default_factory=list)
    extents: List[LpExtent] = field(default_factory=list)
    groups: List[LpGroup] = field(default_factory=list)
    block_devices: List[LpBlockDevice] = field(default_factory=list)
    slot_index: int = 0

    def get_partition(self, name: str) -> Optional[LpPartition]:
        low = name.lower()
        return next((p for p in self.partitions if p.name.lower() == low), None)

    def get_partition_extents(self, part: LpPartition) -> List[LpExtent]:
        return self.extents[part.first_extent_index : part.first_extent_index + part.num_extents]

    def get_partition_size(self, part: LpPartition) -> int:
        return sum(e.size_bytes for e in self.get_partition_extents(part))

    def get_group_name(self, part: LpPartition) -> str:
        if 0 <= part.group_index < len(self.groups):
            return self.groups[part.group_index].name
        return "default"


def _decode_cstr(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")


def _encode_cstr(text: str, size: int) -> bytes:
    encoded = text.encode("utf-8")[: size - 1]
    return encoded + b"\x00" * (size - len(encoded))


def parse_geometry(super_head: bytes) -> Optional[LpMetadataGeometry]:
    """Parse and checksum-verify LpMetadataGeometry at +0x1000 (fallback +0x2000)."""
    for offset in (LP_PARTITION_RESERVED_BYTES, LP_PARTITION_RESERVED_BYTES + LP_METADATA_GEOMETRY_SIZE):
        if len(super_head) < offset + LP_METADATA_GEOMETRY_STRUCT_SIZE:
            continue
        magic, struct_size = struct.unpack_from("<II", super_head, offset)
        if magic != LP_METADATA_GEOMETRY_MAGIC or struct_size < LP_METADATA_GEOMETRY_STRUCT_SIZE:
            continue
        if len(super_head) < offset + struct_size:
            continue
        raw = bytearray(super_head[offset : offset + struct_size])
        stored_chk = bytes(raw[8:40])
        raw[8:40] = b"\x00" * 32
        if hashlib.sha256(raw).digest() != stored_chk:
            continue
        meta_max_size, slot_count, logical_block_size = struct.unpack_from("<III", super_head, offset + 40)
        if meta_max_size == 0 or slot_count == 0 or logical_block_size == 0:
            continue
        return LpMetadataGeometry(
            metadata_max_size=meta_max_size,
            metadata_slot_count=slot_count,
            logical_block_size=logical_block_size,
            raw_struct=bytes(super_head[offset : offset + struct_size]),
        )
    return None


def parse_metadata_blob(blob: bytes, geometry: LpMetadataGeometry, slot_index: int = 0) -> Optional[LpMetadata]:
    """Parse and checksum-verify a single LpMetadata slot blob."""
    if len(blob) < LP_METADATA_HEADER_V1_0_SIZE:
        return None
    magic, major, minor, header_size = struct.unpack_from("<IHHI", blob, 0)
    if magic != LP_METADATA_HEADER_MAGIC or major != LP_METADATA_MAJOR_VERSION:
        return None
    if header_size < LP_METADATA_HEADER_V1_0_SIZE or len(blob) < header_size:
        return None

    stored_hdr_chk = blob[12:44]
    tables_size = struct.unpack_from("<I", blob, 44)[0]
    stored_tbl_chk = blob[48:80]

    if header_size + tables_size > len(blob):
        return None

    hdr_check_buf = bytearray(blob[:header_size])
    hdr_check_buf[12:44] = b"\x00" * 32
    if hashlib.sha256(hdr_check_buf).digest() != stored_hdr_chk:
        return None

    tables_buf = blob[header_size : header_size + tables_size]
    if hashlib.sha256(tables_buf).digest() != stored_tbl_chk:
        return None

    p_off, p_cnt, p_esz = struct.unpack_from("<III", blob, 80)
    e_off, e_cnt, e_esz = struct.unpack_from("<III", blob, 92)
    g_off, g_cnt, g_esz = struct.unpack_from("<III", blob, 104)
    b_off, b_cnt, b_esz = struct.unpack_from("<III", blob, 116)

    if p_esz < 52 or e_esz < 24 or g_esz < 48 or b_esz < 64:
        return None

    partitions: List[LpPartition] = []
    for i in range(p_cnt):
        o = p_off + i * p_esz
        name = _decode_cstr(tables_buf[o : o + 36])
        attrs, first_ext, num_ext, grp_idx = struct.unpack_from("<IIII", tables_buf, o + 36)
        partitions.append(LpPartition(name, attrs, first_ext, num_ext, grp_idx))

    extents: List[LpExtent] = []
    for i in range(e_cnt):
        o = e_off + i * e_esz
        num_sec, ttype, tdata, tsrc = struct.unpack_from("<QIQI", tables_buf, o)
        extents.append(LpExtent(num_sec, ttype, tdata, tsrc))

    groups: List[LpGroup] = []
    for i in range(g_cnt):
        o = g_off + i * g_esz
        name = _decode_cstr(tables_buf[o : o + 36])
        flags, max_size = struct.unpack_from("<IQ", tables_buf, o + 36)
        groups.append(LpGroup(name, flags, max_size))

    block_devices: List[LpBlockDevice] = []
    for i in range(b_cnt):
        o = b_off + i * b_esz
        first_sec, align, align_off, size = struct.unpack_from("<QIIQ", tables_buf, o)
        pname = _decode_cstr(tables_buf[o + 24 : o + 60])
        flags = struct.unpack_from("<I", tables_buf, o + 60)[0]
        block_devices.append(LpBlockDevice(first_sec, align, align_off, size, pname, flags))

    header_tail = bytes(blob[LP_METADATA_HEADER_V1_0_SIZE:header_size])
    return LpMetadata(
        geometry=geometry,
        major_version=major,
        minor_version=minor,
        header_size=header_size,
        header_tail=header_tail,
        partitions=partitions,
        extents=extents,
        groups=groups,
        block_devices=block_devices,
        slot_index=slot_index,
    )


def serialize_metadata(meta: LpMetadata) -> bytes:
    """Serialize LpMetadata into a checksum-valid binary blob padded to 4096-byte alignment."""
    p_buf = bytearray()
    for p in meta.partitions:
        p_buf.extend(_encode_cstr(p.name, 36))
        p_buf.extend(struct.pack("<IIII", p.attributes, p.first_extent_index, p.num_extents, p.group_index))

    e_buf = bytearray()
    for e in meta.extents:
        e_buf.extend(struct.pack("<QIQI", e.num_sectors, e.target_type, e.target_data, e.target_source))

    g_buf = bytearray()
    for g in meta.groups:
        g_buf.extend(_encode_cstr(g.name, 36))
        g_buf.extend(struct.pack("<IQ", g.flags, g.maximum_size))

    b_buf = bytearray()
    for b in meta.block_devices:
        b_buf.extend(struct.pack("<QIIQ", b.first_logical_sector, b.alignment, b.alignment_offset, b.size))
        b_buf.extend(_encode_cstr(b.partition_name, 36))
        b_buf.extend(struct.pack("<I", b.flags))

    p_off = 0
    e_off = len(p_buf)
    g_off = e_off + len(e_buf)
    b_off = g_off + len(g_buf)
    tables = bytes(p_buf + e_buf + g_buf + b_buf)
    tables_chk = hashlib.sha256(tables).digest()

    header = bytearray(meta.header_size)
    struct.pack_into("<IHHI", header, 0, LP_METADATA_HEADER_MAGIC, meta.major_version, meta.minor_version, meta.header_size)
    struct.pack_into("<I", header, 44, len(tables))
    header[48:80] = tables_chk
    struct.pack_into("<III", header, 80, p_off, len(meta.partitions), 52)
    struct.pack_into("<III", header, 92, e_off, len(meta.extents), 24)
    struct.pack_into("<III", header, 104, g_off, len(meta.groups), 48)
    struct.pack_into("<III", header, 116, b_off, len(meta.block_devices), 64)
    if meta.header_size > LP_METADATA_HEADER_V1_0_SIZE:
        tail = meta.header_tail[: meta.header_size - LP_METADATA_HEADER_V1_0_SIZE]
        header[LP_METADATA_HEADER_V1_0_SIZE : LP_METADATA_HEADER_V1_0_SIZE + len(tail)] = tail

    header[12:44] = hashlib.sha256(header).digest()

    blob = bytes(header) + tables
    if len(blob) > meta.geometry.metadata_max_size:
        raise ValueError(
            f"Serialized LpMetadata ({len(blob)} bytes) exceeds metadata_max_size ({meta.geometry.metadata_max_size})"
        )
    # Pad to 4096-byte UFS block boundary (without exceeding metadata_max_size)
    blk = max(meta.geometry.logical_block_size, 4096)
    rem = len(blob) % blk
    if rem:
        pad = min(blk - rem, meta.geometry.metadata_max_size - len(blob))
        blob += b"\x00" * pad
    return blob


def _align_up(value: int, alignment: int) -> int:
    if alignment <= 1:
        return value
    return ((value + alignment - 1) // alignment) * alignment


def ensure_logical_partition(
    meta: LpMetadata,
    part_name: str,
    group_name: str = "",
    attributes: int = 0x1,
) -> Tuple[LpPartition, bool]:
    """Return existing LpPartition or create one (and its group if missing)."""
    for existing in meta.partitions:
        if existing.name.lower() == part_name.lower():
            return existing, False

    grp_idx = 0
    desired_group = group_name
    if not desired_group:
        if part_name.lower().endswith("_a"):
            for g in meta.groups:
                if g.name.endswith("_a"):
                    desired_group = g.name
                    break
                if g.name.endswith("_b"):
                    desired_group = g.name[:-2] + "_a"
        elif part_name.lower().endswith("_b"):
            for g in meta.groups:
                if g.name.endswith("_b"):
                    desired_group = g.name
                    break
                if g.name.endswith("_a"):
                    desired_group = g.name[:-2] + "_b"

    if desired_group:
        found_grp = next((i for i, g in enumerate(meta.groups) if g.name == desired_group), None)
        if found_grp is not None:
            grp_idx = found_grp
        else:
            peer_name = (
                desired_group[:-2] + "_b"
                if desired_group.endswith("_a")
                else (desired_group[:-2] + "_a" if desired_group.endswith("_b") else "")
            )
            peer_grp = next((g for g in meta.groups if g.name == peer_name), None)
            max_sz = peer_grp.maximum_size if peer_grp is not None else 0
            flags = peer_grp.flags if peer_grp is not None else 0
            grp_idx = len(meta.groups)
            meta.groups.append(LpGroup(desired_group, flags, max_sz))

    new_part = LpPartition(part_name, attributes, 0, 0, grp_idx)
    meta.partitions.append(new_part)
    return new_part, True


def resize_logical_partition(
    meta: LpMetadata,
    part_name: str,
    new_size_bytes: int,
    extra_used_ranges: Optional[List[Tuple[int, int]]] = None,
    group_name: str = "",
) -> Tuple[LpPartition, bool]:
    """Ensure logical partition has linear extents covering ``new_size_bytes``.

    Returns ``(partition, metadata_changed)``. Preserves all other partitions'
    extents untouched (including ``extra_used_ranges`` from peer metadata slots),
    respects group ``maximum_size`` and block device bounds and alignment, and
    allocates from free sector ranges inside ``super``.
    """
    target, created = ensure_logical_partition(meta, part_name, group_name=group_name)
    target_idx = next(
        i for i, p in enumerate(meta.partitions) if p.name.lower() == target.name.lower()
    )

    logical_blk = max(meta.geometry.logical_block_size, LP_SECTOR_SIZE)
    aligned_bytes = _align_up(max(0, new_size_bytes), logical_blk)
    needed_sectors = aligned_bytes // LP_SECTOR_SIZE

    cur_extents = meta.get_partition_extents(target)
    cur_sectors = sum(e.num_sectors for e in cur_extents)
    if (
        not created
        and needed_sectors == cur_sectors
        and all(e.target_type == LP_TARGET_TYPE_LINEAR for e in cur_extents)
    ):
        return target, False

    if not meta.block_devices:
        raise ValueError("Super metadata contains no block devices")
    bdev = meta.block_devices[0]
    first_sector = bdev.first_logical_sector
    total_sectors = bdev.size // LP_SECTOR_SIZE
    align_sectors = max(1, (bdev.alignment or logical_blk) // LP_SECTOR_SIZE)
    blk_sectors = max(1, logical_blk // LP_SECTOR_SIZE)

    # Check group maximum_size constraint
    if 0 <= target.group_index < len(meta.groups):
        grp = meta.groups[target.group_index]
        if grp.maximum_size > 0:
            other_group_bytes = sum(
                meta.get_partition_size(p)
                for i, p in enumerate(meta.partitions)
                if i != target_idx and p.group_index == target.group_index
            )
            if other_group_bytes + aligned_bytes > grp.maximum_size:
                free_grp = max(0, grp.maximum_size - other_group_bytes)
                raise ValueError(
                    f"Image ({aligned_bytes} bytes) exceeds available space in super group "
                    f"'{grp.name}' ({free_grp} bytes free of {grp.maximum_size} bytes)"
                )

    # Build sorted list of occupied sector intervals from all OTHER partitions (and peer slots)
    occupied: List[Tuple[int, int]] = []
    for i, p in enumerate(meta.partitions):
        if i == target_idx:
            continue
        for e in meta.get_partition_extents(p):
            if e.target_type == LP_TARGET_TYPE_LINEAR and e.num_sectors > 0:
                occupied.append((e.target_data, e.target_data + e.num_sectors))
    if extra_used_ranges:
        for start_s, end_s in extra_used_ranges:
            if end_s > start_s:
                occupied.append((start_s, end_s))
    occupied.sort()

    # Compute free gaps [start, end) inside super
    free_gaps: List[Tuple[int, int]] = []
    cursor = first_sector
    for occ_start, occ_end in occupied:
        if occ_start > cursor:
            free_gaps.append((cursor, occ_start))
        cursor = max(cursor, occ_end)
    if cursor < total_sectors:
        free_gaps.append((cursor, total_sectors))

    # Build new extents for target:
    # 1. If shrinking existing linear extents, trim in-place first (zero churn)
    new_extents: List[LpExtent] = []
    if needed_sectors == 0:
        new_extents = []
    elif (
        cur_extents
        and all(e.target_type == LP_TARGET_TYPE_LINEAR for e in cur_extents)
        and needed_sectors <= cur_sectors
    ):
        rem = needed_sectors
        for e in cur_extents:
            if rem <= 0:
                break
            take = min(rem, e.num_sectors)
            new_extents.append(LpExtent(take, LP_TARGET_TYPE_LINEAR, e.target_data, e.target_source))
            rem -= take
    else:
        # Try single contiguous aligned allocation first, then fall back to multi-extent
        allocated = False
        for gap_start, gap_end in free_gaps:
            aligned_start = _align_up(gap_start, align_sectors)
            if aligned_start + needed_sectors <= gap_end:
                new_extents = [LpExtent(needed_sectors, LP_TARGET_TYPE_LINEAR, aligned_start, 0)]
                allocated = True
                break

        if not allocated:
            # Multi-extent allocation across aligned free gaps
            rem = needed_sectors
            for gap_start, gap_end in free_gaps:
                if rem <= 0:
                    break
                aligned_start = _align_up(gap_start, align_sectors)
                if aligned_start >= gap_end:
                    aligned_start = _align_up(gap_start, blk_sectors)
                avail = ((gap_end - aligned_start) // blk_sectors) * blk_sectors
                if avail <= 0:
                    continue
                take = min(rem, avail)
                new_extents.append(LpExtent(take, LP_TARGET_TYPE_LINEAR, aligned_start, 0))
                rem -= take
            if rem > 0:
                total_free = sum(max(0, ge - gs) for gs, ge in free_gaps) * LP_SECTOR_SIZE
                raise ValueError(
                    f"Not enough free space in 'super' for '{part_name}': "
                    f"need {aligned_bytes} bytes, only {total_free} bytes free"
                )

    # Rebuild global extents table cleanly, keeping each partition's extents contiguous
    rebuilt_extents: List[LpExtent] = []
    for i, p in enumerate(meta.partitions):
        p_exts = new_extents if i == target_idx else meta.get_partition_extents(p)
        p.first_extent_index = len(rebuilt_extents)
        p.num_extents = len(p_exts)
        rebuilt_extents.extend(p_exts)
    meta.extents = rebuilt_extents

    return target, True


# ---------------------------------------------------------------------------
# Android Sparse Image Helpers
# ---------------------------------------------------------------------------

@dataclass
class SparseImageInfo:
    block_size: int
    total_blocks: int
    total_chunks: int
    header_size: int
    chunk_header_size: int

    @property
    def unpacked_size(self) -> int:
        return self.block_size * self.total_blocks


def parse_sparse_header(filepath: str) -> Optional[SparseImageInfo]:
    """Return SparseImageInfo if ``filepath`` is an Android sparse image, else None."""
    if not os.path.exists(filepath) or os.path.getsize(filepath) < SPARSE_HEADER_SIZE:
        return None
    with open(filepath, "rb") as f:
        raw = f.read(SPARSE_HEADER_SIZE)
    if len(raw) < SPARSE_HEADER_SIZE:
        return None
    magic, major, _minor, file_hdr_sz, chunk_hdr_sz, blk_sz, total_blks, total_chunks, _crc = (
        struct.unpack(SPARSE_HEADER_FMT, raw)
    )
    if magic != SPARSE_HEADER_MAGIC or major != 1 or blk_sz == 0:
        return None
    if file_hdr_sz < SPARSE_HEADER_SIZE or chunk_hdr_sz < SPARSE_CHUNK_HDR_SIZE:
        return None
    return SparseImageInfo(
        block_size=blk_sz,
        total_blocks=total_blks,
        total_chunks=total_chunks,
        header_size=file_hdr_sz,
        chunk_header_size=chunk_hdr_sz,
    )


def iter_sparse_writes(
    filepath: str,
    info: SparseImageInfo,
    max_segment_bytes: int = 8 * 1024 * 1024,
) -> Iterator[Tuple[int, bytes]]:
    """Yield ``(logical_byte_offset, data_bytes)`` segments for RAW and FILL chunks.

    ``DONT_CARE`` chunks are skipped (advancing the logical offset), and large
    RAW/FILL chunks are split into bounded segments so memory stays low even for
    multi-gigabyte ``system.img`` / ``product.img`` files.
    """
    blk_sz = info.block_size
    max_seg = max(blk_sz, (max_segment_bytes // blk_sz) * blk_sz)

    with open(filepath, "rb") as f:
        f.seek(info.header_size)
        out_offset = 0
        for _ in range(info.total_chunks):
            ch_raw = f.read(info.chunk_header_size)
            if len(ch_raw) < SPARSE_CHUNK_HDR_SIZE:
                raise IOError("Truncated Android sparse chunk header")
            ctype, _reserved, chunk_blks, total_sz = struct.unpack(
                SPARSE_CHUNK_HDR_FMT, ch_raw[:SPARSE_CHUNK_HDR_SIZE]
            )
            data_sz = total_sz - info.chunk_header_size
            out_bytes = chunk_blks * blk_sz

            if ctype == CHUNK_TYPE_RAW:
                if data_sz != out_bytes:
                    raise IOError(f"Sparse RAW chunk size mismatch: {data_sz} != {out_bytes}")
                remaining = out_bytes
                while remaining > 0:
                    take = min(remaining, max_seg)
                    buf = f.read(take)
                    if len(buf) != take:
                        raise IOError("Unexpected EOF reading sparse RAW chunk")
                    yield out_offset, buf
                    out_offset += take
                    remaining -= take
            elif ctype == CHUNK_TYPE_FILL:
                if data_sz != 4:
                    raise IOError(f"Invalid sparse FILL chunk data size: {data_sz}")
                pattern = f.read(4)
                if len(pattern) != 4:
                    raise IOError("Unexpected EOF reading sparse FILL chunk")
                remaining = out_bytes
                while remaining > 0:
                    take = min(remaining, max_seg)
                    yield out_offset, pattern * (take // 4)
                    out_offset += take
                    remaining -= take
            elif ctype == CHUNK_TYPE_DONT_CARE:
                if data_sz > 0:
                    f.seek(data_sz, os.SEEK_CUR)
                out_offset += out_bytes
            elif ctype == CHUNK_TYPE_CRC32:
                if data_sz > 0:
                    f.seek(data_sz, os.SEEK_CUR)
            else:
                raise IOError(f"Unknown Android sparse chunk type: 0x{ctype:04X}")
