import os
import re
from dataclasses import dataclass, field
from typing import List, Optional

from core.device_info import format_size

@dataclass
class ScatterPartition:
    name: str
    file_name: str
    is_download: bool = True
    linear_start_addr: int = 0
    partition_size: int = 0
    file_path: Optional[str] = None
    file_exists: bool = False
    file_size_bytes: int = 0

    @property
    def human_size(self) -> str:
        if not self.file_exists:
            return "0 B"
        return format_size(self.file_size_bytes)

@dataclass
class ScatterInfo:
    filepath: str
    directory: str
    platform: str = "MT6833"
    project: str = "gold"
    storage: str = "UFS"
    partitions: List[ScatterPartition] = field(default_factory=list)

    @property
    def downloadable_partitions(self) -> List[ScatterPartition]:
        return [p for p in self.partitions if p.file_exists and p.is_download and p.file_name.upper() != "NONE"]

def parse_scatter_file(filepath: str) -> Optional[ScatterInfo]:
    if not filepath or not os.path.exists(filepath):
        return None
    if not filepath.lower().endswith(".txt"):
        return None

    directory = os.path.dirname(os.path.abspath(filepath))
    scatter_info = ScatterInfo(filepath=filepath, directory=directory)

    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    m_plat = re.search(r"platform:\s*([A-Za-z0-9_]+)", content, re.IGNORECASE)
    if m_plat:
        scatter_info.platform = m_plat.group(1).strip()

    m_proj = re.search(r"project:\s*([A-Za-z0-9_]+)", content, re.IGNORECASE)
    if m_proj:
        scatter_info.project = m_proj.group(1).strip()

    m_stor = re.search(r"storage:\s*([A-Za-z0-9_]+)", content, re.IGNORECASE)
    if m_stor:
        scatter_info.storage = m_stor.group(1).strip()

    storage_sections = re.split(r"(?:^|\n)\s*-\s*storage_type:\s*", content)
    if len(storage_sections) > 1:
        target_section = None
        for sec in storage_sections[1:]:
            m_type = re.match(r"^\s*([A-Za-z0-9_]+)", sec)
            st_name = m_type.group(1).upper() if m_type else ""
            if "UFS" in st_name:
                target_section = sec
                scatter_info.storage = "UFS"
                break
        if target_section is None:
            target_section = storage_sections[1]
            m_type = re.match(r"^\s*([A-Za-z0-9_]+)", target_section)
            scatter_info.storage = m_type.group(1).upper() if m_type else "EMMC"
        content_to_parse = target_section
    else:
        content_to_parse = content

    blocks = re.split(r"(?:^|\n)\s*-\s*(?:partition_index|partition_name):", content_to_parse)
    if len(blocks) <= 1:
        blocks = re.split(r"(?:^|\n)\s*partition_name:\s*", content_to_parse)

    seen_partitions = set()
    for b in blocks:
        if not b.strip():
            continue

        m_name = re.search(r"partition_name:\s*([A-Za-z0-9_\-\.]+)", b)
        if not m_name:
            continue
        part_name = m_name.group(1).strip()

        if len(part_name) < 2 or not any(c.isalnum() for c in part_name):
            continue
        if part_name.lower() in ["general", "info", "config_version", "mtk_platform_cfg"]:
            continue

        if part_name.lower() in seen_partitions:
            continue
        seen_partitions.add(part_name.lower())

        m_file = re.search(r"file_name:\s*([^\r\n#]+)", b)
        file_name = m_file.group(1).strip() if m_file else "NONE"
        file_name = file_name.strip("\"'")

        m_dl = re.search(r"is_download:\s*([A-Za-z0-9]+)", b)
        is_dl = True
        if m_dl:
            val = m_dl.group(1).strip().lower()
            is_dl = val in ["true", "1", "yes"]

        m_start = re.search(r"linear_start_addr:\s*(0x[0-9a-fA-F]+|[0-9]+)", b)
        start_addr = int(m_start.group(1), 0) if m_start else 0

        m_size = re.search(r"partition_size:\s*(0x[0-9a-fA-F]+|[0-9]+)", b)
        part_size = int(m_size.group(1), 0) if m_size else 0

        full_path = None
        file_exists = False
        file_size = 0
        if file_name and file_name.upper() != "NONE":
            cand = os.path.join(directory, file_name)
            if os.path.exists(cand) and os.path.isfile(cand):
                full_path = cand
                file_exists = True
                file_size = os.path.getsize(cand)

        if part_name.lower() == "preloader":
            seen_partitions.add("preloader")
            seen_partitions.add("preloader_a")
            seen_partitions.add("preloader_b")
            for sfx in ("_a", "_b"):
                sp_slot = ScatterPartition(
                    name=f"preloader{sfx}",
                    file_name=file_name,
                    is_download=is_dl,
                    linear_start_addr=start_addr,
                    partition_size=part_size,
                    file_path=full_path,
                    file_exists=file_exists,
                    file_size_bytes=file_size
                )
                scatter_info.partitions.append(sp_slot)
            continue

        sp = ScatterPartition(
            name=part_name,
            file_name=file_name,
            is_download=is_dl,
            linear_start_addr=start_addr,
            partition_size=part_size,
            file_path=full_path,
            file_exists=file_exists,
            file_size_bytes=file_size
        )
        scatter_info.partitions.append(sp)

    return scatter_info
